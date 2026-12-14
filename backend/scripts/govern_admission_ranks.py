"""Prepare and publish sourced 2025–2026 Xi'an school rank references."""

import argparse
import asyncio
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, text

from app.core.config import settings
from app.core.database import engine, SessionLocal
from app.domain.models import DataEvidence, DataFact
from app.domain.schemas import DataReleaseCreate
from app.services.curve_calibration import validate_curve
from app.services.data_service import DataService
from app.services.position_engine import PositionEngine
from app.services.published_reference_data import PublishedReferenceDataService

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / 'docs/business/evidence/admission-ranks-2025-2026'
PRIOR = RAW.parent / 'phase2-20261125'
ACTOR = 'admission-rank-review'
UNIT = '西安城六区'
RELEASE_NAME = '{year} 西安城六区录取位次参考（原件治理）'
SHA_2026 = {
    1: '177bc8a2784ce9caeaf054461722479d6fa9e43159cbf982f95a02eadbcdb368',
    2: '913dbb526f6c1e71f175429b94f14c46423e113bf807e410ed65634a969a912e',
    3: '7613a40d40794baa5e9079954020d60d2f16270de8228ae6b74fefe47eabe231',
}
ALIASES = {
    '西工大附中': '西北工业大学附属中学', '铁一中': '西安市铁一中学', '交大附中': '西安交通大学附属中学',
    '师大附中': '陕西师范大学附属中学', '滨河中学': '西安铁一中滨河高级中学', '西安中学': '陕西省西安中学',
    '长安一中': '西安市长安区第一中学', '曲江一中': '西安市曲江第一中学', '高新二中': '西安市高新第二高级中学',
    '高新实验': '西安高新一中实验中学', '太乙路中学': '西安市太乙路中学', '秦汉中学': '西咸新区秦汉中学',
    '航天城二中': '西安市航天城第二中学', '航天城一中': '西安市航天城第一中学', '唐南中学': '西安高新唐南中学',
    '西电附中': '西安电子科技大学附属中学', '建大附中': '西安建筑科技大学附属中学', '雁塔二中': '西安市雁塔区第二中学',
    '长安二中': '西安市长安区第二中学', '莲湖一中': '西安市莲湖第一中学', '雁南中学': '西安雁南中学',
    '泾河一中': '西咸新区泾河新城第一中学', '东仪中学': '西安东仪中学', '锦园中学': '西安锦园中学',
    '藤信中学': '西安藤信高级中学', '汉都新苑': '西安市汉都新苑中学', '大明宫': '西安市大明宫中学',
    '西港花园中学': '西安西港花园高级中学', '西安工业大学附中': '西安工业大学附属中学',
    '西飞一中': '西安市阎良区西飞第一中学', '鄠邑区四中': '西安市鄠邑区第四中学',
    '南开中学': '西安南开高级中学', '外国语附属中学': '西安外国语学校',
    '高新一中': '西安高新第一中学', '高新三中': '西安高新第三中学', '交大航天': '西安交通大学附属中学航天高级中学',
    '高新沣东': '西安高新一中沣东中学', '铁一金湾': '西咸新区铁一中金湾中学',
}


def load(path):
    return json.loads(path.read_text())


def name_key(name):
    name = re.sub(r'【[^】]*】|\s+', '', name).replace('（', '(').replace('）', ')')
    name = ALIASES.get(name, name)
    short = re.fullmatch(r'([一二三四五六七八九十]+)中', name)
    if short:
        return f'第{short[1]}中学'
    return re.sub(r'^西安市', '', name)


def school_names(identities):
    by_key = defaultdict(list)
    for row in identities:
        by_key[name_key(row['matched_name'])].append(row)

    def resolve(name):
        short = re.fullmatch(r'(?:西安市)?(\d+)中(?:学)?', name)
        if short:
            digits = '零一二三四五六七八九'
            number = int(short[1])
            prefix, last = divmod(number, 10)
            label = (('' if prefix == 1 else digits[prefix]) + '十' if prefix else '') + (digits[last] if last else '')
            name = f'西安市第{label}中学'
        matches = by_key[name_key(name)]
        return matches[0] if len(matches) == 1 else None

    return resolve


