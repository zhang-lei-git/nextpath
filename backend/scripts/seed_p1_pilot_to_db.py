#!/usr/bin/env python3
"""Idempotent P1/P2 evidence & calibration seeding script (`pilot27` and `all116`).

Supports both:
  - `--scope pilot27` (default, 100% backward compatible): Beilin 15 + Lianhu 12 = 27 schools.
  - `--scope all116` (or `--all-schools`): All 116 Xi'an Six-District schools from
    `legacy-school-details.json` via `citywide_loader.py`.

Strict safety guarantees:
  - ONLY reads/writes `raw_admission_evidence` and `calibrated_admission_fact`.
  - NEVER touches `data_facts`, `data_releases`, `student_profiles`, `exams`,
    `student_reports`, or any other production business table.
  - Atomic transaction on SQLite/SQLAlchemy: any mid-run error rolls back both
    raw evidence and calibrated facts (no partial residue).
  - Strictly idempotent: running repeatedly with the same `--scope` and `--fact-version`
    produces identical row counts and IDs with zero duplicates; switching
    `--fact-version` cleanly supersedes previous active versions so only a
    single active fact set remains live.
  - Cloud backend-only deployment compatible: works directly under
    `/opt/nextpath-api/scripts/seed_p1_pilot_to_db.py` with `--repo-root`
    (alias `--evidence-root` or env `NEXT_PATH_EVIDENCE_ROOT`).
  - Supports `--dry-run` (performs zero writes to the target database).

Usage:
  python scripts/seed_p1_pilot_to_db.py --list-evidence-files
  python scripts/seed_p1_pilot_to_db.py --scope all116 --dry-run --repo-root /opt/nextpath-pilot-evidence --database-url sqlite+aiosqlite:////var/lib/nextpath/nextpath.db
  python scripts/seed_p1_pilot_to_db.py --scope all116 --repo-root /opt/nextpath-pilot-evidence --database-url sqlite+aiosqlite:////var/lib/nextpath/nextpath.db
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import sys
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


def _resolve_backend_dir() -> Path:
    """Resolve the directory containing `app/` in both repo checkout and cloud backend-only layouts."""
    script_parent = Path(__file__).resolve().parents[1]
    if (script_parent / "app").is_dir():
        return script_parent
    if (script_parent / "backend" / "app").is_dir():
        return script_parent / "backend"
    return script_parent


BACKEND_DIR = _resolve_backend_dir()
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.domain.base import Base  # noqa: E402
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence  # noqa: E402
from app.services.evidence_calibration.citywide_loader import (  # noqa: E402
    build_citywide_2026_calibration_contexts,
    load_citywide_dataset_bundle,
    make_citywide_scope,
)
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
    OPTIONAL_PILOT_EVIDENCE_FILES,
    REQUIRED_PILOT_EVIDENCE_FILES,
    default_repo_root,
    find_missing_pilot_evidence_files,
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
DEFAULT_CITYWIDE_FACT_VERSION = "citywide_2026_v1"
VALID_SCOPES: tuple[str, ...] = ("pilot27", "all116")
ALLOWED_TABLES = (
    RawAdmissionEvidence.__table__,
    CalibratedAdmissionFact.__table__,
)


class PilotEvidenceMissingError(FileNotFoundError):
    """Raised during preflight when required read-only pilot evidence files are missing."""

    def __init__(self, evidence_root: Path, missing_files: list[str]) -> None:
        self.evidence_root = evidence_root
        self.missing_files = list(missing_files)
        missing_lines = "\n".join(f"  - {rel}" for rel in self.missing_files)
        optional_lines = "\n".join(f"  - {rel}" for rel in OPTIONAL_PILOT_EVIDENCE_FILES)
        message = (
            f"未找到完整的 P1 27 校试点只读证据文件（当前检索目录：{evidence_root}）。\n"
            f"缺失必需文件（共 {len(self.missing_files)} 项）：\n"
            f"{missing_lines}\n"
            f"可选补充文件（存在时自动读取）：\n"
            f"{optional_lines}\n"
            "处理指引：请将仓库内上述只读 `docs/...` 目录按原相对路径同步到服务器（例如 `/opt/nextpath-pilot-evidence`），"
            "然后显式传入 `--repo-root /opt/nextpath-pilot-evidence`（或 `--evidence-root` / 环境变量 `NEXT_PATH_EVIDENCE_ROOT`）重新执行。\n"
            "可运行 `--list-evidence-files` 查看全部 10 个必需证据文件清单。"
        )
        super().__init__(message)


def resolve_evidence_root(repo_root: str | Path | None) -> Path:
    if repo_root is not None and str(repo_root).strip():
        return Path(repo_root).expanduser().resolve()
    return default_repo_root()


def validate_pilot_evidence_root(evidence_root: Path) -> None:
    """Preflight check ensuring all required read-only pilot evidence files exist before any DB action."""
    missing = find_missing_pilot_evidence_files(evidence_root)
    if missing:
        raise PilotEvidenceMissingError(evidence_root, missing)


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
    """Create an async engine with explicit SQLite BEGIN/SAVEPOINT atomicity."""
    engine = create_async_engine(async_url, pool_pre_ping=True)
    if async_url.startswith("sqlite"):
        @sa.event.listens_for(engine.sync_engine, "connect")
        def _configure_sqlite(dbapi_connection, _connection_record) -> None:
            # Disable pysqlite implicit transactions so SQLAlchemy emits explicit BEGIN
            # and nested SAVEPOINTs roll back atomically with the outer transaction.
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=5000")
            finally:
                cursor.close()

        @sa.event.listens_for(engine.sync_engine, "begin")
        def _do_sqlite_begin(conn) -> None:
            conn.exec_driver_sql("BEGIN")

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


def _load_scope_bundle_and_contexts(
    evidence_root: Path,
    *,
    scope: Literal["pilot27", "all116"],
):
    if scope == "all116":
        bundle = load_citywide_dataset_bundle(evidence_root)
        contexts = build_citywide_2026_calibration_contexts(bundle)
        return bundle, contexts, make_citywide_scope
    if scope == "pilot27":
        bundle = load_pilot_dataset_bundle(evidence_root)
        pilot_contexts = _build_2026_calibration_contexts(bundle)
        # Re-key by school_id for uniform collision-safe lookup.
        contexts = {s.school_id: pilot_contexts[s.school_code] for s in bundle.schools}
        return bundle, contexts, _make_scope
    raise ValueError(f"Unsupported scope: {scope!r} (expected one of {VALID_SCOPES})")


def _default_fact_version_for_scope(scope: Literal["pilot27", "all116"]) -> str:
    return DEFAULT_CITYWIDE_FACT_VERSION if scope == "all116" else DEFAULT_FACT_VERSION


def _collect_dry_run_preview(
    evidence_root: Path,
    *,
    fact_version: str,
    scope: Literal["pilot27", "all116"] = "pilot27",
) -> dict[str, Any]:
    bundle, contexts, scope_builder = _load_scope_bundle_and_contexts(evidence_root, scope=scope)
    config = CalibrationConfig()

    all_raw = bundle.all_raw_evidence
    raw_by_id = {item.id: item for item in all_raw}

    by_scope_key: dict[tuple[str, str], list[RawEvidenceInput]] = {}
    for item in all_raw:
        if item.reference_year == 2026 and item.metric_type == MetricType.CUTOFF_SCORE and item.school_id:
            by_scope_key.setdefault((item.school_id, item.admission_type.value), []).append(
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
            ev_list = by_scope_key.get((spec.school_id, adm_type.value), [])
            if adm_type == AdmissionType.DIRECTED_TO_GENERAL and not ev_list:
                continue
            cal_scope = scope_builder(spec, reference_year=2026, admission_type=adm_type)
            output = run_cross_validation_engine(
                cal_scope,
                ev_list,
                context=contexts[spec.school_id],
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
                        "campus": spec.campus,
                        "admission_type": adm_type.value,
                        "score": raw_item.numeric_min if raw_item else None,
                        "source_platform": raw_item.source_platform if raw_item else None,
                        "publisher": (raw_item.raw_payload_json or {}).get("publisher") if raw_item else None,
                    }
                )

    district_counts = dict(sorted(Counter(s.district for s in bundle.schools).items()))
    return {
        "scope": scope,
        "target_schools_count": len(bundle.schools),
        "pilot_schools_count": len(bundle.schools),
        "district_school_counts": district_counts,
        "ingested_raw_evidence_count": len(all_raw),
        "calibrated_scopes_count": calibrated_count,
        "general_grade_distribution": general_grades,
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
    fact_version: str | None = None,
    repo_root: str | Path | None = None,
    scope: Literal["pilot27", "all116"] = "pilot27",
) -> dict[str, Any]:
    """Atomically and idempotently seed pilot27 or all116 evidence into ONLY the two P1 tables."""
    if scope not in VALID_SCOPES:
        raise ValueError(f"Unsupported scope: {scope!r} (expected one of {VALID_SCOPES})")
    resolved_fact_version = (fact_version or "").strip() or _default_fact_version_for_scope(scope)
    evidence_root = resolve_evidence_root(repo_root)
    validate_pilot_evidence_root(evidence_root)

    explicit_db = bool((database_url or "").strip() or os.getenv("DATABASE_URL", "").strip())
    async_url = normalize_async_database_url(database_url)
    before_counts = await _read_table_counts(async_url)

    warning: str | None = None
    sqlite_path = _sqlite_file_path(async_url)
    if not explicit_db and sqlite_path is not None and sqlite_path.parent.name == "var":
        warning = (
            f"未显式指定 --database-url 或 DATABASE_URL，当前指向默认本地路径 {sqlite_path}；"
            "云端执行时请显式传入 --database-url sqlite+aiosqlite:////var/lib/nextpath/nextpath.db。"
        )

    if dry_run:
        preview = _collect_dry_run_preview(
            evidence_root,
            fact_version=resolved_fact_version,
            scope=scope,
        )
        return {
            "mode": "dry_run",
            "database_url": async_url,
            "evidence_root": str(evidence_root),
            "fact_version": resolved_fact_version,
            "tables_touched": [],
            "allowed_tables": [t.name for t in ALLOWED_TABLES],
            "warning": warning,
            "before": before_counts,
            "after": before_counts,
            "projected_seed": {
                "raw_evidence_items": preview["ingested_raw_evidence_count"],
                "calibrated_fact_items": preview["calibrated_scopes_count"],
            },
            **preview,
        }

    if sqlite_path is not None:
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)

    bundle, contexts, scope_builder = _load_scope_bundle_and_contexts(evidence_root, scope=scope)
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

        # Single atomic transaction: any mid-run exception rolls back ALL raw & fact writes.
        async with session_factory() as session:
            async with session.begin():
                service = EvidenceCalibrationService(session)
                await service.ingest_raw_evidence(all_raw, commit=False)

                for spec in bundle.schools:
                    # 1. Calibrate 2026 统招 (all schools in target scope)
                    gen_scope = scope_builder(spec, reference_year=2026, admission_type=AdmissionType.GENERAL)
                    gen_fact = await service.calibrate_scope(
                        gen_scope,
                        context=contexts[spec.school_id],
                        fact_version=resolved_fact_version,
                        supersede_previous=True,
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
                        d2g_scope = scope_builder(
                            spec,
                            reference_year=2026,
                            admission_type=AdmissionType.DIRECTED_TO_GENERAL,
                        )
                        d2g_fact = await service.calibrate_scope(
                            d2g_scope,
                            context=contexts[spec.school_id],
                            fact_version=resolved_fact_version,
                            supersede_previous=True,
                            commit=False,
                        )
                        calibrated_facts.append(d2g_fact)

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
                        "campus": fact.campus,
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
        "scope": scope,
        "database_url": async_url,
        "evidence_root": str(evidence_root),
        "fact_version": resolved_fact_version,
        "tables_touched": [t.name for t in ALLOWED_TABLES],
        "warning": warning,
        "target_schools_count": len(bundle.schools),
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
        "general_grade_distribution": general_grades,
        "general_27_grade_distribution": general_grades,
        "all_calibrated_grade_distribution": all_grades,
        "conflict_status_distribution": dict(sorted(conflict_dist.items())),
        "safety_anchor_eligible_count": safety_eligible,
        "safety_anchor_intercepted_count": safety_intercepted,
        "excluded_outliers_count": len(outliers),
        "excluded_outliers": outliers,
    }


def _format_text_summary(summary: dict[str, Any]) -> str:
    scope_val = summary.get("scope", "pilot27")
    school_cnt = summary.get("target_schools_count", summary.get("pilot_schools_count", 0))
    header = (
        f"P1 Pilot Seed Summary ({summary['mode']})"
        if scope_val == "pilot27"
        else f"P2 Citywide 116-School Seed Summary ({summary['mode']})"
    )
    lines = [
        header,
        f"Scope         : {scope_val}",
        f"Database      : {summary['database_url']}",
        f"Evidence Root : {summary['evidence_root']}",
        f"Fact Version  : {summary['fact_version']}",
        f"Tables Touched: {', '.join(summary['tables_touched']) or '(none - dry-run)'}",
        f"Target Schools: {school_cnt} ({summary['district_school_counts']})",
        f"Before Rows   : raw={summary['before']['raw_evidence_rows']}, facts={summary['before']['calibrated_fact_rows']} (active={summary['before']['active_calibrated_fact_rows']})",
        f"After Rows    : raw={summary['after']['raw_evidence_rows']}, facts={summary['after']['calibrated_fact_rows']} (active={summary['after']['active_calibrated_fact_rows']})",
        f"{school_cnt}-School 统招 Grades : {summary.get('general_grade_distribution', summary['general_27_grade_distribution'])}",
        f"All Calibrated Grades : {summary['all_calibrated_grade_distribution']}",
        f"Conflict Distribution : {summary['conflict_status_distribution']}",
        f"Safety Anchors        : eligible={summary['safety_anchor_eligible_count']}, intercepted={summary['safety_anchor_intercepted_count']}",
    ]
    if summary.get("warning"):
        lines.append(f"Warning       : {summary['warning']}")
    lines.append(f"Excluded Outliers ({summary['excluded_outliers_count']}):")
    for item in summary["excluded_outliers"]:
        lines.append(
            f"  - {item['school_name']} ({item['school_code']}, {item['admission_type']}): "
            f"{item['score']} [{item['source_platform']} / {item['publisher']}]"
        )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Idempotently seed P1 pilot27 or P2 citywide all116 raw evidence & calibrated facts into ONLY P1 tables."
    )
    parser.add_argument(
        "--scope",
        choices=VALID_SCOPES,
        default="pilot27",
        help="Target school roster scope: `pilot27` (default, Beilin+Lianhu 27 schools) or `all116` (all 116 Xi'an schools).",
    )
    parser.add_argument(
        "--all-schools",
        action="store_true",
        help="Shortcut for `--scope all116` (seed all 116 Xi'an schools).",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Target SQLAlchemy database URL (defaults to DATABASE_URL / app settings; in production pass sqlite+aiosqlite:////var/lib/nextpath/nextpath.db).",
    )
    parser.add_argument(
        "--repo-root",
        "--evidence-root",
        dest="repo_root",
        default=None,
        help="Directory containing read-only `docs/...` evidence files (also configurable via NEXT_PATH_EVIDENCE_ROOT).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview calibration results and row counts without writing to the target database.",
    )
    parser.add_argument(
        "--fact-version",
        default=None,
        help=(
            f"Calibrated fact_version key (default: {DEFAULT_FACT_VERSION} for pilot27, "
            f"{DEFAULT_CITYWIDE_FACT_VERSION} for all116; switching versions supersedes previous active facts)."
        ),
    )
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output summary format (default: json).",
    )
    parser.add_argument(
        "--list-evidence-files",
        action="store_true",
        help="Print the manifest of required and optional read-only evidence files and exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list_evidence_files:
        manifest = {
            "required_files": list(REQUIRED_PILOT_EVIDENCE_FILES),
            "optional_files": list(OPTIONAL_PILOT_EVIDENCE_FILES),
            "legacy_reference_file": "app/services/reference/legacy-school-details.json",
        }
        if args.format == "text":
            print("Required evidence files (10):")
            for rel in manifest["required_files"]:
                print(f"  - {rel}")
            print("Optional evidence files (1):")
            for rel in manifest["optional_files"]:
                print(f"  - {rel}")
            print(f"Legacy reference file: {manifest['legacy_reference_file']}")
        else:
            print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    effective_scope: Literal["pilot27", "all116"] = "all116" if args.all_schools else args.scope

    try:
        summary = asyncio.run(
            run_seed_pilot_to_db(
                database_url=args.database_url,
                dry_run=args.dry_run,
                fact_version=args.fact_version,
                repo_root=args.repo_root,
                scope=effective_scope,
            )
        )
    except PilotEvidenceMissingError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.format == "text":
        print(_format_text_summary(summary))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
