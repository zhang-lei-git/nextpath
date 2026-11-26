"""Publish audited 2025 school-plan facts as independently versioned directory history."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.database import SessionLocal
from app.domain.models import DataEvidence, DataFact
from app.domain.schemas import DataReleaseCreate
from app.services.data_service import DataService
from app.services.published_reference_data import PublishedReferenceDataService
from app.services.school_library_service import SchoolLibraryService

NAME = '2025 西安城六区官方分校招生计划 · 历史展示'
ACTOR = 'phase-two-2025-plans'
EXPECTED = {'公办': (96, 37024, 20721, 1670, 15842), '民办': (20, 10398, 5403, 740, 4630)}
PLAN_FIELDS = ('total', 'unified_category', 'special_curriculum_within_unified', 'directional_category')


def normalized(name):
    return re.sub(r'\s+|[（(](?:省示范|省标|普高)(?:，营利性)?[)）]', '', name)


def read_sources(path):
    content = path.read_bytes()
    dataset = json.loads(content)
    if dataset['year'] != 2025 or dataset['admission_unit'] != '西安城六区':
        raise ValueError('Unexpected cohort or admission unit')
    sources = dataset['sources']
    if len(sources) != 2 or {s['ownership'] for s in sources} != EXPECTED.keys():
        raise ValueError('Expected two official plans')
    for source in sources:
        file = path.parent / source['source_file']
        if hashlib.sha256(file.read_bytes()).hexdigest() != source['sha256']:
            raise ValueError(f'Source hash does not correspond to {file.name}')
        rows = source['rows']
        expected = EXPECTED[source['ownership']]
        if tuple([len(rows), *(sum(row[key] or 0 for row in rows) for key in PLAN_FIELDS)]) != expected:
            raise ValueError('Plan totals do not reconcile')
        if [row['ordinal'] for row in rows] != list(range(1, len(rows) + 1)):
            raise ValueError('Plan ordinals are not continuous')
    return dataset, hashlib.sha256(content).hexdigest()


async def publish(path, apply):
    dataset, digest = read_sources(path)
    async with SessionLocal() as session:
        service = DataService(session)
        directory = await SchoolLibraryService(session).schools('西安', 2027)
        directory_by_name = {}
        for school in directory:
            directory_by_name.setdefault(normalized(school['name']), []).append(school)
        matches, unresolved = [], []
        for source in dataset['sources']:
            for row in source['rows']:
                identity = directory_by_name.get(normalized(row['school_name_raw']), [])
                if (len(identity) == 1 and identity[0]['ownership'] == source['ownership']
                    and identity[0]['school_code'] and identity[0]['campus']
                    and row['unified_category'] is not None):
                    matches.append((source, row, identity[0]))
                else:
                    unresolved.append(normalized(row['school_name_raw']))
        keys = {(school['school_code'], school['campus']) for _, _, school in matches}
        if len(keys) != len(matches) or not matches:
            raise ValueError('Plan identities must be unique and resolved')
        result = {'matched': len(matches), 'unresolved': unresolved}
        if not apply:
            return result

        reference = PublishedReferenceDataService(session)
        before = await reference.load_historical_bundle('西安', 2027)
        releases = await service.repository.list_releases()
        release = next((item for item in releases if item.name == NAME), None)
        note = f'官方原件逐行抽取；数据 SHA256 {digest}'
        if not release:
            base = next((item for item in releases if item.region == '西安' and item.reference_year == 2025
                         and item.environment == 'production' and item.data_purpose == 'school_directory'), None)
            evidence = {}
            facts = []
            for source, row, school in matches:
                ownership = source['ownership']
                if ownership not in evidence:
                    stored = 'data-evidence/' + source['sha256'] + '.pdf'
                    dest = settings.upload_dir / stored
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        dest.write_bytes((path.parent / source['source_file']).read_bytes())
                    record = DataEvidence(title=f'2025城六区{ownership}普通高中招生计划', url=source['url'],
                                          file_path=stored, created_by=ACTOR)
                    session.add(record)
                    await session.flush()
                    evidence[ownership] = record.id
                scope = {'admission_unit': dataset['admission_unit'], 'school_code': school['school_code'],
                         'campus': school['campus'], 'source_page': row['page'], 'source_row': row['ordinal'],
                         'admission_type': '统招', 'plan_category': '统招生类（含特色班）'}
                value = {'total_plan': row['total'], 'enrollment': row['total'], 'plan': row['unified_category'],
                         'unified': row['unified_category'], 'featured_quota': row['special_curriculum_within_unified'],
                         'directional': row['directional_category'], 'published_on': dataset['published_on'],
                         'source': '西安市教育局', 'source_name_raw': row['school_name_raw']}
                fact = DataFact(fact_type='school', entity_name=school['name'], field='招生计划',
                                reference_year=2025, region='西安', confidence='official',
                                scope=scope, value=value, evidence_ids=[evidence[ownership]], created_by=ACTOR)
                await service.repository.add_fact(fact)
                await service.repository.review_fact(fact, 'approved', '原件表格和校区身份核对通过，作为历史展示。', ACTOR)
                facts.append(fact.id)
            release = await service.publish_release(DataReleaseCreate(
                name=NAME, region='西安', reference_year=2025, fact_ids=facts, data_purpose='school_directory',
                usable_for_prediction=False, notes=note, base_release_id=base.id if base else None,
            ), ACTOR)
        elif release.notes != note:
            raise ValueError('An existing release contains a different data snapshot')
        records = await service.repository.all_facts_in_release(release.id)
        if sum(row.created_by == ACTOR for row in records) != len(matches):
            raise ValueError('Published plan count differs from matched rows')
        if before != await reference.load_historical_bundle('西安', 2027):
            raise ValueError('Historical directory changed prediction inputs')
        return {**result, 'release_id': release.id, 'forecast_unchanged': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(asyncio.run(publish(args.data, args.apply)), ensure_ascii=False))
