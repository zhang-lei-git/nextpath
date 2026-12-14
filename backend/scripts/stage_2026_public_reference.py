"""Build a versioned public reference and verify its consumer paths on an isolated DB.

The shadow forecast mode creates an eligible forecast release in the supplied
temporary database so the normal consumer can be tested. The display release
uses the school directory channel and leaves the forecast release independent.
"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from statistics import median
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.domain.models import DataEvidence, DataFact, DataRelease
from app.domain.schemas import DataReleaseCreate
from app.services.curve_calibration import validate_curve
from app.services.data_service import DataService
from app.services.published_reference_data import PublishedReferenceDataService

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BUNDLE = ROOT / 'docs/business/evidence/phase2-20261125'
DEFAULT_RESULTS = ROOT / 'docs/testing/phase-two-public-validation-20261126/results.json'
ACTOR = 'phase-two-public-review'
VERSION = '2026 西安城六区公开历史参考 v1'
SUPPLEMENTED_VERSION = '2026 西安城六区公开历史参考 v2'
NOTE = '同校身份对齐，至少两位发布者的读数跨度不超过2分；按公开参考留存，底稿的独立性尚未确认。'


def build_package(bundle, results_path, supplement_path=None):
    def read(file):
        return json.loads((bundle / file).read_text())

    audit = read('2026-curve-public-crosscheck.json')
    legacy = next(row for row in read('legacy-reference-candidates.json')['curve_candidates'] if row['year'] == 2026)
    schools = json.loads(results_path.read_text())['school']['rows']
    identities = {row['matched_name']: row for row in read('2026-plan-school-identity-review.json')
                  if row['status'] == 'exact_name_and_ownership'}
    points = [(point['score'], point['rank']) for point in legacy['points']]
    denominator = audit['denominator_from_published_rounded_percentages']
    issues = validate_curve(tuple(points), 640, denominator)
    if issues or dict(points).get(511) != 50541 or len(points) != 123:
        raise ValueError(f'2026 curve structure does not match cross-check: {issues}')
    if any(dict(points).get(row['score']) != row['cumulative'] for row in audit['observations']):
        raise ValueError('2026 curve does not match the publicly read points')
    admitted = [row for row in schools if row['decision'] == 'use_for_public_reference_diagnostic']
    if len(admitted) != len({row['school_code'] for row in admitted}) or not admitted:
        raise ValueError('Expected unique school codes')
    rows = []
    for row in admitted:
        identity = identities[row['school']]
        sources = {item['source'] for item in row['observations']}
        scores = [item['score'] for item in row['observations']]
        if row['school_code'] != identity['matched_code'] or len(sources) < 2 or row['spread'] > 2:
            raise ValueError(f'Invalid reference identity or evidence: {row["school"]}')
        if row['observed_range'] != [min(scores), max(scores)] or row['reference_center'] != median(scores):
            raise ValueError(f'Reference summary and observations disagree: {row["school"]}')
        if not points[-1][0] <= row['reference_center'] <= points[0][0]:
            raise ValueError(f'School reference outside supported score range: {row["school"]}')
        rows.append({
            'school': row['school'], 'code': identity['matched_code'], 'campus': identity['matched_campus'],
            'score': row['reference_center'], 'range': row['observed_range'], 'observations': row['observations'],
        })
    withdrawn = []
    if supplement_path:
        supplement = json.loads(supplement_path.read_text())
        if supplement['year'] != 2026 or supplement['unit'] != audit['admission_unit']:
            raise ValueError('Supplement belongs to a different cohort or admission unit')
        for row in supplement['school_candidates']:
            if row['decision'] in {'conflict', 'wide_range'} and any(item['school'] == row['school'] for item in rows):
                withdrawn.append(row['school'])
                rows = [item for item in rows if item['school'] != row['school']]
                continue
            if row['decision'] != 'use_as_public_reference':
                continue
            identity = identities[row['school']]
            observations = [
                {'source': supplement['sources'][item['source_id']]['name'],
                 'url': supplement['sources'][item['source_id']]['url'],
                 'row': None, 'score': item['score']}
                for item in row['observations']
            ]
            scores = [item['score'] for item in observations]
            if (len({item['source'] for item in observations}) < 2 or max(scores) - min(scores) > 2
                or not points[-1][0] <= min(scores) <= max(scores) <= points[0][0]
                or any(item['code'] == identity['matched_code'] for item in rows)):
                raise ValueError(f'Invalid supplemental school reference: {row["school"]}')
            rows.append({'school': row['school'], 'code': identity['matched_code'], 'campus': identity['matched_campus'],
                         'score': median(scores), 'range': [min(scores), max(scores)], 'observations': observations})
    return {'version': SUPPLEMENTED_VERSION if supplement_path else VERSION,
            'year': 2026, 'region': '西安', 'admission_unit': audit['admission_unit'],
            'scope': '公开统招历史参考，原表未逐校确认正常批次',
            'curve': {'points': points, 'max_score': 640, 'candidate_count': denominator,
                      'population_basis': 'estimated_from_reference_table', 'source': '2026年城六区公开分段参考（考生规模约8.05万）',
                      'public_url': audit['public_source']['url'], 'public_overlap_points': len(audit['observations']),
                      'legacy_count_estimate': audit['legacy_reported_denominator']},
            'schools': rows, **({'withdrawn_prior_references': withdrawn} if supplement_path else {}),
            'review_counts': {state: sum(row['decision'] == state for row in schools)
                                             for state in sorted({row['decision'] for row in schools})}}


async def stage(session, package, *, display, forecast_release_name=None, base_release_id=None):
    service = DataService(session)
    purpose = 'school_directory' if display else 'forecast'
    name = forecast_release_name or package['version'] + (' · 学校展示' if display else ' · 隔离验证')
    all_facts = await service.repository.list_facts()
    existing = {fact.scope.get('package_key'): fact for fact in all_facts if fact.scope.get('package_key')}
    evidence = {item.url: item for item in await session.scalars(select(DataEvidence).where(DataEvidence.created_by == ACTOR))}
    digest = hashlib.sha256(json.dumps(package, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    published = await session.scalar(select(DataRelease).where(DataRelease.name == name, DataRelease.region == '西安'))
    if published:
        if published.notes != f'数据包SHA256 {digest}':
            raise ValueError('Published version name is already used for a different package')
        return published.id

    async def store(entity, field, scope, value, observations, note):
        key = f'{digest}:{purpose}:{entity}:{field}'
        if key in existing:
            return existing[key]
        linked = []
        for observation in observations:
            url = observation['url']
            if url not in evidence:
                raw = DataEvidence(title=observation['source'], url=url, created_by=ACTOR)
                session.add(raw)
                await session.flush()
                evidence[url] = raw
            linked.append(evidence[url].id)
        fact = DataFact(fact_type='school' if display else 'admission', entity_name=entity, field=field,
                        region='西安', reference_year=2026, scope={**scope, 'package_key': key},
                        value=value, evidence_ids=list(dict.fromkeys(linked)), confidence='observation',
                        status='pending_review', created_by=ACTOR)
        await service.repository.add_fact(fact)
        return await service.repository.review_fact(fact, 'approved', note, ACTOR)

    new_facts = []
    for row in package['schools']:
        source_values = [{'source': item['source'], 'score': item['score'], 'row': item['row']}
                         for item in row['observations']]
        new_facts.append(await store(
            row['school'], '录取参考线',
            {'school_code': row['code'], 'campus': row['campus'], 'admission_unit': '西安城六区',
             'admission_type': '统招参考' if display else '统招',
             'batch': None, 'evidence_kind': 'cross_checked_public_reference'},
            {'score': round(row['score'], 1) if display else row['score'], 'score_range': row['range'], 'full_mark': 640,
             'source': '多渠道公开统招参考', 'reported_values': source_values},
            row['observations'], NOTE,
        ))
    if not display:
        curve = dict(package['curve'])
        new_facts.append(await store(
            '西安城六区', '一分一段参考点', {'admission_unit': '西安城六区'}, curve,
            [{'url': curve['public_url'], 'source': '2026年西安城六区公开分段表'}],
            '公开网页57点与旧图表吻合；历史规模按比例反推。'
            + ('仅在511–633分内用于考前历史参考。' if forecast_release_name else '仅用于隔离验证。'),
        ))
    releases = await service.repository.list_releases()
    base = next((item for item in releases if item.reference_year == 2026 and item.region == '西安'
                 and item.environment == 'production' and item.data_purpose == purpose), None)
    if not base:
        raise ValueError(f'2026 base release missing for {purpose}')
    if base_release_id is not None and base.id != base_release_id:
        raise ValueError('2026 基础版本已变更，请重新核对发布差异')
    withdrawn = package.get('withdrawn_prior_references', [])
    removed = [
        fact.id for fact in await service.repository.all_facts_in_release(base.id)
        if fact.field == '录取参考线' and fact.entity_name in withdrawn
        and fact.created_by == ACTOR and fact.scope.get('evidence_kind') == 'cross_checked_public_reference'
    ] if withdrawn else []
    response = await service.publish_release(DataReleaseCreate(
        name=name, region='西安', reference_year=2026, fact_ids=[fact.id for fact in new_facts],
        base_release_id=base.id, remove_fact_ids=removed, data_purpose=purpose, usable_for_prediction=not display,
        notes=f'数据包SHA256 {digest}',
    ), ACTOR)
    return response.id


async def apply(package, *, display, shadow):
    async with SessionLocal() as session:
        service = DataService(session)
        before = await PublishedReferenceDataService(session).load_historical_bundle('西安', 2027)
        result = {}
        if display:
            result['directory_release_id'] = await stage(session, package, display=True)
            for school in package['schools']:
                detail = await service.consume('school', '西安', 2027, school['school'])
                matches = [fact for fact in detail.facts if fact.reference_year == 2026
                           and fact.field == '录取参考线' and fact.scope.get('admission_type') == '统招参考']
                if len(matches) != 1 or matches[0].value['score'] != round(school['score'], 1):
                    raise ValueError(f'School detail cannot read display fact: {school["school"]}')
            result['school_details_verified'] = len(package['schools'])
            for school in package.get('withdrawn_prior_references', []):
                detail = await service.consume('school', '西安', 2027, school)
                if any(fact.reference_year == 2026 and fact.field == '录取参考线'
                       and fact.scope.get('admission_type') == '统招参考' for fact in detail.facts):
                    raise ValueError(f'Conflicting public reference is still in school detail: {school}')
            unchanged = await PublishedReferenceDataService(session).load_historical_bundle('西安', 2027)
            if before != unchanged:
                raise ValueError('School display release interferes with forecast inputs')
            result['forecast_inputs_unchanged_for_display_release'] = True
        if shadow:
            result['isolated_forecast_release_id'] = await stage(session, package, display=False)
            data = await PublishedReferenceDataService(session).load_historical_bundle('西安', 2027)
            references = [ref for ref in data.school_references if ref.reference_year == 2026]
            if len(references) != len(package['schools']) or any(ref.rank_kind != 'curve_derived' for ref in references):
                raise ValueError('Shadow forecast must consume only the curated 2026 references and derived ranks')
            if data.reference_year != 2026 or data.candidate_count_confidence != 'historical_working_estimate':
                raise ValueError('Shadow forecast cannot resolve the expected historical working estimate')
            result.update(forecast_2026_references=len(references), forecast_curve_points=len(data.rank_points),
                          official_plan_rows=sum(plan['year'] == 2026 for plan in data.school_plans))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument('--results', type=Path, default=DEFAULT_RESULTS)
    parser.add_argument('--supplement', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--publish-school-detail', action='store_true')
    parser.add_argument('--isolated-forecast', type=Path, metavar='TMP_DB')
    args = parser.parse_args()
    package = build_package(args.bundle, args.results, args.supplement)
    if args.output:
        args.output.write_text(json.dumps(package, ensure_ascii=False, indent=2) + '\n')
    if args.isolated_forecast:
        configured = Path(urlsplit(settings.database_url).path).resolve()
        requested = args.isolated_forecast.resolve()
        if configured != requested or not requested.is_file() or not requested.is_relative_to(Path('/tmp').resolve()):
            parser.error('isolated forecast requires DATABASE_URL matching an existing file below /tmp')
    if args.publish_school_detail or args.isolated_forecast:
        print(json.dumps(asyncio.run(apply(package, display=args.publish_school_detail,
                                          shadow=bool(args.isolated_forecast))), ensure_ascii=False))
    elif not args.output:
        print(json.dumps(package, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
