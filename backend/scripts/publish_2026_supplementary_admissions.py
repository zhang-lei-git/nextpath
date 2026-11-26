"""Archive the official 2026 supplementary notices as school history."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal
from app.domain.models import DataEvidence, DataFact
from app.domain.schemas import DataReleaseCreate
from app.services.data_service import DataService
from app.services.published_reference_data import PublishedReferenceDataService

ACTOR = 'phase-two-official-supplement'
RELEASE_NAME = '2026 西安城六区征集志愿历史资料 v1'
CATEGORY = 'historical_supplementary_admission'
NOTICE_SCOPES = {
    '普通高中第一次征集志愿': ('普通高中', 1, 492),
    '普通高中第二次征集志愿': ('普通高中', 2, 465),
    '试点综合高中班征集志愿': ('试点综合高中班', 1, 465),
}


def validate_notices(data):
    if (data['year'], data['region'], data['admission_unit']) != (2026, '西安', '西安市城六区'):
        raise ValueError('Expected historical Xi’an 2026 education-bureau notices')
    notices = data['rounds']
    if len(notices) != len(NOTICE_SCOPES) or {notice['field'] for notice in notices} != NOTICE_SCOPES.keys():
        raise ValueError('Expected three separate notices')
    for notice in notices:
        if (notice['track'], notice['round'], notice['threshold']) != NOTICE_SCOPES[notice['field']]:
            raise ValueError(f'Incorrect threshold or admission track in {notice["field"]}')
        schools = notice['schools']
        if not schools or len(schools) != len({row['code'] for row in schools}):
            raise ValueError(f'Empty or duplicate schools in {notice["field"]}')
        if not re.fullmatch(r'https://edu\.xa\.gov\.cn/[\w/]+/\d+\.html', notice['url']):
            raise ValueError(f'Official notice URL required for {notice["field"]}')
        if any(not re.fullmatch(r'\d{6}', row['code']) or type(row['remaining']) is not int or row['remaining'] <= 0
               for row in schools):
            raise ValueError(f'Invalid school code or seat count in {notice["field"]}')
        if sum(row['remaining'] for row in schools) != notice['remaining_seats']:
            raise ValueError(f'Notice seat count does not reconcile: {notice["field"]}')
        if notice['track'] == '试点综合高中班':
            if notice['total_seats'] != notice['already_admitted'] + notice['remaining_seats']:
                raise ValueError('Comprehensive program total does not reconcile')
            if any(not row.get('partner') for row in schools):
                raise ValueError('Comprehensive program partner missing')


async def publish(data, digest):
    async with SessionLocal() as session:
        service = DataService(session)
        reference = PublishedReferenceDataService(session)
        original_forecast = await reference.load_historical_bundle('西安', 2027)
        releases = await service.repository.list_releases()
        current = next((release for release in releases if release.reference_year == 2026
                        and release.region == '西安' and release.data_purpose == 'school_directory'
                        and release.environment == 'production'), None)
        if current is None:
            raise ValueError('Missing the current 2026 school directory')
        published = next((release for release in releases if release.name == RELEASE_NAME), None)
        note = f'教育局征集公告资料 SHA256 {digest}'
        if published:
            if published.id != current.id or published.notes != note:
                raise ValueError('This version already exists or has since been superseded')
            release_id = published.id
        else:
            facts = []
            for notice in data['rounds']:
                evidence = DataEvidence(title=notice['field'] + '｜西安市教育局',
                                        url=notice['url'], created_by=ACTOR)
                session.add(evidence)
                await session.flush()
                for row in notice['schools']:
                    scope = {'admission_unit': data['admission_unit'], 'admission_type': '征集志愿',
                             'batch': notice['field'], 'school_code': row['code'], 'evidence_kind': CATEGORY}
                    value = {'track': notice['track'], 'round': notice['round'], 'remaining_seats': row['remaining'],
                             'filing_threshold': notice['threshold'], 'eligibility': notice['eligibility'],
                             'application_date': notice['application_date'], 'application_hours': notice['application_hours'],
                             'published_on': notice['published_on'], 'source': '西安市教育局'}
                    if row.get('partner'):
                        value['partner'] = row['partner']
                    fact = DataFact(fact_type='school', field=notice['field'], entity_name=row['school'],
                                    reference_year=2026, region='西安', scope=scope, value=value,
                                    evidence_ids=[evidence.id], confidence='official', created_by=ACTOR)
                    await service.repository.add_fact(fact)
                    approval = '公告列明的剩余计划和当轮填报条件，保留公告代码，供历史查阅。'
                    await service.repository.review_fact(fact, 'approved', approval, ACTOR)
                    facts.append(fact)
            release = await service.publish_release(DataReleaseCreate(
                name=RELEASE_NAME, region='西安', reference_year=2026, fact_ids=[fact.id for fact in facts],
                base_release_id=current.id, data_purpose='school_directory', usable_for_prediction=False, notes=note,
            ), ACTOR)
            release_id = release.id

        published_facts = await service.repository.all_facts_in_release(release_id)
        records = [fact for fact in published_facts if fact.scope.get('evidence_kind') == CATEGORY]
        actual = {(fact.field, fact.entity_name, fact.scope['school_code']): fact.value['remaining_seats'] for fact in records}
        expected = {(notice['field'], row['school'], row['code']): row['remaining']
                    for notice in data['rounds'] for row in notice['schools']}
        if actual != expected or len(records) != len(expected):
            raise ValueError('Historical directory does not contain the expected official facts')
        for school in {row[1] for row in expected}:
            detail = await service.consume('school', '西安', 2027, school)
            expected_rows = {(field, code): remaining for (field, name, code), remaining in expected.items()
                             if name == school}
            observed_rows = {(fact.field, fact.scope['school_code']): fact.value['remaining_seats']
                             for fact in detail.facts if fact.scope.get('evidence_kind') == CATEGORY}
            if observed_rows != expected_rows:
                raise ValueError(f'Unexpected supplementary history for {school}')
        if original_forecast != await reference.load_historical_bundle('西安', 2027):
            raise ValueError('School history publication interferes with the forecast')
        return {'release_id': release_id, 'rollback_release_id': current.id if published is None else None,
                'records': len(records), 'directory_facts': len(published_facts),
                'schools': len({row[1] for row in expected}), 'forecast_unchanged': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    content = args.input.read_bytes()
    data = json.loads(content)
    validate_notices(data)
    digest = hashlib.sha256(content).hexdigest()
    if args.apply:
        output = asyncio.run(publish(data, digest))
    else:
        output = {'phase': 'preview', 'sha256': digest,
                  'notices': [{'name': notice['field'], 'schools': len(notice['schools']),
                               'remaining_seats': notice['remaining_seats']} for notice in data['rounds']]}
    print(json.dumps(output, ensure_ascii=False))


if __name__ == '__main__':
    main()