def score_2025(raw):
    scoped = re.search(r'城六(?:区)?(\d{3}(?:\.\d+)?)(?=长安|鄠县|蓝田|$)', raw)
    if scoped:
        return float(scoped[1])
    return float(raw) if re.fullmatch(r'\d{3}(?:\.\d+)?', raw) else None


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def prepare():
    identities = [r for r in load(PRIOR / '2026-plan-school-identity-review.json') if r['status'] == 'exact_name_and_ownership']
    resolve = school_names(identities)
    grades = load(RAW / '2025-curve-rows.json')
    points25 = [(block['first_score'] - i, rank) for block in grades['blocks'] for i, rank in enumerate(block['ranks'])]
    if [score for score, _ in points25] != list(range(801, 594, -1)):
        raise ValueError('2025 原表转录有缺行或重复')
    reference26 = load(ROOT / 'docs/testing/phase-two-low-score-20261126/public-reference-v2.json')
    curve26 = reference26['curve']
    stage = {
        '2025': {'curve': {'points': points25, 'max_score': 820, 'candidate_count': None,
                           'population_basis': 'rank_coordinate_only',
                           'source': '2025年西安城六区网传手册分段（模型推算）'}, 'rows': []},
        '2026': {'curve': {**curve26, 'require_compatible_curve': True}, 'rows': []},
    }
    document = load(RAW / '2025-school-rows.json')
    stage['2025']['sources'] = {'schools': document['sha256'], 'curve': grades['sha256']}
    legacy = load(PRIOR / 'legacy-reference-candidates.json')['school_line_candidates']
    previous = {(r['school_code'], r['campus']): r for r in legacy if r['year'] == 2025 and r.get('school_code')}
    plans25 = {name_key(re.sub(r'\((?:省示范|省标|普高).*?\)$', '', r['school_name_raw']))
               for f in load(PRIOR / '2025-school-plan-extracted.json')['sources'] for r in f['rows']}

    def make_row(source, identity, score):
        row = {**source, 'score': score}
        if identity:
            row.update(name=identity['matched_name'], code=identity['matched_code'], campus=identity['matched_campus'])
        return row

    for row in document['rows']:
        identity = resolve(row['school'])
        score = score_2025(row['score_raw'])
        candidate = make_row(row, identity, score)
        old = previous.get((candidate.get('code'), candidate.get('campus')))
        reason = '公开资料匹配'
        verdict = 'use'
        if not identity or not old or name_key(candidate['name']) not in plans25:
            verdict, reason = 'hold', '2025城六区计划、校区或批次待核'
        elif score is None:
            verdict, reason = 'hold', '原表空值、特殊招生或混合口径'
        elif abs(Decimal(str(score)) - Decimal(str(old['score']))) > 2:
            verdict, reason = 'hold', '与旧资料差超过2分'
        if old:
            candidate.update(batch=old['batch'], previous_score=old['score'], source_url=old['source_lead'])
        stage['2025']['rows'].append({**candidate, 'decision': verdict, 'reason': reason})

    wechat = load(PRIOR / '2026-wechat-school-table.json')
    xhs = load(PRIOR / 'xhs-2026-admission-candidates.json')
    corroboration = defaultdict(list)
    for records, school_key, score_key, url in (
        (wechat['rows'], 'school', 'score', wechat['source_url']),
        (xhs['rows'], 'school_name_raw', 'reported_score', xhs['source']['canonical_url']),
    ):
        for r in records:
            school, score = r.get(school_key), r.get(score_key)
            identity = resolve(school) if school else None
            if identity and type(score) in (int, float):
                corroboration[identity['matched_name']].append({'score': score, 'url': url})
    review = load(ROOT / 'docs/testing/phase-two-2026-evidence-review-20261127/evidence-review.json')
    conflicting = {r['school'] for r in review['school_rows'] if r['review'] == 'hold_for_source_conflict'}
    conflicting.update(reference26.get('withdrawn_prior_references', []))
    with (RAW / '2026-school-rows.tsv').open() as stream:
        for row in csv.DictReader(stream, delimiter='\t'):
            row['image'], row['row'] = int(row['image']), int(row['row'])
            identity = resolve(row['school'])
            score = float(row['score']) if row['score'] != '补录' else None
            candidate = make_row(row, identity, score)
            candidate['reported_rank'] = int(row['reported_rank']) if row['reported_rank'] not in ('', '-') else None
            candidate['batch'] = '第一批次' if row['image'] == 1 else '第二批次'
            other = corroboration[candidate.get('name')]
            candidate['observations'] = other
            verdict, reason = 'use', '城六区计划身份唯一，另有公开统招参考支持'
            if score is None:
                verdict, reason = 'hold', '补录记录，留在原始资料'
            elif not identity:
                verdict, reason = 'hold', '城六区招生身份待核'
            elif candidate['name'] in conflicting:
                verdict, reason = 'hold', '先前统招资料复核有未解冲突'
            elif not other:
                verdict, reason = 'hold', '图表未单列统招，暂缺相同口径来源'
            elif max(Decimal(str(x)) for x in [score, *(a['score'] for a in other)]) - min(
                Decimal(str(x)) for x in [score, *(a['score'] for a in other)]
            ) > 2:
                verdict, reason = 'hold', '公开来源分差超过2分'
            stage['2026']['rows'].append({**candidate, 'decision': verdict, 'reason': reason})

    for year, payload in stage.items():
        curve, rows = payload['curve'], payload['rows']
        points = tuple(tuple(point) for point in curve['points'])
        issues = validate_curve(points, curve['max_score'], curve['candidate_count'])
        if year == '2025':
            issues = [warning for warning in issues if not warning.startswith('缺少全体考生人数')]
        if issues:
            raise ValueError(issues)
        converter = PositionEngine(points)
        by_school = Counter((r.get('code'), r.get('campus')) for r in rows if r.get('code'))
        for row in rows:
            score = row['score']
            row['rank'] = converter.estimate(score).rank if score is not None else None
            if row.get('reported_rank') is not None and row['rank'] is not None:
                row['reported_rank_delta'] = row['reported_rank'] - row['rank']
            if row['decision'] == 'use' and (row['rank'] is None or by_school[row['code'], row['campus']] > 1):
                row.update(decision='hold', reason='分数超出原表覆盖或校区身份重复')
            row['rank_kind'] = 'curve_derived' if row['rank'] is not None else None
    return stage


