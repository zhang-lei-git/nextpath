#!/usr/bin/env python3
"""Batch CLI importer for P2-3 social media admission evidence extraction & recalibration.

Supports CSV, JSONL, and JSON input files with:
  - `--input-file <path>` (CSV / JSONL / JSON)
  - `--dry-run` (strictly read-only preview; never creates or writes DB files)
  - `--mode rule|llm` (default: `rule`; `llm` falls back to `rule` when API key is absent)
  - `--database-url <url>` (defaults to `DATABASE_URL` / `settings.database_url`)
  - `--fact-version <ver>` (optional; defaults to deterministic timestamped social version)
  - `--repo-root <path>` (optional; for loading citywide 2025/2026 calibration contexts)

Strict safety guarantees:
  - ONLY reads/writes `raw_admission_evidence` and `calibrated_admission_fact`.
  - Atomic SQLite transaction with explicit `BEGIN` and full rollback on any error.
  - Idempotent: re-importing identical records skips duplicates cleanly.
  - Cloud backend-only deployment compatible (`/opt/nextpath-api/scripts/import_social_evidence_cli.py`).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from datetime import datetime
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
from app.services.evidence_calibration.ingestion_pipeline import (  # noqa: E402
    commit_social_import,
    preview_social_import,
)
from app.services.evidence_calibration.llm_extractor import SocialPostInput  # noqa: E402
from app.services.evidence_calibration.schemas import AuthorType  # noqa: E402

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


def _parse_bool(raw: Any, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "y", "是", "有"}:
        return True
    if text in {"0", "false", "no", "n", "否", "无"}:
        return False
    return default


def _parse_datetime(raw: Any) -> datetime | None:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _coerce_author_type(raw: Any, default: str) -> AuthorType:
    val = str(raw or default or "unknown").strip().lower()
    for member in AuthorType:
        if member.value == val:
            return member
    return AuthorType.UNKNOWN


STANDARD_CSV_COLUMNS = (
    "platform",
    "source_url",
    "author_name",
    "publish_time",
    "has_primary_artifact",
    "raw_text",
)
RECOGNIZED_TEXT_COLUMNS = (
    "raw_text",
    "content_text",
    "text",
    "content",
    "body",
    "post_text",
)


def _first_nonempty(row: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = row.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _row_to_social_post(
    row: dict[str, Any],
    *,
    default_platform: str,
    default_author_type: str,
    default_has_primary_artifact: bool,
) -> SocialPostInput | None:
    content = _first_nonempty(row, RECOGNIZED_TEXT_COLUMNS)
    if not content:
        return None

    platform = _first_nonempty(row, ("platform", "source_platform")) or default_platform
    retrieval = str(row.get("retrieval_channel") or "").strip()
    if not retrieval:
        retrieval = "platform_ai_search" if platform == "platform_ai_assistant" else "direct_post"
    if retrieval not in {"direct_post", "platform_ai_search", "search_engine_snippet", "parent_submission"}:
        retrieval = "direct_post"

    source_url = _first_nonempty(row, ("source_url", "url", "original_post_url")) or None
    author_handle = _first_nonempty(row, ("author_name", "author_handle")) or None

    return SocialPostInput(
        post_id=str(row["post_id"]).strip() if row.get("post_id") else None,
        source_platform=platform,
        source_url=source_url,
        author_handle=author_handle,
        author_type=_coerce_author_type(row.get("author_type"), default_author_type),
        has_primary_artifact=_parse_bool(row.get("has_primary_artifact"), default_has_primary_artifact),
        publish_time=_parse_datetime(row.get("publish_time")),
        retrieval_channel=retrieval,  # type: ignore[arg-type]
        ai_assistant_name=str(row["ai_assistant_name"]).strip() if row.get("ai_assistant_name") else None,
        is_ai_summary_without_source=_parse_bool(row.get("is_ai_summary_without_source"), False),
        content_text=content,
        origin_cluster_key=str(row["origin_cluster_key"]).strip() if row.get("origin_cluster_key") else None,
    )


def load_social_posts_from_file(
    input_path: Path,
    *,
    default_platform: str = "xiaohongshu",
    default_author_type: str = "unknown",
    default_has_primary_artifact: bool = False,
) -> list[SocialPostInput]:
    """Load social posts from a `.csv`, `.jsonl`, or `.json` file.

    Prioritizes the standard operations guide CSV schema:
      `platform,source_url,author_name,publish_time,has_primary_artifact,raw_text`
    while remaining backward-compatible with legacy column aliases (`source_platform`,
    `author_handle`, `content_text`, etc.). Raises `ValueError` (non-zero CLI exit)
    whenever a non-empty file has unrecognized headers or yields 0 valid posts.
    """
    path = Path(input_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"输入文件不存在：{path}")

    suffix = path.suffix.lower()
    raw_rows: list[dict[str, Any]] = []
    file_text = path.read_text(encoding="utf-8-sig")
    if not file_text.strip():
        raise ValueError(f"输入文件为空：{path}")

    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = [name.strip() for name in (reader.fieldnames or []) if name and name.strip()]
            if not fieldnames:
                raise ValueError(
                    "CSV 缺少有效表头，标准列："
                    + ",".join(STANDARD_CSV_COLUMNS)
                )
            if not any(col in fieldnames for col in RECOGNIZED_TEXT_COLUMNS):
                raise ValueError(
                    f"CSV 表头缺少正文必填列（检测到表头：{', '.join(fieldnames)}）。"
                    f"必须包含 raw_text（或兼容列 content_text / text）；"
                    f"运营采编标准表头为：{','.join(STANDARD_CSV_COLUMNS)}"
                )
            for row in reader:
                if row and any(str(v or "").strip() for v in row.values()):
                    normalized_row = {
                        (k.strip() if isinstance(k, str) else k): v
                        for k, v in row.items()
                        if k is not None
                    }
                    raw_rows.append(normalized_row)
    elif suffix in {".jsonl", ".ndjson"}:
        for line_no, line in enumerate(file_text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            obj = json.loads(stripped)
            if not isinstance(obj, dict):
                raise ValueError(f"JSONL 第 {line_no} 行必须是 JSON 对象")
            raw_rows.append(obj)
    elif suffix == ".json":
        data = json.loads(file_text)
        if isinstance(data, list):
            raw_rows = [dict(r) for r in data if isinstance(r, dict)]
        elif isinstance(data, dict) and isinstance(data.get("items"), list):
            raw_rows = [dict(r) for r in data["items"] if isinstance(r, dict)]
        else:
            raise ValueError("JSON 输入文件必须是对象数组或包含 items 数组的对象")
    else:
        raise ValueError(f"不支持的文件后缀 {suffix}，仅支持 .csv / .jsonl / .json")

    posts: list[SocialPostInput] = []
    for row in raw_rows:
        item = _row_to_social_post(
            row,
            default_platform=default_platform,
            default_author_type=default_author_type,
            default_has_primary_artifact=default_has_primary_artifact,
        )
        if item is not None:
            posts.append(item)

    if not posts:
        raise ValueError(
            "未能从输入文件解析出任何有效社媒记录（0 条）。"
            f"请确认每条记录包含非空的 raw_text（或 content_text）字段；"
            f"标准 CSV 表头为：{','.join(STANDARD_CSV_COLUMNS)}"
        )
    return posts


async def run_cli_import(
    *,
    input_file: Path,
    database_url: str | None = None,
    mode: Literal["rule", "llm"] = "rule",
    dry_run: bool = False,
    fact_version: str | None = None,
    repo_root: Path | None = None,
    default_platform: str = "xiaohongshu",
    default_author_type: str = "unknown",
    default_has_primary_artifact: bool = False,
) -> dict[str, Any]:
    posts = load_social_posts_from_file(
        input_file,
        default_platform=default_platform,
        default_author_type=default_author_type,
        default_has_primary_artifact=default_has_primary_artifact,
    )
    async_url = normalize_async_database_url(database_url)
    sqlite_path = _sqlite_file_path(async_url)

    # For --dry-run when the target SQLite file does not exist yet, preview against an
    # in-memory SQLite DB so we NEVER create the target database file!
    if dry_run and sqlite_path is not None and not sqlite_path.exists():
        mem_engine = _create_isolated_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with mem_engine.begin() as conn:
                await conn.run_sync(lambda sc: Base.metadata.create_all(sc, tables=ALLOWED_TABLES))
            factory = async_sessionmaker(mem_engine, expire_on_commit=False, class_=AsyncSession)
            async with factory() as session:
                report = await preview_social_import(
                    session,
                    posts,
                    mode=mode,
                    repo_root=repo_root,
                )
                return report.model_dump(mode="json")
        finally:
            await mem_engine.dispose()

    if not dry_run and sqlite_path is not None:
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)

    engine = _create_isolated_engine(async_url)
    try:
        if dry_run:
            # Verify tables exist without mutating the target DB; if absent, preview via in-memory DB.
            async with engine.connect() as conn:
                has_tables = await conn.run_sync(
                    lambda sc: sa.inspect(sc).has_table(RawAdmissionEvidence.__tablename__)
                    and sa.inspect(sc).has_table(CalibratedAdmissionFact.__tablename__)
                )
            if not has_tables:
                mem_engine = _create_isolated_engine("sqlite+aiosqlite:///:memory:")
                try:
                    async with mem_engine.begin() as mconn:
                        await mconn.run_sync(
                            lambda sc: Base.metadata.create_all(sc, tables=ALLOWED_TABLES)
                        )
                    factory = async_sessionmaker(mem_engine, expire_on_commit=False, class_=AsyncSession)
                    async with factory() as session:
                        report = await preview_social_import(
                            session,
                            posts,
                            mode=mode,
                            repo_root=repo_root,
                        )
                        return report.model_dump(mode="json")
                finally:
                    await mem_engine.dispose()

            factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            async with factory() as session:
                report = await preview_social_import(
                    session,
                    posts,
                    mode=mode,
                    repo_root=repo_root,
                )
                return report.model_dump(mode="json")

        # Apply mode: ensure ONLY the two P1/P2 tables exist, then commit atomically.
        async with engine.begin() as conn:
            await conn.run_sync(lambda sc: Base.metadata.create_all(sc, tables=ALLOWED_TABLES))

        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with factory() as session:
            report = await commit_social_import(
                session,
                posts,
                mode=mode,
                fact_version=fact_version,
                repo_root=repo_root,
                commit=True,
            )
            return report.model_dump(mode="json")
    finally:
        await engine.dispose()


def _format_text_report(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    is_dry = bool(payload.get("dry_run"))
    lines.append(f"NextPath P2-3 Social Evidence Import ({'dry_run' if is_dry else 'commit'})")
    lines.append(f"Mode: requested={payload.get('mode_requested')} used={payload.get('mode_used')}")
    if payload.get("fallback_reason"):
        lines.append(f"Fallback: {payload['fallback_reason']}")
    if is_dry:
        st = payload.get("stats") or {}
        lines.append(
            f"Posts={st.get('input_post_count', 0)} Extracted={st.get('extracted_candidate_count', 0)} "
            f"Valid={st.get('valid_candidate_count', 0)} New={st.get('new_candidate_count', 0)} "
            f"Duplicates={st.get('duplicate_candidate_count', 0)}"
        )
        lines.append(
            f"Downgraded/Rejected: AI_L4={st.get('ai_summary_without_source_l4_count', 0)} "
            f"Marketing={st.get('marketing_downweighted_count', 0)} "
            f"Incomplete={st.get('rejected_incomplete_count', 0)} "
            f"CrossRegion={st.get('rejected_cross_region_count', 0)}"
        )
        lines.append(f"Affected Schools: {len(payload.get('affected_schools') or [])}")
    else:
        lines.append(
            f"Posts={payload.get('input_post_count', 0)} InsertedTotal={payload.get('inserted_total_count', 0)} "
            f"InsertedValid={payload.get('inserted_valid_count', 0)} "
            f"DuplicateSkipped={payload.get('duplicate_skipped_count', 0)}"
        )
        promos = payload.get("promoted_to_b_high_schools") or []
        alerts = payload.get("red_alert_schools") or []
        lines.append(f"Promoted to B_high: {len(promos)}")
        for item in promos:
            lines.append(
                f"  + {item['school_name']} ({item['admission_type']}): "
                f"{item['before_confidence_grade']} -> {item['after_confidence_grade']} "
                f"(safety_anchor={item['after_safety_anchor_eligible']})"
            )
        if alerts:
            lines.append(f"Red Alerts (frozen_anomaly / major_conflict): {len(alerts)}")
            for item in alerts:
                lines.append(
                    f"  ! {item['school_name']} ({item['admission_type']}): "
                    f"status={item['after_effective_status']} conflict={item['after_conflict_status']}"
                )
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="NextPath P2-3 社媒帖文结构化抽提与批量入库重算 CLI（兼容云端 backend-only 布局）"
    )
    parser.add_argument("--input-file", required=True, help="CSV / JSONL / JSON 社媒线索文件路径")
    parser.add_argument("--dry-run", action="store_true", help="仅试跑抽提与预览，绝不写库")
    parser.add_argument("--mode", choices=("rule", "llm"), default="rule", help="抽提模式：rule 或 llm（默认 rule）")
    parser.add_argument("--database-url", default=None, help="目标数据库连接 URL（如 sqlite+aiosqlite:///...）")
    parser.add_argument("--fact-version", default=None, help="可选：自定义本次重算的 fact_version")
    parser.add_argument("--repo-root", default=None, help="可选：仓库或只读证据根目录（用于加载2025/2026历史基线）")
    parser.add_argument("--default-platform", default="xiaohongshu", help="输入行缺失平台字段时的默认平台")
    parser.add_argument("--default-author-type", default="unknown", help="输入行缺失作者类型时的默认值")
    parser.add_argument(
        "--has-primary-artifact",
        action="store_true",
        help="输入行缺失原图凭证字段时默认视为含原图凭证",
    )
    parser.add_argument("--format", choices=("json", "text"), default="json", help="输出格式（默认 json）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        payload = asyncio.run(
            run_cli_import(
                input_file=Path(args.input_file),
                database_url=args.database_url,
                mode=args.mode,
                dry_run=args.dry_run,
                fact_version=args.fact_version,
                repo_root=Path(args.repo_root) if args.repo_root else None,
                default_platform=args.default_platform,
                default_author_type=args.default_author_type,
                default_has_primary_artifact=args.has_primary_artifact,
            )
        )
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.format == "text":
        print(_format_text_report(payload))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
