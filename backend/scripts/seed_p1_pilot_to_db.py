#!/usr/bin/env python3
"""Idempotent 27-school P1 pilot evidence & calibration seeding script.

Reuses P1-2 `pilot_loader.py` (Beilin 15 + Lianhu 12 = 27 schools, 263 real
multi-source evidence rows) and P1-1 `EvidenceCalibrationService`.

Strict safety guarantees:
  - ONLY reads/writes `raw_admission_evidence` and `calibrated_admission_fact`.
  - NEVER touches `data_facts`, `data_releases`, `student_profiles`, `exams`,
    `student_reports`, or any other production business table.
  - Strictly idempotent: running repeatedly against the same database produces
    identical row counts with zero duplicate rows.
  - Supports `--dry-run` (performs zero writes to the target database).

Usage:
  backend/.venv/bin/python backend/scripts/seed_p1_pilot_to_db.py --dry-run
  backend/.venv/bin/python backend/scripts/seed_p1_pilot_to_db.py --database-url sqlite+aiosqlite:////path/to/nextpath.db
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import sys
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.domain.base import Base  # noqa: E402
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence  # noqa: E402
from app.services.evidence_calibration.cross_validation_engine import (  # noqa: E402
    CalibrationConfig,
    run_cross_validation_engine,
)
from app.services.evidence_calibration.pilot_blind_test import (  # noqa: E402
    _build_2026_calibration_contexts,
    _make_scope,
)
from app.services.evidence_calibration.pilot_loader import (  # noqa: E402
    ADMISSION_UNIT_XIAN_SIX,
    load_pilot_dataset_bundle,
)
from app.services.evidence_calibration.schemas import (  # noqa: E402
    AdmissionType,
    ConfidenceGrade,
    EffectiveStatus,
    MetricType,
    RawEvidenceInput,
)
from app.services.evidence_calibration.service import EvidenceCalibrationService  # noqa: E402

DEFAULT_FACT_VERSION = "pilot_2026_v1"
ALLOWED_TABLES = (
    RawAdmissionEvidence.__table__,
    CalibratedAdmissionFact.__table__,
)


def normalize_async_database_url(database_url: str | None) -> str:
    raw = (database_url or "").strip() or os.getenv("DATABASE_URL", "").strip() or settings.database_url
    if raw.startswith("sqlite:///") and not raw.startswith("sqlite+aiosqlite:///"):
        return "sqlite+aiosqlite:///" + raw[len("sqlite:///") :]
    return raw


def _sqlite_file_path(async_url: str) -> Path | None:
    prefix = "sqlite+aiosqlite:///"
    if not async_url.startswith(prefix):
        return None
    path_str = async_url[len(prefix) :]
    if not path_str or path_str == ":memory:":
        return None
    return Path(path_str)


def _create_isolated_engine(async_url: str) -> AsyncEngine:
    engine = create_async_engine(async_url, pool_pre_ping=True)
    if async_url.startswith("sqlite"):
        @sa.event.listens_for(engine.sync_engine, "connect")
        def _configure_sqlite(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=5000")
            finally:
                cursor.close()
    return engine


async def _read_table_counts(async_url: str) -> dict[str, int]:
    """Read current row counts of ONLY the two P1 tables without creating files or tables."""
    sqlite_path = _sqlite_file_path(async_url)
    if sqlite_path is not None and not sqlite_path.exists():
        return {
            "raw_evidence_rows": 0,
            "calibrated_fact_rows": 0,
            "active_calibrated_fact_rows": 0,
        }

    engine = _create_isolated_engine(async_url)
    try:
        async with engine.connect() as conn:
            def _inspect_and_count(sync_conn) -> dict[str, int]:
                inspector = sa.inspect(sync_conn)
                has_raw = inspector.has_table(RawAdmissionEvidence.__tablename__)
                has_fact = inspector.has_table(CalibratedAdmissionFact.__tablename__)
                raw_cnt = 0
                fact_cnt = 0
                active_fact_cnt = 0
                if has_raw:
                    raw_cnt = int(
                        sync_conn.execute(
                            sa.select(sa.func.count()).select_from(RawAdmissionEvidence.__table__)
                        ).scalar_one()
                    )
                if has_fact:
                    fact_cnt = int(
                        sync_conn.execute(
                            sa.select(sa.func.count()).select_from(CalibratedAdmissionFact.__table__)
                        ).scalar_one()
                    )
                    active_fact_cnt = int(
                        sync_conn.execute(
                            sa.select(sa.func.count())
                            .select_from(CalibratedAdmissionFact.__table__)
                            .where(
                                CalibratedAdmissionFact.__table__.c.effective_status
                                != EffectiveStatus.SUPERSEDED.value
                            )
                        ).scalar_one()
                    )
                return {
                    "raw_evidence_rows": raw_cnt,
                    "calibrated_fact_rows": fact_cnt,
                    "active_calibrated_fact_rows": active_fact_cnt,
                }

            return await conn.run_sync(_inspect_and_count)
    finally:
        await engine.dispose()


def _grade_counter_template() -> dict[str, int]:
    return {
        ConfidenceGrade.A_OFFICIAL.value: 0,
        ConfidenceGrade.B_HIGH.value: 0,
        ConfidenceGrade.C_MEDIUM.value: 0,
        ConfidenceGrade.D_LOW_LEAD.value: 0,
    }


def _collect_dry_run_preview(
    repo_root: Path,
    *,
    fact_version: str,
) -> dict[str, Any]:
    bundle = load_pilot_dataset_bundle(repo_root)
    contexts = _build_2026_calibration_contexts(bundle)
    config = CalibrationConfig()

    all_raw = bundle.all_raw_evidence
    raw_by_id = {item.id: item for item in all_raw}

    # Index 2026 cutoff_score rows by (school_code, admission_type) for pure in-memory calibration.
    by_scope_key: dict[tuple[str, str], list[RawEvidenceInput]] = {}
    for item in all_raw:
        if item.reference_year == 2026 and item.metric_type == MetricType.CUTOFF_SCORE and item.school_code:
            by_scope_key.setdefault((item.school_code, item.admission_type.value), []).append(
                RawEvidenceInput(**item.model_dump())
            )

    general_grades = _grade_counter_template()
    all_grades = _grade_counter_template()
    conflict_dist: Counter[str] = Counter()
    outliers: list[dict[str, Any]] = []
    safety_eligible = 0
    safety_intercepted = 0
    calibrated_count = 0

    for spec in bundle.schools:
        for adm_type in (AdmissionType.GENERAL, AdmissionType.DIRECTED_TO_GENERAL):
            ev_list = by_scope_key.get((spec.school_code, adm_type.value), [])
            if adm_type == AdmissionType.DIRECTED_TO_GENERAL and not ev_list:
                continue
            scope = _make_scope(spec, reference_year=2026, admission_type=adm_type)
            output = run_cross_validation_engine(
                scope,
                ev_list,
                context=contexts[spec.school_code],
                fact_version=fact_version,
                config=config,
            )
            calibrated_count += 1
            grade_val = output.confidence_grade.value
            all_grades[grade_val] = all_grades.get(grade_val, 0) + 1
            if adm_type == AdmissionType.GENERAL:
                general_grades[grade_val] = general_grades.get(grade_val, 0) + 1
            conflict_dist[output.conflict_status.value] += 1
            if output.can_serve_as_safety_anchor:
                safety_eligible += 1
            else:
                safety_intercepted += 1
            for oid in output.outlier_evidence_ids_json:
                raw_item = raw_by_id.get(oid)
                outliers.append(
                    {
                        "evidence_id": oid,
                        "school_code": spec.school_code,
                        "school_name": spec.school_name,
                        "admission_type": adm_type.value,
                        "score": raw_item.numeric_min if raw_item else None,
                        "source_platform": raw_item.source_platform if raw_item else None,
                        "publisher": (raw_item.raw_payload_json or {}).get("publisher") if raw_item else None,
                    }
                )

    district_counts = dict(sorted(Counter(s.district for s in bundle.schools).items()))
    return {
        "pilot_schools_count": len(bundle.schools),
        "district_school_counts": district_counts,
        "ingested_raw_evidence_count": len(all_raw),
        "calibrated_scopes_count": calibrated_count,
        "general_27_grade_distribution": general_grades,
        "all_calibrated_grade_distribution": all_grades,
        "conflict_status_distribution": dict(sorted(conflict_dist.items())),
        "safety_anchor_eligible_count": safety_eligible,
        "safety_anchor_intercepted_count": safety_intercepted,
        "excluded_outliers_count": len(outliers),
        "excluded_outliers": outliers,
    }


async def run_seed_pilot_to_db(
    *,
    database_url: str | None = None,
    dry_run: bool = False,
    fact_version: str = DEFAULT_FACT_VERSION,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Idempotently seed 27-school pilot raw evidence & calibrated facts into ONLY the two P1 tables."""
    root = repo_root or REPO_ROOT
    async_url = normalize_async_database_url(database_url)
    before_counts = await _read_table_counts(async_url)

    if dry_run:
        preview = _collect_dry_run_preview(root, fact_version=fact_version)
        return {
            "mode": "dry_run",
            "database_url": async_url,
            "fact_version": fact_version,
            "tables_touched": [],
            "allowed_tables": [t.name for t in ALLOWED_TABLES],
            "before": before_counts,
            "after": before_counts,
            "projected_seed": {
                "raw_evidence_items": preview["ingested_raw_evidence_count"],
                "calibrated_fact_items": preview["calibrated_scopes_count"],
            },
            **preview,
        }

    # Ensure SQLite parent directory exists if applying to a file DB.
    sqlite_path = _sqlite_file_path(async_url)
    if sqlite_path is not None:
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)

    bundle = load_pilot_dataset_bundle(root)
    contexts = _build_2026_calibration_contexts(bundle)
    all_raw = bundle.all_raw_evidence
    raw_by_id = {item.id: item for item in all_raw}

    engine = _create_isolated_engine(async_url)
    try:
        # Strictly create ONLY the two P1 tables if missing (never touches any legacy/business table).
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: Base.metadata.create_all(
                    sync_conn,
                    tables=list(ALLOWED_TABLES),
                    checkfirst=True,
                )
            )

        session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        general_grades = _grade_counter_template()
        all_grades = _grade_counter_template()
        conflict_dist: Counter[str] = Counter()
        outliers: list[dict[str, Any]] = []
        safety_eligible = 0
        safety_intercepted = 0
        calibrated_facts: list[CalibratedAdmissionFact] = []

        async with session_factory() as session:
            service = EvidenceCalibrationService(session)
            await service.ingest_raw_evidence(all_raw, commit=False)

            for spec in bundle.schools:
                # 1. Calibrate 2026 统招 (all 27 pilot schools)
                gen_scope = _make_scope(spec, reference_year=2026, admission_type=AdmissionType.GENERAL)
                gen_fact = await service.calibrate_scope(
                    gen_scope,
                    context=contexts[spec.school_code],
                    fact_version=fact_version,
                    supersede_previous=False,
                    commit=False,
                )
                calibrated_facts.append(gen_fact)

                # 2. Calibrate 2026 定转统 (strictly separate caliber where raw rows exist)
                d2g_raws = await service.repository.list_raw_evidence(
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    school_code=spec.school_code,
                    school_name=spec.school_name,
                    campus=spec.campus,
                    reference_year=2026,
                    batch=spec.batch,
                    admission_type=AdmissionType.DIRECTED_TO_GENERAL.value,
                    metric_type=MetricType.CUTOFF_SCORE.value,
                )
                if d2g_raws:
                    d2g_scope = _make_scope(
                        spec,
                        reference_year=2026,
                        admission_type=AdmissionType.DIRECTED_TO_GENERAL,
                    )
                    d2g_fact = await service.calibrate_scope(
                        d2g_scope,
                        context=contexts[spec.school_code],
                        fact_version=fact_version,
                        supersede_previous=False,
                        commit=False,
                    )
                    calibrated_facts.append(d2g_fact)

            await session.commit()

        for fact in calibrated_facts:
            grade_val = fact.confidence_grade
            all_grades[grade_val] = all_grades.get(grade_val, 0) + 1
            if fact.admission_type == AdmissionType.GENERAL.value:
                general_grades[grade_val] = general_grades.get(grade_val, 0) + 1
            conflict_dist[fact.conflict_status] += 1
            if fact.can_serve_as_safety_anchor:
                safety_eligible += 1
            else:
                safety_intercepted += 1
            for oid in fact.outlier_evidence_ids_json or []:
                raw_item = raw_by_id.get(oid)
                outliers.append(
                    {
                        "evidence_id": oid,
                        "school_code": fact.school_code,
                        "school_name": fact.school_name,
                        "admission_type": fact.admission_type,
                        "score": raw_item.numeric_min if raw_item else None,
                        "source_platform": raw_item.source_platform if raw_item else None,
                        "publisher": (raw_item.raw_payload_json or {}).get("publisher") if raw_item else None,
                    }
                )
    finally:
        await engine.dispose()

    after_counts = await _read_table_counts(async_url)
    district_counts = dict(sorted(Counter(s.district for s in bundle.schools).items()))
    return {
        "mode": "apply",
        "database_url": async_url,
        "fact_version": fact_version,
        "tables_touched": [t.name for t in ALLOWED_TABLES],
        "pilot_schools_count": len(bundle.schools),
        "district_school_counts": district_counts,
        "before": before_counts,
        "after": after_counts,
        "delta": {
            "raw_evidence_rows": after_counts["raw_evidence_rows"] - before_counts["raw_evidence_rows"],
            "calibrated_fact_rows": after_counts["calibrated_fact_rows"] - before_counts["calibrated_fact_rows"],
            "active_calibrated_fact_rows": after_counts["active_calibrated_fact_rows"]
            - before_counts["active_calibrated_fact_rows"],
        },
        "ingested_raw_evidence_count": len(all_raw),
        "calibrated_scopes_count": len(calibrated_facts),
        "general_27_grade_distribution": general_grades,
        "all_calibrated_grade_distribution": all_grades,
        "conflict_status_distribution": dict(sorted(conflict_dist.items())),
        "safety_anchor_eligible_count": safety_eligible,
        "safety_anchor_intercepted_count": safety_intercepted,
        "excluded_outliers_count": len(outliers),
        "excluded_outliers": outliers,
    }


