#!/usr/bin/env python3
"""Safe CLI for previewing and publishing calibrated admission facts into DataRelease.

Supports:
  - `--dry-run`: strictly read-only preview (zero DB writes)
  - `--include-active-c-medium`: explicitly include active non-bimodal C_medium schools
    alongside A_official / B_high (mapped to `observation` with safety_anchor_eligible=False).
    Defaults to False (strict A/B only, matching P4-1 default gate).
  - `--database-url`: optional target SQLAlchemy DB URL; when omitted, defaults to
    `settings.database_url`. For isolated dry-runs or testing, pass an explicit temporary
    `--database-url sqlite+aiosqlite:///<tmp_path>`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services.evidence_calibration.release_bridge import (  # noqa: E402
    preview_calibrated_release,
    publish_calibrated_release,
)


def _normalize_database_url(raw_url: str | None) -> str:
    url = (raw_url or settings.database_url).strip()
    if url.startswith("sqlite:///") and not url.startswith("sqlite+aiosqlite:///"):
        return "sqlite+aiosqlite:///" + url[len("sqlite:///") :]
    return url


async def run_cli(args: argparse.Namespace) -> dict:
    db_url = _normalize_database_url(args.database_url)
    engine = create_async_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with factory() as session:
            if args.dry_run:
                report = await preview_calibrated_release(
                    session,
                    region=args.region,
                    reference_year=args.reference_year,
                    admission_type=args.admission_type,
                    include_active_c_medium=args.include_active_c_medium,
                )
            else:
                report = await publish_calibrated_release(
                    session,
                    region=args.region,
                    reference_year=args.reference_year,
                    admission_type=args.admission_type,
                    include_active_c_medium=args.include_active_c_medium,
                    actor=args.actor,
                    release_note=args.note,
                    release_name=args.release_name,
                )
        return report.model_dump(mode="json")
    finally:
        await engine.dispose()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=None, help="Target SQLAlchemy database URL.")
    parser.add_argument("--region", default="西安", help="Target region (default: 西安).")
    parser.add_argument("--reference-year", type=int, default=2026, help="Reference year (default: 2026).")
    parser.add_argument("--admission-type", default="统招", help="Admission type (default: 统招).")
    parser.add_argument(
        "--include-active-c-medium",
        action="store_true",
        help="Include active non-bimodal C_medium calibrated facts alongside A_official/B_high.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Run strictly read-only preview without DB writes.")
    parser.add_argument("--actor", default="ops-cli", help="Actor identifier recorded on published facts/release.")
    parser.add_argument("--note", default="", help="Optional release note.")
    parser.add_argument("--release-name", default=None, help="Optional custom DataRelease name.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    payload = asyncio.run(run_cli(args))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