def source_files(source_dir, package):
    files = {
        '25-schools': ('2025年/高中梯队.docx', package['2025']['sources']['schools']),
        '25-curve': ('2025年/20-25西安中考一分一段表.pdf', package['2025']['sources']['curve']),
        '26-curve': ('2026年/2026年中考西安城六区一分一段表_来自小红书网页版.jpg',
                     'f809868d7b51c7999df2bca6be8ea04ae70d709fe0cffc720e09d3d49a4011a1'),
        **{f'26-{i}': (f'2026年/2026年各高中录取位次{i}_来自小红书网页版.jpg', sha) for i, sha in SHA_2026.items()},
    }
    return {key: (source_dir / filename, sha) for key, (filename, sha) in files.items()}


async def apply(package, source_dir, bases):
    if set(bases) != {'2025', '2026'} or set(package) != set(bases):
        raise ValueError('需要 2025-2026 两年的版本和发布清单')
    files = source_files(source_dir, package)
    bodies = {key: file.read_bytes() for key, (file, _) in files.items()}
    if any(digest(bodies[key]) != sha for key, (_, sha) in files.items()):
        raise ValueError('原件哈希与核对记录不一致')
    async with engine.begin() as connection:
        await connection.execute(text('BEGIN IMMEDIATE'))
        async with SessionLocal(bind=connection, join_transaction_mode='rollback_only') as session:
            svc = DataService(session)
            repo = svc.repository
            evidence = {}
            for key, (file, sha) in files.items():
                target = Path('evidence') / 'admission-ranks' / sha / file.name
                disk = settings.upload_dir / target
                disk.parent.mkdir(parents=True, exist_ok=True)
                if not disk.exists():
                    disk.write_bytes(bodies[key])
                if digest(disk.read_bytes()) != sha:
                    raise ValueError('原件存档内容校验失败')
                item = await session.scalar(select(DataEvidence).where(DataEvidence.file_path == target.as_posix()).limit(1))
                if not item:
                    item = await repo.add_evidence(DataEvidence(title=file.name, file_path=target.as_posix(),
                                                               excerpt=f'SHA256 {sha}', created_by=ACTOR))
                evidence[key] = item.id
            outcomes = {}
            for key, data in package.items():
                year = int(key)
                base = await repo.latest_release('西安', year)
                if base and base.name == RELEASE_NAME.format(year=year):
                    raise ValueError(f'{year} 已发布该版本，请查看发布记录')
                if not base or base.id != bases[key]:
                    raise ValueError(f'{year} 生产版本有变化，需重新验收')
                existing = await repo.all_facts_in_release(base.id)
                original = next(f for f in existing if f.field == '一分一段参考点')
                curve = await repo.add_fact(DataFact(
                    fact_type='admission', entity_name=original.entity_name, field=original.field, region='西安',
                    reference_year=year, value=data['curve'], scope={'admission_unit': UNIT},
                    evidence_ids=list(dict.fromkeys([evidence['25-curve' if year == 2025 else '26-curve'], *original.evidence_ids])),
                    confidence='observation', status='approved', created_by=ACTOR, reviewed_by=ACTOR,
                    review_note='只采用公开历史分段点；保留原件与人数口径。', reviewed_at=datetime.now(timezone.utc),
                ))
                selected = {r['name']: r for r in data['rows'] if r['decision'] == 'use'}
                if len(selected) != sum(r['decision'] == 'use' for r in data['rows']):
                    raise ValueError('有重复的学校事实')
                if year == 2026:
                    for fact in existing:
                        if fact.field != '录取参考线':
                            continue
                        s, v = fact.scope, fact.value
                        row = selected.get(fact.entity_name)
                        # Keep the already reviewed production score and all of its original observations.
                        # A newly found source supplements the record without replacing the adopted value.
                        if row is None:
                            row = dict(name=fact.entity_name, code=s.get('school_code'), campus=s.get('campus'),
                                       batch=s.get('batch') or '批次待核', observations=[])
                            selected[fact.entity_name] = row
                        estimate = PositionEngine(tuple(tuple(p) for p in curve.value['points'])).estimate(v['score'])
                        row.update(score=v['score'], rank=estimate.rank, rank_kind='curve_derived', retained_fact=fact)
                new_facts = [curve.id]
                replaced = [original.id]
                for name, row in selected.items():
                    prior = row.get('retained_fact')
                    old = [f for f in existing if f.field == '录取参考线' and f.entity_name == name
                           and f.scope.get('school_code') in (None, row['code']) and f.scope.get('campus') in (None, row['campus'])
                           and f.scope.get('admission_type') in (None, '统招', '统招参考')]
                    refs = [i for f in old for i in f.evidence_ids]
                    if year == 2025 or 'image' in row:
                        refs.append(evidence['25-schools' if year == 2025 else f"26-{row['image']}"])
                    for observation in row.get('observations', []):
                        url = observation['url']
                        if url not in evidence:
                            item = await session.scalar(select(DataEvidence).where(DataEvidence.url == url).limit(1))
                            if not item:
                                item = await repo.add_evidence(DataEvidence(title='公开录取参考原文', url=url, created_by=ACTOR))
                            evidence[url] = item.id
                        refs.append(evidence[url])
                    scope = dict(canonical_admission=True, admission_unit=UNIT, school_code=row['code'], campus=row['campus'],
                                 batch=row['batch'], admission_type='统招' if year == 2026 else '历史录取参考',
                                 evidence_kind='cross_checked_public_reference' if year == 2026 else 'historical_public_reference')
                    value = dict(prior.value) if prior else dict(score=row['score'], source='公开录取参考')
                    if 'row' in row:
                        value.update(reported_rank=row.get('reported_rank'), source_observations=row.get('observations', []),
                                     raw_locator={k: row[k] for k in ('image', 'table', 'row') if k in row},
                                     score_raw=row.get('score_raw'), previous_score=row.get('previous_score'))
                    if row['rank'] is None:
                        raise ValueError(f'{name} 缺少经复核的分段位次')
                    value.update(full_mark=curve.value['max_score'], rank=row['rank'], rank_kind='curve_derived',
                                 rank_curve_fact_id=curve.id)
                    if year == 2026 and not prior:
                        scores = [row['score'], *(o['score'] for o in row['observations'])]
                        value['score_range'] = [min(scores), max(scores)]
                    fact = await repo.add_fact(DataFact(fact_type='admission', entity_name=name, field='录取参考线',
                        region='西安', reference_year=year, scope=scope, value=value, evidence_ids=list(dict.fromkeys([*refs, *curve.evidence_ids])),
                        confidence='observation', status='approved', created_by=ACTOR, reviewed_by=ACTOR,
                        reviewed_at=datetime.now(timezone.utc), review_note='位次由同年分段推算；公开来源可能同源，保留原值与适用范围。'))
                    new_facts.append(fact.id)
                    replaced.extend(f.id for f in old)
                release = await svc.publish_release(DataReleaseCreate(
                    name=RELEASE_NAME.format(year=year), region='西安', reference_year=year,
                    fact_ids=new_facts, base_release_id=base.id, remove_fact_ids=replaced,
                    notes='保留原招生计划；逐校录取事实携带当年分段位次与原件。'), ACTOR)
                outcomes[key] = dict(id=release.id, facts=release.fact_count, canonical=len(selected))
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            directory = next((row for row in await repo.list_releases()
                              if row.region == '西安' and row.reference_year == 2026
                              and row.environment == 'production' and row.data_purpose == 'school_directory'
                              and row.published_at.replace(tzinfo=None) <= now
                              and (row.valid_from is None or row.valid_from.replace(tzinfo=None) <= now)
                              and (row.valid_until is None or row.valid_until.replace(tzinfo=None) > now)), None)
            canonical_ids = {(r['name'], r['code'], r['campus']) for r in selected.values()}
            if directory:
                directory_facts = await repo.all_facts_in_release(directory.id)
                redundant = [f.id for f in directory_facts if f.field == '录取参考线'
                             and f.scope.get('admission_type') in (None, '统招', '统招参考')
                             and any(f.entity_name == name and f.scope.get('school_code') in (None, code)
                                     and f.scope.get('campus') in (None, campus) for name, code, campus in canonical_ids)]
                if redundant:
                    anchor = next(f for f in directory_facts if f.field != '录取参考线')
                    revised = await svc.publish_release(DataReleaseCreate(
                        name='2026 西安城六区学校展示（引用统一录取参考）', region='西安', reference_year=2026,
                        data_purpose='school_directory', usable_for_prediction=False, fact_ids=[anchor.id],
                        base_release_id=directory.id, remove_fact_ids=redundant,
                        notes='同口径录取参考由预测版本中的统一事实提供；其他学校资料沿用。'), ACTOR)
                    outcomes['directory'] = dict(id=revised.id, previous_id=directory.id, removed_duplicates=len(redundant))
            ref = await PublishedReferenceDataService(session).load_historical_bundle('西安', 2027)
            consumed = [r for r in ref.school_references if r.reference_year == 2026 and r.rank and r.school_code]
            if (ref.release_id != outcomes['2026']['id'] or len(consumed) != outcomes['2026']['canonical']
                    or not ref.require_compatible_curve or ref.candidate_count_confidence != 'historical_working_estimate'
                    or len(ref.rank_points) != 123 or sum(plan['year'] == 2026 for plan in ref.school_plans) != 106):
                raise ValueError('预测读取与发布清单不一致')
            historical = await PublishedReferenceDataService(session).load('西安', 2025)
            if (len(historical.rank_points) != 207 or historical.candidate_count is not None
                    or sum(r.rank_kind == 'curve_derived' and r.admission_type == '历史录取参考'
                           for r in historical.school_references) != outcomes['2025']['canonical']):
                raise ValueError('2025 年历史参考读取与发布清单不一致')
            return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', type=Path)
    parser.add_argument('--package', type=Path)
    parser.add_argument('--sha256')
    parser.add_argument('--source-dir', type=Path)
    parser.add_argument('--database', type=Path)
    parser.add_argument('--base-2025')
    parser.add_argument('--base-2026')
    args = parser.parse_args()
    if args.prepare:
        package = prepare()
        args.prepare.write_text(json.dumps(package, ensure_ascii=False, indent=2) + '\n')
        print({y: dict(Counter(r['decision'] for r in p['rows'])) for y, p in package.items()})
        return
    if not all((args.package, args.sha256, args.source_dir, args.database, args.base_2025, args.base_2026)):
        parser.error('需要明确指定数据库、发布清单、清单哈希、原件目录和两年基础版本')
    db = args.database.resolve()
    if not db.is_file() or Path(urlsplit(settings.database_url).path).resolve() != db:
        parser.error('DATABASE_URL 须指向明确指定的现有 SQLite 文件')
    body = args.package.read_bytes()
    if digest(body) != args.sha256:
        parser.error('发布清单哈希不一致')
    print(json.dumps(asyncio.run(apply(json.loads(body), args.source_dir,
                      {'2025': args.base_2025, '2026': args.base_2026})), ensure_ascii=False))


if __name__ == '__main__':
    main()
