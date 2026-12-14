"""Publish the reviewed Xi'an 2026 forecast reference, retaining official plans."""

import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from stage_2026_public_reference import DEFAULT_BUNDLE, DEFAULT_RESULTS, ROOT, build_package, stage
from compare_cohort_scenarios import prepare_reference
from sqlalchemy import text

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.services.data_service import DataService
from app.services.published_reference_data import PublishedReferenceDataService


RELEASE_NAME = '2026 西安城六区历史预测参考 v1（分段与31校）'


def package_for_release():
    tests = ROOT / 'docs/testing'
    package = build_package(DEFAULT_BUNDLE, DEFAULT_RESULTS, tests / 'phase-two-low-score-20261126/evidence.json')
    review = json.loads((tests / 'phase-two-2026-evidence-review-20261127/evidence-review.json').read_text())
    _, schools = prepare_reference(package, review, DEFAULT_BUNDLE)
    keys = {(row['school_code'], row['campus']) for row in schools}
    package['schools'] = [row for row in package['schools'] if (row['code'], row['campus']) in keys]
    if len(package['schools']) != 31:
        raise ValueError('逐校复核结果已变更，请重新核对发布范围')
    package['curve']['require_compatible_curve'] = True
    return package


async def publish(package, base_release_id):
    async with engine.begin() as connection:
        await connection.execute(text('BEGIN IMMEDIATE'))
        # Keep the release and consumer verification in one outer transaction.
        async with SessionLocal(bind=connection, join_transaction_mode='rollback_only') as session:
            repository = DataService(session).repository
            base = await repository.latest_release('西安', 2026)
            if not base or base.id != base_release_id:
                raise ValueError('2026 基础版本已变更，请重新核对发布差异')
            facts = await repository.all_facts_in_release(base.id)
            if Counter(fact.field for fact in facts) != {'招生计划': 106}:
                raise ValueError('基础版本不再是已核对的106条计划')
            release_id = await stage(session, package, display=False, forecast_release_name=RELEASE_NAME,
                                     base_release_id=base.id)
            effective = await PublishedReferenceDataService(session).load_historical_bundle('西安', 2027)
            if (not effective or effective.release_id != release_id or effective.reference_year != 2026
                    or not effective.require_compatible_curve
                    or effective.candidate_count_confidence != 'historical_working_estimate'
                    or len(effective.rank_points) != 123
                    or sum(row.reference_year == 2026 for row in effective.school_references) != 31
                    or sum(row['year'] == 2026 for row in effective.school_plans) != 106):
                raise ValueError('预测消费与发布清单不一致，取消发布')
            return {'release_id': release_id, 'base_release_id': base.id, 'reference_year': 2026,
                    'curve_points': 123, 'school_references': 31, 'plans': 106}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', type=Path, help='从仓库原件和审核记录生成发布包')
    parser.add_argument('--package', type=Path, help='已在隔离数据库验收的发布包')
    parser.add_argument('--database', type=Path)
    parser.add_argument('--base-release-id')
    parser.add_argument('--sha256', help='隔离验收通过的发布包 SHA256')
    args = parser.parse_args()
    if args.prepare:
        args.prepare.write_text(json.dumps(package_for_release(), ensure_ascii=False, indent=2) + '\n')
        return
    if not args.package or not args.database or not args.base_release_id or not args.sha256:
        parser.error('发布需要指定发布包、SHA256、数据库和基础版本 ID')
    database = args.database.resolve()
    if not database.is_file() or Path(urlsplit(settings.database_url).path).resolve() != database:
        parser.error('DATABASE_URL 必须指向明确指定的现有 SQLite 数据库')
    body = args.package.read_bytes()
    if hashlib.sha256(body).hexdigest() != args.sha256:
        parser.error('发布包 SHA256 与验收记录不符')
    print(json.dumps(asyncio.run(publish(json.loads(body), args.base_release_id)), ensure_ascii=False))


if __name__ == '__main__':
    main()