def _format_text_summary(summary: dict[str, Any]) -> str:
    lines = [
        f"P1 Pilot Seed Summary ({summary['mode']})",
        f"Database      : {summary['database_url']}",
        f"Fact Version  : {summary['fact_version']}",
        f"Tables Touched: {', '.join(summary['tables_touched']) or '(none - dry-run)'}",
        f"Pilot Schools : {summary['pilot_schools_count']} ({summary['district_school_counts']})",
        f"Before Rows   : raw={summary['before']['raw_evidence_rows']}, facts={summary['before']['calibrated_fact_rows']} (active={summary['before']['active_calibrated_fact_rows']})",
        f"After Rows    : raw={summary['after']['raw_evidence_rows']}, facts={summary['after']['calibrated_fact_rows']} (active={summary['after']['active_calibrated_fact_rows']})",
        f"27-School 统招 Grades : {summary['general_27_grade_distribution']}",
        f"All Calibrated Grades : {summary['all_calibrated_grade_distribution']}",
        f"Conflict Distribution : {summary['conflict_status_distribution']}",
        f"Safety Anchors        : eligible={summary['safety_anchor_eligible_count']}, intercepted={summary['safety_anchor_intercepted_count']}",
        f"Excluded Outliers ({summary['excluded_outliers_count']}):",
    ]
    for item in summary["excluded_outliers"]:
        lines.append(
            f"  - {item['school_name']} ({item['school_code']}, {item['admission_type']}): "
            f"{item['score']} [{item['source_platform']} / {item['publisher']}]"
        )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Idempotently seed P1 27-school pilot raw evidence & calibrated facts into ONLY P1 tables."
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Target SQLAlchemy database URL (defaults to app settings.database_url / DATABASE_URL).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview calibration results and row counts without writing to the target database.",
    )
    parser.add_argument(
        "--fact-version",
        default=DEFAULT_FACT_VERSION,
        help=f"Calibrated fact_version key (default: {DEFAULT_FACT_VERSION}).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output summary format (default: json).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = asyncio.run(
        run_seed_pilot_to_db(
            database_url=args.database_url,
            dry_run=args.dry_run,
            fact_version=args.fact_version,
        )
    )
    if args.format == "text":
        print(_format_text_summary(summary))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
