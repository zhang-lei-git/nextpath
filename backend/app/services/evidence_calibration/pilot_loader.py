"""Pilot 27-school roster, read-only multi-source evidence loader, and external AI/social lead adapter.

Covers Xi'an Beilin District (15 public high schools) + Lianhu District (12 public high schools)
for P1-2 pilot ingestion and strict blind-test evaluation.

Read-only with respect to repository evidence files. Never writes to `backend/var`.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Literal, Sequence
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, Field

from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    EvidenceTier,
    MetricType,
    RawEvidenceCreate,
    ScoreBasis,
    ScoreRankPoint,
    ScoreRankTable,
)
from app.services.school_library_service import school_identity

ADMISSION_UNIT_XIAN_SIX = "西安城六区"
CITY_XIAN = "西安"


@dataclass(frozen=True)
class PilotSchoolSpec:
    """Canonical identity and metadata for a pilot public high school."""

    school_code: str
    school_name: str
    campus: str
    district: str
    plan_district: str
    batch: str
    tier: Literal["头部", "中坚", "保底"]
    aliases: tuple[str, ...]

    @property
    def school_id(self) -> str:
        return school_identity(CITY_XIAN, self.school_name, self.school_code, self.campus)


# 27 public high schools: Beilin (15) + Lianhu (12).
# Note: 010530 西安高级中学 preserves cross-district metadata: district=莲湖区, plan_district=未央区.
PILOT_27_SCHOOLS: tuple[PilotSchoolSpec, ...] = (
    # ---------------- 碑林区 (15) ----------------
    PilotSchoolSpec(
        school_code="010102",
        school_name="西北工业大学附属中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="头部",
        aliases=("西北工业大学附属中学", "西工大附中", "工大附中"),
    ),
    PilotSchoolSpec(
        school_code="010118",
        school_name="西安市铁一中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="头部",
        aliases=("西安市铁一中学", "西安铁一中学", "西安铁一中", "铁一中"),
    ),
    PilotSchoolSpec(
        school_code="010103",
        school_name="西安交通大学附属中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="头部",
        aliases=("西安交通大学附属中学", "交大附中"),
    ),
    PilotSchoolSpec(
        school_code="010104",
        school_name="西安市第三中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="头部",
        aliases=("西安市第三中学", "西安市三中", "西安三中", "三中"),
    ),
    PilotSchoolSpec(
        school_code="010112",
        school_name="西安市第二十六中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="中坚",
        aliases=("西安市第二十六中学", "西安市26中", "二十六中", "26中"),
    ),
    PilotSchoolSpec(
        school_code="010119",
        school_name="西北大学附属中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="中坚",
        aliases=("西北大学附属中学", "西北大学附中", "西大附中"),
    ),
    PilotSchoolSpec(
        school_code="010131",
        school_name="西安市第八中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第二批次",
        tier="中坚",
        aliases=("西安市第八中学", "西安市八中", "西安八中", "八中", "8中"),
    ),
    PilotSchoolSpec(
        school_code="010105",
        school_name="西安市第六中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="中坚",
        aliases=("西安市第六中学", "西安市六中", "西安六中", "六中", "6中"),
    ),
    PilotSchoolSpec(
        school_code="010145",
        school_name="西安市第六中学分校",
        campus="分校",
        district="碑林区",
        plan_district="碑林区",
        batch="第二批次",
        tier="中坚",
        aliases=("西安市第六中学分校", "六中分校", "6中分校"),
    ),
    PilotSchoolSpec(
        school_code="010122",
        school_name="西安建筑科技大学附属中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第一批次",
        tier="中坚",
        aliases=("西安建筑科技大学附属中学", "建筑科技大学附属中学", "西安建大附中", "建大附中"),
    ),
    PilotSchoolSpec(
        school_code="010106",
        school_name="西安市含光中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第二批次",
        tier="中坚",
        aliases=("西安市含光中学", "含光中学"),
    ),
    PilotSchoolSpec(
        school_code="010114",
        school_name="西安市第八十二中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第二批次",
        tier="中坚",
        aliases=("西安市第八十二中学", "西安市82中", "八十二中", "82中"),
    ),
    PilotSchoolSpec(
        school_code="010115",
        school_name="西安市第八十六中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市第八十六中学", "西安市86中", "八十六中", "86中"),
    ),
    PilotSchoolSpec(
        school_code="010113",
        school_name="西安市第七十一中学",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市第七十一中学", "西安市71中", "七十一中", "71中"),
    ),
    PilotSchoolSpec(
        school_code="010120",
        school_name="西安工业大学附中",
        campus="本部",
        district="碑林区",
        plan_district="碑林区",
        batch="第二批次",
        tier="保底",
        aliases=("西安工业大学附中", "西安工业大学附属中学", "西安工大附中"),
    ),
    # ---------------- 莲湖区 (12) ----------------
    PilotSchoolSpec(
        school_code="010301",
        school_name="西安市第一中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第一批次",
        tier="头部",
        aliases=("西安市第一中学", "西安市一中", "西安一中", "一中"),
    ),
    PilotSchoolSpec(
        school_code="010530",
        school_name="西安高级中学",
        campus="本部",
        district="莲湖区",
        plan_district="未央区",
        batch="第一批次",
        tier="中坚",
        aliases=("西安高级中学", "西高"),
    ),
    PilotSchoolSpec(
        school_code="010312",
        school_name="西安市远东第一中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第一批次",
        tier="中坚",
        aliases=("西安市远东第一中学", "远东第一中学", "远东一中"),
    ),
    PilotSchoolSpec(
        school_code="010313",
        school_name="西安市庆安高级中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第一批次",
        tier="中坚",
        aliases=("西安市庆安高级中学", "庆安高级中学", "庆安高中", "庆安中学"),
    ),
    PilotSchoolSpec(
        school_code="010316",
        school_name="西安市远东第二中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第一批次",
        tier="中坚",
        aliases=("西安市远东第二中学", "远东第二中学", "远东二中"),
    ),
    PilotSchoolSpec(
        school_code="010320",
        school_name="西安市第七十中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第一批次",
        tier="保底",
        aliases=("西安市第七十中学", "西安市70中学", "西安市70中", "七十中", "70中"),
    ),
    PilotSchoolSpec(
        school_code="010321",
        school_name="西安市莲湖第一中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市莲湖第一中学", "莲湖第一中学", "莲湖一中"),
    ),
    PilotSchoolSpec(
        school_code="010310",
        school_name="西安市西电中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市西电中学", "西电中学"),
    ),
    PilotSchoolSpec(
        school_code="010302",
        school_name="西安市第十中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市第十中学", "西安市10中", "西安十中", "十中", "10中"),
    ),
    PilotSchoolSpec(
        school_code="010306",
        school_name="西安市第四十四中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市第四十四中学", "西安市44中", "四十四中", "44中"),
    ),
    PilotSchoolSpec(
        school_code="010305",
        school_name="西安市第四十二中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市第四十二中学", "西安市42中", "四十二中", "42中"),
    ),
    PilotSchoolSpec(
        school_code="010304",
        school_name="西安市第二十五中学",
        campus="本部",
        district="莲湖区",
        plan_district="莲湖区",
        batch="第二批次",
        tier="保底",
        aliases=("西安市第二十五中学", "西安市25中", "二十五中", "25中"),
    ),
)

PILOT_BY_CODE: dict[str, PilotSchoolSpec] = {s.school_code: s for s in PILOT_27_SCHOOLS}
_ALIAS_INDEX: dict[str, PilotSchoolSpec] = {}
for _spec in PILOT_27_SCHOOLS:
    for _alias in _spec.aliases:
        _ALIAS_INDEX[_alias] = _spec


REQUIRED_PILOT_EVIDENCE_FILES: tuple[str, ...] = (
    "docs/business/evidence/admission-ranks-2025-2026/2025-curve-rows.json",
    "docs/testing/phase-two-low-score-20261126/public-reference-v2.json",
    "docs/business/evidence/phase2-20261125/2025-school-plan-extracted.json",
    "docs/business/evidence/phase2-20261125/2026-school-plan-extracted-candidates.json",
    "docs/business/evidence/admission-ranks-2025-2026/2025-school-rows.json",
    "docs/business/evidence/phase2-20261125/xhs-2026-admission-candidates.json",
    "docs/business/evidence/phase2-20261125/2026-wechat-school-table.json",
    "docs/business/evidence/admission-ranks-2025-2026/2026-school-rows.tsv",
    "docs/testing/phase-two-2026-evidence-review-20261127/evidence-review.json",
    "docs/business/evidence/phase2-20261125/social-public-source-pilot.json",
)

OPTIONAL_PILOT_EVIDENCE_FILES: tuple[str, ...] = (
    "docs/internal/2026-school-search-evidence-20261108.json",
)


def default_repo_root() -> Path:
    """Resolve evidence/repository root for both repo checkout and backend-only cloud deployments."""
    env_root = os.getenv("NEXT_PATH_EVIDENCE_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()

    module_path = Path(__file__).resolve()
    # parents[3] is backend/ (repo) or /opt/nextpath-api (cloud); parents[4] is repo root (if exists).
    deploy_root = module_path.parents[3]
    if len(module_path.parents) > 4:
        repo_root = module_path.parents[4]
        if (repo_root / "docs").is_dir():
            return repo_root
    if (deploy_root / "docs").is_dir():
        return deploy_root
    return module_path.parents[4] if len(module_path.parents) > 4 else deploy_root


def resolve_legacy_school_details_path(repo_root: Path | None = None) -> Path:
    """Resolve legacy-school-details.json across repo checkout and backend-only layouts."""
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    candidates = (
        root / "backend/app/services/reference/legacy-school-details.json",
        root / "app/services/reference/legacy-school-details.json",
        Path(__file__).resolve().parents[1] / "reference/legacy-school-details.json",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def find_missing_pilot_evidence_files(repo_root: Path | None = None) -> list[str]:
    """Return missing required pilot evidence file paths relative to `repo_root`."""
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    missing = [rel for rel in REQUIRED_PILOT_EVIDENCE_FILES if not (root / rel).is_file()]
    legacy_path = resolve_legacy_school_details_path(root)
    if not legacy_path.is_file():
        missing.append("app/services/reference/legacy-school-details.json")
    return missing


def _clean_school_label(raw_name: str | None) -> str:
    if not raw_name:
        return ""
    text = re.sub(r"\s+", "", raw_name.strip())
    # Strip trailing qualifiers like (省示范), (省标), (普高), 【1.1w】
    text = re.sub(r"[（(][^）)]*[）)]$", "", text)
    text = re.sub(r"【[^】]*】$", "", text)
    return text.strip()


def resolve_pilot_school(
    raw_name: str | None,
    *,
    school_code: str | None = None,
) -> PilotSchoolSpec | None:
    """Resolve a raw school name or school code to one of the 27 pilot schools."""
    if school_code:
        cleaned_code = school_code.strip()
        if cleaned_code in PILOT_BY_CODE:
            return PILOT_BY_CODE[cleaned_code]
    cleaned = _clean_school_label(raw_name)
    if not cleaned:
        return None
    if cleaned in _ALIAS_INDEX:
        return _ALIAS_INDEX[cleaned]
    return None


def _stable_evidence_id(namespace_key: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"nextpath-p1-2-evidence:{namespace_key}"))


def _hash_author(raw_author: str) -> str:
    return hashlib.sha256(raw_author.strip().encode("utf-8")).hexdigest()[:24]


def _parse_first_float(raw_value: str | int | float | None) -> float | None:
    if raw_value is None:
        return None
    if isinstance(raw_value, (int, float)):
        return float(raw_value)
    text = str(raw_value).strip()
    if not text:
        return None
    match = re.search(r"(\d{3}(?:\.\d+)?)", text)
    if not match:
        return None
    return float(match.group(1))


def _parse_iso_date(date_str: str | None) -> datetime | None:
    if not date_str:
        return None
    try:
        dt = datetime.fromisoformat(date_str.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Score-Rank Curve Loaders (2025 820-scale & 2026 640-scale)
# ---------------------------------------------------------------------------


def load_2025_score_rank_table(repo_root: Path | None = None) -> ScoreRankTable:
    """Load 2025 Xi'an Six-District 820-scale modeled curve (candidate_count kept None)."""
    root = repo_root or default_repo_root()
    path = root / "docs/business/evidence/admission-ranks-2025-2026/2025-curve-rows.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    points: list[ScoreRankPoint] = []
    for block in data["blocks"]:
        first_score = int(block["first_score"])
        for offset, rank_val in enumerate(block["ranks"]):
            points.append(
                ScoreRankPoint(
                    score=float(first_score - offset),
                    cumulative_rank=int(rank_val),
                )
            )
    points.sort(key=lambda p: (-p.score, p.cumulative_rank))
    return ScoreRankTable(
        year=2025,
        score_full_mark=float(data.get("full_mark", 820)),
        total_candidates=data.get("candidate_count"),  # Intentionally None: 49900 vs 52000 conflict
        points=points,
    )


def load_2026_score_rank_table(repo_root: Path | None = None) -> ScoreRankTable:
    """Load 2026 Xi'an Six-District 640-scale score-rank reference curve."""
    root = repo_root or default_repo_root()
    path = root / "docs/testing/phase-two-low-score-20261126/public-reference-v2.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    curve = data["curve"]
    total = int(curve.get("candidate_count") or 80547)
    points = [
        ScoreRankPoint(
            score=float(score),
            cumulative_rank=int(rank),
            percentile=round(int(rank) / total, 6),
        )
        for score, rank in curve["points"]
    ]
    points.sort(key=lambda p: (-p.score, p.cumulative_rank))
    return ScoreRankTable(
        year=2026,
        score_full_mark=float(curve.get("max_score", 640)),
        total_candidates=total,
        points=points,
    )


def load_pilot_score_rank_tables(repo_root: Path | None = None) -> list[ScoreRankTable]:
    return [
        load_2025_score_rank_table(repo_root),
        load_2026_score_rank_table(repo_root),
    ]


# ---------------------------------------------------------------------------
# Repository Multi-Source Read-Only Evidence Loaders
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OfficialPlanSummary:
    """Citywide and per-pilot-school L1 official plan metrics for 2025 & 2026."""

    citywide_total_2025: int
    citywide_total_2026: int
    citywide_unified_2025: int
    citywide_unified_2026: int
    school_plans_2025: dict[str, dict[str, Any]]
    school_plans_2026: dict[str, dict[str, Any]]
    evidence_items: list[RawEvidenceCreate]

    @property
    def citywide_total_expansion_ratio(self) -> float:
        return self.citywide_total_2026 / max(1, self.citywide_total_2025)

    @property
    def citywide_unified_expansion_ratio(self) -> float:
        return self.citywide_unified_2026 / max(1, self.citywide_unified_2025)


def load_official_plan_evidence(repo_root: Path | None = None) -> OfficialPlanSummary:
    """Load L1 official 2025 & 2026 PDF-extracted admission plans for the 27 pilot schools."""
    root = repo_root or default_repo_root()
    p25_path = root / "docs/business/evidence/phase2-20261125/2025-school-plan-extracted.json"
    p26_path = root / "docs/business/evidence/phase2-20261125/2026-school-plan-extracted-candidates.json"

    data_25 = json.loads(p25_path.read_text(encoding="utf-8"))
    data_26 = json.loads(p26_path.read_text(encoding="utf-8"))

    def _extract_year(
        data: dict[str, Any], year: int, default_pub_date: str
    ) -> tuple[int, int, dict[str, dict[str, Any]], list[RawEvidenceCreate]]:
        city_total = 0
        city_unified = 0
        school_map: dict[str, dict[str, Any]] = {}
        items: list[RawEvidenceCreate] = []
        pub_dt = _parse_iso_date(data.get("published_on") or default_pub_date)

        for src in data["sources"]:
            src_url = src.get("url")
            src_file = src.get("source_file", f"{year}-plans.pdf")
            src_sha = src.get("sha256", "")
            for row in src["rows"]:
                total = int(row["total"])
                unified = int(row["unified_category"] or 0)
                city_total += total
                city_unified += unified

                spec = resolve_pilot_school(row.get("school_name_raw"))
                if spec is None:
                    continue

                plan_dist = row.get("plan_district") or spec.plan_district
                school_map[spec.school_code] = {
                    "total": total,
                    "unified_category": row.get("unified_category"),
                    "special_curriculum_within_unified": row.get("special_curriculum_within_unified"),
                    "directional_category": row.get("directional_category"),
                    "plan_district": plan_dist,
                    "source_file": src_file,
                }
                items.append(
                    RawEvidenceCreate(
                        id=_stable_evidence_id(f"official-plan-{year}-{spec.school_code}"),
                        publish_time=pub_dt,
                        source_platform="xian_edu_official",
                        source_url=src_url,
                        source_post_id=f"official-plan-{year}-{src_file}-ord{row.get('ordinal')}",
                        author_id_hash=_hash_author("xian_education_bureau_official"),
                        author_type=AuthorType.OFFICIAL,
                        source_tier=EvidenceTier.L1,
                        has_primary_artifact=True,
                        is_ai_summary_without_source=False,
                        city=CITY_XIAN,
                        admission_unit=ADMISSION_UNIT_XIAN_SIX,
                        district=spec.district,
                        plan_district=plan_dist,
                        school_id=spec.school_id,
                        school_name=spec.school_name,
                        school_code=spec.school_code,
                        campus=spec.campus,
                        reference_year=year,
                        batch=spec.batch,
                        admission_type=AdmissionType.GENERAL,
                        metric_type=MetricType.QUOTA,
                        raw_value=f"total={total},unified={unified}",
                        numeric_min=float(total),
                        numeric_max=float(total),
                        score_full_mark=None,
                        score_basis=ScoreBasis.UNKNOWN,
                        conditions_json={
                            "total_quota": total,
                            "unified_category": row.get("unified_category"),
                            "special_curriculum_within_unified": row.get("special_curriculum_within_unified"),
                            "directional_category": row.get("directional_category"),
                            "plan_district": plan_dist,
                            "ownership": src.get("ownership", "公办"),
                        },
                        origin_cluster_key=f"official-plan-{year}-{src_sha[:12]}",
                        marketing_risk_score=0.0,
                        raw_payload_json={
                            "source_file": src_file,
                            "sha256": src_sha,
                            "page": row.get("page"),
                            "ordinal": row.get("ordinal"),
                            "school_name_raw": row.get("school_name_raw"),
                        },
                    )
                )
        return city_total, city_unified, school_map, items

    t25, u25, map25, items25 = _extract_year(data_25, 2025, "2025-07-18")
    t26, u26, map26, items26 = _extract_year(data_26, 2026, "2026-07-16")
    return OfficialPlanSummary(
        citywide_total_2025=t25,
        citywide_total_2026=t26,
        citywide_unified_2025=u25,
        citywide_unified_2026=u26,
        school_plans_2025=map25,
        school_plans_2026=map26,
        evidence_items=[*items25, *items26],
    )


def load_historical_cutoff_evidence(repo_root: Path | None = None) -> list[RawEvidenceCreate]:
    """Load 2023-2025 historical cutoff lines from legacy-school-details.json & 2025-school-rows.json."""
    root = repo_root or default_repo_root()
    items: list[RawEvidenceCreate] = []

    # 1. legacy-school-details.json (2023: 700, 2024: 700, 2025: 820)
    legacy_path = resolve_legacy_school_details_path(root)
    legacy_rows = json.loads(legacy_path.read_text(encoding="utf-8"))
    full_marks_by_year = {2023: 700.0, 2024: 700.0, 2025: 820.0}

    for row in legacy_rows:
        spec = resolve_pilot_school(row.get("name"), school_code=row.get("code"))
        if spec is None:
            continue
        lines = row.get("lines") or {}
        for year_str, score_val in sorted(lines.items()):
            year = int(year_str)
            if year not in full_marks_by_year or score_val is None:
                continue
            score = float(score_val)
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"legacy-details-{year}-{spec.school_code}"),
                    publish_time=datetime(year, 8, 15, tzinfo=timezone.utc),
                    source_platform="legacy_volunteer_directory",
                    source_url=None,
                    source_post_id=f"legacy-details-{year}-{spec.school_code}",
                    author_id_hash=_hash_author("legacy_volunteer_directory"),
                    author_type=AuthorType.MEDIA_VERTICAL,
                    source_tier=EvidenceTier.L3,
                    has_primary_artifact=False,
                    city=CITY_XIAN,
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    district=spec.district,
                    plan_district=spec.plan_district,
                    school_id=spec.school_id,
                    school_name=spec.school_name,
                    school_code=spec.school_code,
                    campus=spec.campus,
                    reference_year=year,
                    batch=spec.batch,
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value=str(score),
                    numeric_min=score,
                    numeric_max=score,
                    score_full_mark=full_marks_by_year[year],
                    score_basis=ScoreBasis.WITH_PE,
                    origin_cluster_key=f"legacy-details-{year}-{spec.school_code}",
                    marketing_risk_score=0.0,
                    raw_payload_json={"source": "legacy-school-details.json", "year": year, "raw_score": score_val},
                )
            )

    # 2. 2025-school-rows.json (《高中梯队》 2025 820-scale)
    s25_path = root / "docs/business/evidence/admission-ranks-2025-2026/2025-school-rows.json"
    s25_data = json.loads(s25_path.read_text(encoding="utf-8"))
    for row in s25_data["rows"]:
        spec = resolve_pilot_school(row.get("school"))
        if spec is None:
            continue
        score = _parse_first_float(row.get("score_raw"))
        if score is None:
            continue
        items.append(
            RawEvidenceCreate(
                id=_stable_evidence_id(f"2025-school-rows-{spec.school_code}"),
                publish_time=datetime(2025, 8, 20, tzinfo=timezone.utc),
                source_platform="handbook_2025_tier_table",
                source_url=None,
                source_post_id=f"2025-school-rows-t{row['table']}-r{row['row']}",
                author_id_hash=_hash_author("handbook_2025_tier_table"),
                author_type=AuthorType.MEDIA_VERTICAL,
                source_tier=EvidenceTier.L3,
                has_primary_artifact=False,
                city=CITY_XIAN,
                admission_unit=ADMISSION_UNIT_XIAN_SIX,
                district=spec.district,
                plan_district=spec.plan_district,
                school_id=spec.school_id,
                school_name=spec.school_name,
                school_code=spec.school_code,
                campus=spec.campus,
                reference_year=2025,
                batch=spec.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value=str(row.get("score_raw")),
                numeric_min=score,
                numeric_max=score,
                score_full_mark=820.0,
                score_basis=ScoreBasis.WITH_PE,
                origin_cluster_key=f"handbook-2025-{spec.school_code}",
                marketing_risk_score=0.0,
                raw_payload_json={
                    "source": s25_data.get("source"),
                    "sha256": s25_data.get("sha256"),
                    "table": row.get("table"),
                    "row": row.get("row"),
                    "school_raw": row.get("school"),
                    "score_raw": row.get("score_raw"),
                },
            )
        )

    return items


def load_2026_social_evidence(repo_root: Path | None = None) -> list[RawEvidenceCreate]:
    """Load all real 2026 multi-channel social media observations for the 27 pilot schools.

    Preserves all real dirty / outlier / conflicting records untouched so the P1-1
    cross-validation engine processes them authentically:
      - 西工大附中 604.0 (创艺公众号)
      - 庆安高级中学 592.0 (创艺公众号)
      - 八中 578.0 (创艺公众号)
      - 含光中学 / 六中分校 双列统招与顺延(定转统)严格分口径入库
      - 四十四中 538.0 / 536.8 / 530.0 与 四十二中 531.1 / 536.6 冲突
    """
    root = repo_root or default_repo_root()
    items: list[RawEvidenceCreate] = []

    # Channel 1: 小红书 (xhs-2026-admission-candidates.json)
    xhs_path = root / "docs/business/evidence/phase2-20261125/xhs-2026-admission-candidates.json"
    xhs_data = json.loads(xhs_path.read_text(encoding="utf-8"))
    xhs_src = xhs_data["source"]
    for row in xhs_data["rows"]:
        spec = resolve_pilot_school(row.get("school_name_raw"), school_code=row.get("school_code"))
        if spec is None:
            continue
        score = row.get("reported_score")
        if score is None:
            continue
        items.append(
            RawEvidenceCreate(
                id=_stable_evidence_id(f"xhs-2026-{spec.school_code}"),
                publish_time=datetime(2026, 10, 11, tzinfo=timezone.utc),
                source_platform="xiaohongshu",
                source_url=xhs_src.get("canonical_url"),
                source_post_id=f"xhs-{xhs_src.get('note_id')}",
                author_id_hash=_hash_author(f"xhs:{xhs_src.get('note_id')}"),
                author_type=AuthorType.MEDIA_VERTICAL,
                source_tier=EvidenceTier.L3,
                has_primary_artifact=False,
                city=CITY_XIAN,
                admission_unit=ADMISSION_UNIT_XIAN_SIX,
                district=spec.district,
                plan_district=spec.plan_district,
                school_id=spec.school_id,
                school_name=spec.school_name,
                school_code=spec.school_code,
                campus=spec.campus,
                reference_year=2026,
                batch=spec.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value=str(score),
                numeric_min=float(score),
                numeric_max=float(score),
                score_full_mark=640.0,
                score_basis=ScoreBasis.WITH_PE,
                origin_cluster_key=f"xhs-6acb48ed-{spec.school_code}",
                marketing_risk_score=0.0,
                raw_payload_json={
                    "channel": "xhs-2026-admission-candidates.json",
                    "image_number": row.get("image_number"),
                    "row_number": row.get("row_number"),
                    "school_name_raw": row.get("school_name_raw"),
                },
            )
        )

    # Channel 2: 创艺公众号 (2026-wechat-school-table.json)
    wc_path = root / "docs/business/evidence/phase2-20261125/2026-wechat-school-table.json"
    wc_data = json.loads(wc_path.read_text(encoding="utf-8"))
    wc_pub_dt = _parse_iso_date(wc_data.get("published_on"))
    for row in wc_data["rows"]:
        spec = resolve_pilot_school(row.get("school"))
        if spec is None:
            continue
        score = row.get("score")
        if score is None:
            continue
        rep_rank = int(row["reported_rank"]) if row.get("reported_rank") else None
        items.append(
            RawEvidenceCreate(
                id=_stable_evidence_id(f"wechat-chuangyi-2026-{spec.school_code}"),
                publish_time=wc_pub_dt,
                source_platform="wechat_mp",
                source_url=wc_data.get("source_url"),
                source_post_id="wx-chuangyi-2247489898",
                author_id_hash=_hash_author("wechat_mp:创艺教育美术基础部"),
                author_type=AuthorType.MEDIA_VERTICAL,
                source_tier=EvidenceTier.L3,
                has_primary_artifact=False,
                city=CITY_XIAN,
                admission_unit=ADMISSION_UNIT_XIAN_SIX,
                district=spec.district,
                plan_district=spec.plan_district,
                school_id=spec.school_id,
                school_name=spec.school_name,
                school_code=spec.school_code,
                campus=spec.campus,
                reference_year=2026,
                batch=spec.batch,
                admission_type=AdmissionType.GENERAL,
                metric_type=MetricType.CUTOFF_SCORE,
                raw_value=str(score),
                numeric_min=float(score),
                numeric_max=float(score),
                score_full_mark=640.0,
                score_basis=ScoreBasis.WITH_PE,
                reported_rank=rep_rank,
                origin_cluster_key=f"wx-chuangyi-2247489898-{spec.school_code}",
                marketing_risk_score=0.25,
                raw_payload_json={
                    "channel": "2026-wechat-school-table.json",
                    "publisher": wc_data.get("publisher"),
                    "row": row.get("row"),
                    "school_raw": row.get("school"),
                },
            )
        )

    # Channel 3: 3 图 TSV (2026-school-rows.tsv) - primary archived admission images transcribed
    tsv_path = root / "docs/business/evidence/admission-ranks-2025-2026/2026-school-rows.tsv"
    with tsv_path.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            spec = resolve_pilot_school(row.get("school"))
            if spec is None:
                continue
            raw_score = (row.get("score") or "").strip()
            try:
                score_val = float(raw_score)
            except ValueError:
                continue
            raw_rank = (row.get("reported_rank") or "").strip()
            rep_rank = int(raw_rank) if raw_rank.isdigit() else None
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"tsv-3img-2026-{spec.school_code}"),
                    publish_time=datetime(2026, 8, 5, tzinfo=timezone.utc),
                    source_platform="admission_image_archive",
                    source_url=None,
                    source_post_id=f"tsv-3img-img{row['image']}-row{row['row']}",
                    author_id_hash=_hash_author("admission_image_archive:3img_2026"),
                    author_type=AuthorType.MEDIA_VERTICAL,
                    source_tier=EvidenceTier.L2,
                    has_primary_artifact=True,
                    city=CITY_XIAN,
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    district=spec.district,
                    plan_district=spec.plan_district,
                    school_id=spec.school_id,
                    school_name=spec.school_name,
                    school_code=spec.school_code,
                    campus=spec.campus,
                    reference_year=2026,
                    batch=spec.batch,
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value=raw_score,
                    numeric_min=score_val,
                    numeric_max=score_val,
                    score_full_mark=640.0,
                    score_basis=ScoreBasis.WITH_PE,
                    reported_rank=rep_rank,
                    origin_cluster_key=f"tsv-3img-2026-{spec.school_code}",
                    marketing_risk_score=0.0,
                    raw_payload_json={
                        "channel": "2026-school-rows.tsv",
                        "image": row.get("image"),
                        "row": row.get("row"),
                        "school_raw": row.get("school"),
                    },
                )
            )

    # Channel 4: 规划师双列长图 (evidence-review.json) - strictly separates 统招 vs 顺延/定转统
    er_path = root / "docs/testing/phase-two-2026-evidence-review-20261127/evidence-review.json"
    er_data = json.loads(er_path.read_text(encoding="utf-8"))
    er_primary = er_data.get("primary_image", {})
    er_article_url = er_primary.get("article_url")
    er_seen_general_codes: set[str] = set()

    for row in er_data.get("school_rows", []):
        spec = resolve_pilot_school(row.get("school"), school_code=row.get("school_code"))
        if spec is None:
            continue
        unified_score = row.get("unified")
        continuation_score = row.get("continuation")

        if unified_score is not None:
            er_seen_general_codes.add(spec.school_code)
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"planner-zhengyan-2026-general-{spec.school_code}"),
                    publish_time=datetime(2026, 11, 14, tzinfo=timezone.utc),
                    source_platform="baijiahao",
                    source_url=er_article_url,
                    source_post_id="bjh-zhengyan-1881794902075216560",
                    author_id_hash=_hash_author("baijiahao:西安学业规划郑燕"),
                    author_type=AuthorType.MEDIA_VERTICAL,
                    source_tier=EvidenceTier.L3,
                    has_primary_artifact=False,
                    city=CITY_XIAN,
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    district=spec.district,
                    plan_district=spec.plan_district,
                    school_id=spec.school_id,
                    school_name=spec.school_name,
                    school_code=spec.school_code,
                    campus=spec.campus,
                    reference_year=2026,
                    batch=spec.batch,
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value=str(unified_score),
                    numeric_min=float(unified_score),
                    numeric_max=float(unified_score),
                    score_full_mark=640.0,
                    score_basis=ScoreBasis.WITH_PE,
                    conditions_json={"column_as_printed": "统招线"},
                    origin_cluster_key=f"bjh-zhengyan-general-{spec.school_code}",
                    marketing_risk_score=0.20,
                    raw_payload_json={
                        "channel": "evidence-review.json",
                        "column": "unified",
                        "row": row.get("row"),
                        "image_sha256": er_primary.get("image_sha256"),
                    },
                )
            )

        if continuation_score is not None:
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"planner-zhengyan-2026-d2g-{spec.school_code}"),
                    publish_time=datetime(2026, 11, 14, tzinfo=timezone.utc),
                    source_platform="baijiahao",
                    source_url=er_article_url,
                    source_post_id="bjh-zhengyan-1881794902075216560",
                    author_id_hash=_hash_author("baijiahao:西安学业规划郑燕"),
                    author_type=AuthorType.MEDIA_VERTICAL,
                    source_tier=EvidenceTier.L3,
                    has_primary_artifact=False,
                    city=CITY_XIAN,
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    district=spec.district,
                    plan_district=spec.plan_district,
                    school_id=spec.school_id,
                    school_name=spec.school_name,
                    school_code=spec.school_code,
                    campus=spec.campus,
                    reference_year=2026,
                    batch=spec.batch,
                    admission_type=AdmissionType.DIRECTED_TO_GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value=str(continuation_score),
                    numeric_min=float(continuation_score),
                    numeric_max=float(continuation_score),
                    score_full_mark=640.0,
                    score_basis=ScoreBasis.WITH_PE,
                    conditions_json={
                        "column_as_printed": "顺延线",
                        "article_description": "定转统",
                    },
                    origin_cluster_key=f"bjh-zhengyan-d2g-{spec.school_code}",
                    marketing_risk_score=0.20,
                    raw_payload_json={
                        "channel": "evidence-review.json",
                        "column": "continuation",
                        "row": row.get("row"),
                        "image_sha256": er_primary.get("image_sha256"),
                    },
                )
            )

    # Channel 5: 自媒体试采 (social-public-source-pilot.json)
    # - 新西部教育网: independent wechat_mp publisher (unique)
    # - 西安学业规划郑燕: fills schools not present in evidence-review.json (西工大 623.7, 交大 620.3);
    #   overlapping rows share identical source_post_id & author_id_hash so they never double-count.
    # - 创艺教育美术基础部: already fully covered in 2026-wechat-school-table.json with same post ID.
    sp_path = root / "docs/business/evidence/phase2-20261125/social-public-source-pilot.json"
    sp_data = json.loads(sp_path.read_text(encoding="utf-8"))
    for src in sp_data.get("sources", []):
        publisher = src.get("publisher", "")
        rows = src.get("rows") or []
        if not rows:
            continue
        pub_dt = _parse_iso_date(src.get("published_on"))
        if publisher == "新西部教育网":
            for row in rows:
                spec = resolve_pilot_school(row[0])
                if spec is None:
                    continue
                score = float(row[1])
                items.append(
                    RawEvidenceCreate(
                        id=_stable_evidence_id(f"wechat-xinxi-2026-{spec.school_code}"),
                        publish_time=pub_dt,
                        source_platform="wechat_mp",
                        source_url=src.get("url"),
                        source_post_id="wx-xinxi-2650678229",
                        author_id_hash=_hash_author("wechat_mp:新西部教育网"),
                        author_type=AuthorType.MEDIA_VERTICAL,
                        source_tier=EvidenceTier.L3,
                        has_primary_artifact=False,
                        city=CITY_XIAN,
                        admission_unit=ADMISSION_UNIT_XIAN_SIX,
                        district=spec.district,
                        plan_district=spec.plan_district,
                        school_id=spec.school_id,
                        school_name=spec.school_name,
                        school_code=spec.school_code,
                        campus=spec.campus,
                        reference_year=2026,
                        batch=spec.batch,
                        admission_type=AdmissionType.GENERAL,
                        metric_type=MetricType.CUTOFF_SCORE,
                        raw_value=str(score),
                        numeric_min=score,
                        numeric_max=score,
                        score_full_mark=640.0,
                        score_basis=ScoreBasis.WITH_PE,
                        origin_cluster_key=f"wx-xinxi-2650678229-{spec.school_code}",
                        marketing_risk_score=0.10,
                        raw_payload_json={
                            "channel": "social-public-source-pilot.json",
                            "publisher": publisher,
                            "school_raw": row[0],
                        },
                    )
                )
        elif publisher == "西安学业规划郑燕":
            for row in rows:
                spec = resolve_pilot_school(row[0])
                if spec is None or spec.school_code in er_seen_general_codes:
                    continue
                score = float(row[1])
                items.append(
                    RawEvidenceCreate(
                        id=_stable_evidence_id(f"planner-zhengyan-2026-general-{spec.school_code}"),
                        publish_time=pub_dt,
                        source_platform="baijiahao",
                        source_url=src.get("url"),
                        source_post_id="bjh-zhengyan-1881794902075216560",
                        author_id_hash=_hash_author("baijiahao:西安学业规划郑燕"),
                        author_type=AuthorType.MEDIA_VERTICAL,
                        source_tier=EvidenceTier.L3,
                        has_primary_artifact=False,
                        city=CITY_XIAN,
                        admission_unit=ADMISSION_UNIT_XIAN_SIX,
                        district=spec.district,
                        plan_district=spec.plan_district,
                        school_id=spec.school_id,
                        school_name=spec.school_name,
                        school_code=spec.school_code,
                        campus=spec.campus,
                        reference_year=2026,
                        batch=spec.batch,
                        admission_type=AdmissionType.GENERAL,
                        metric_type=MetricType.CUTOFF_SCORE,
                        raw_value=str(score),
                        numeric_min=score,
                        numeric_max=score,
                        score_full_mark=640.0,
                        score_basis=ScoreBasis.WITH_PE,
                        conditions_json={"column_as_printed": "统招线"},
                        origin_cluster_key=f"bjh-zhengyan-general-{spec.school_code}",
                        marketing_risk_score=0.20,
                        raw_payload_json={
                            "channel": "social-public-source-pilot.json",
                            "publisher": publisher,
                            "school_raw": row[0],
                        },
                    )
                )

    # Channel 6: 公开自然检索摘录 (2026-school-search-evidence-20261108.json)
    # Original article body was blocked by anti-bot verification -> stored in Layer 1 as L4 clue (weight 0).
    se_path = root / "docs/internal/2026-school-search-evidence-20261108.json"
    if se_path.exists():
        se_data = json.loads(se_path.read_text(encoding="utf-8"))
        src_meta = se_data.get("sources", {}).get("school_summary_1108", {})
        for row in se_data.get("candidates", []):
            spec = resolve_pilot_school(row.get("school"))
            if spec is None:
                continue
            score = row.get("score")
            if score is None:
                continue
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"search-snippet-1108-2026-{spec.school_code}"),
                    publish_time=datetime(2026, 11, 7, tzinfo=timezone.utc),
                    source_platform="organic_search_snippet",
                    source_url=src_meta.get("source_url"),
                    source_post_id="sogou-snippet-1108",
                    author_id_hash=_hash_author("sogou-snippet-1108"),
                    author_type=AuthorType.UNKNOWN,
                    source_tier=EvidenceTier.L4,
                    has_primary_artifact=False,
                    city=CITY_XIAN,
                    admission_unit=ADMISSION_UNIT_XIAN_SIX,
                    district=spec.district,
                    plan_district=spec.plan_district,
                    school_id=spec.school_id,
                    school_name=spec.school_name,
                    school_code=spec.school_code,
                    campus=spec.campus,
                    reference_year=2026,
                    batch=spec.batch,
                    admission_type=AdmissionType.GENERAL,
                    metric_type=MetricType.CUTOFF_SCORE,
                    raw_value=str(score),
                    numeric_min=float(score),
                    numeric_max=float(score),
                    score_full_mark=640.0,
                    score_basis=ScoreBasis.WITH_PE,
                    reported_rank=row.get("article_approximate_rank"),
                    validation_flags_json=["unverified_search_snippet_body_unreadable"],
                    origin_cluster_key=f"sogou-snippet-1108-{spec.school_code}",
                    marketing_risk_score=0.0,
                    raw_payload_json={
                        "channel": "2026-school-search-evidence-20261108.json",
                        "original_access": src_meta.get("original_access"),
                    },
                )
            )

    return items


@dataclass(frozen=True)
class PilotDatasetBundle:
    """Complete read-only bundle loaded from repository evidence files for the 27 pilot schools."""

    schools: tuple[PilotSchoolSpec, ...]
    score_rank_tables: list[ScoreRankTable]
    plan_summary: OfficialPlanSummary
    historical_cutoff_evidence: list[RawEvidenceCreate]
    social_2026_evidence: list[RawEvidenceCreate]

    @property
    def all_raw_evidence(self) -> list[RawEvidenceCreate]:
        return [
            *self.plan_summary.evidence_items,
            *self.historical_cutoff_evidence,
            *self.social_2026_evidence,
        ]

    @property
    def blind_safe_evidence(self) -> list[RawEvidenceCreate]:
        """Strictly leak-free subset: <=2025 cutoffs + 2025/2026 official L1 quota plans only."""
        return [
            *self.plan_summary.evidence_items,
            *[
                ev
                for ev in self.historical_cutoff_evidence
                if ev.reference_year is not None and ev.reference_year <= 2025
            ],
        ]


def load_pilot_dataset_bundle(repo_root: Path | None = None) -> PilotDatasetBundle:
    """Load the full pilot 27-school dataset bundle from repository files (strictly read-only)."""
    root = repo_root or default_repo_root()
    return PilotDatasetBundle(
        schools=PILOT_27_SCHOOLS,
        score_rank_tables=load_pilot_score_rank_tables(root),
        plan_summary=load_official_plan_evidence(root),
        historical_cutoff_evidence=load_historical_cutoff_evidence(root),
        social_2026_evidence=load_2026_social_evidence(root),
    )


# ---------------------------------------------------------------------------
# External Social Media & Platform AI Retrieval Lead Standard Adapter
# ---------------------------------------------------------------------------


class ExternalSocialLeadRecord(BaseModel):
    """Standard ingestion schema for external social media posts or platform AI retrieval leads.

    Hard anti-hallucination rule:
      Platform AI retrieval (e.g. Yuanbao, Doubao, Xiaohongshu AI, Zhihu AI) may ONLY act
      as an original-post URL / school-alias recaller. Any AI summary without a verified
      original post URL is forcibly flagged `is_ai_summary_without_source=True` -> `L4` (weight 0).
    """

    lead_id: str
    source_platform: str
    retrieval_channel: Literal[
        "direct_post",
        "platform_ai_search",
        "search_engine_snippet",
        "parent_submission",
    ] = "direct_post"
    ai_assistant_name: str | None = None
    ai_summary_only: bool = False
    original_post_url: str | None = None
    original_post_id: str | None = None
    original_post_verified: bool = False

    author_handle: str | None = None
    author_type: AuthorType = AuthorType.UNKNOWN
    claimed_tier: EvidenceTier = EvidenceTier.L3
    has_primary_artifact: bool = False
    marketing_risk_score: float = Field(default=0.0, ge=0.0, le=1.0)

    school_name_raw: str
    school_code: str | None = None
    campus: str | None = None
    reference_year: int
    batch: str | None = None
    admission_type: AdmissionType = AdmissionType.GENERAL
    metric_type: MetricType = MetricType.CUTOFF_SCORE

    reported_score: float | None = None
    reported_score_min: float | None = None
    reported_score_max: float | None = None
    reported_rank: int | None = None
    score_full_mark: float | None = 640.0
    score_basis: ScoreBasis = ScoreBasis.WITH_PE
    publish_time: datetime | None = None

    content_text: str | None = None
    content_fingerprint: str | None = None
    origin_cluster_key: str | None = None
    extra_conditions: dict[str, Any] = Field(default_factory=dict)


def adapt_external_social_leads(
    leads: Sequence[ExternalSocialLeadRecord],
    *,
    strict_pilot_only: bool = True,
) -> list[RawEvidenceCreate]:
    """Adapt standardized external social / platform-AI retrieval leads into RawEvidenceCreate.

    Enforces:
      1. Alias & code resolution against the canonical 27-school pilot roster.
      2. Platform AI retrieval without a verified original post URL is ALWAYS forced to
         `is_ai_summary_without_source=True` and `source_tier=EvidenceTier.L4` (weight 0).
      3. Platform AI retrieval WITH a verified original post URL records recall provenance
         but caps source_tier strictly by the underlying original post's primary artifact status.
    """
    adapted: list[RawEvidenceCreate] = []
    for lead in leads:
        spec = resolve_pilot_school(lead.school_name_raw, school_code=lead.school_code)
        if spec is None and strict_pilot_only:
            continue

        school_code = spec.school_code if spec else (lead.school_code or "")
        school_name = spec.school_name if spec else lead.school_name_raw.strip()
        campus = spec.campus if spec else (lead.campus or "本部")
        district = spec.district if spec else None
        plan_district = spec.plan_district if spec else None
        school_id = spec.school_id if spec else school_identity(CITY_XIAN, school_name, school_code, campus)
        batch = lead.batch or (spec.batch if spec else "第二批次")

        flags: list[str] = []
        conditions = dict(lead.extra_conditions)
        conditions["retrieval_channel"] = lead.retrieval_channel

        # Hard rule: platform AI search is strictly a recaller; unsourced AI summaries -> L4.
        has_verified_url = bool(lead.original_post_url and lead.original_post_url.strip() and lead.original_post_verified)
        is_unsourced_ai = False
        effective_source_tier = lead.claimed_tier

        if lead.retrieval_channel == "platform_ai_search":
            if lead.ai_assistant_name:
                conditions["recalled_by_ai_assistant"] = lead.ai_assistant_name
            if lead.ai_summary_only or not has_verified_url:
                is_unsourced_ai = True
                effective_source_tier = EvidenceTier.L4
                flags.append("ai_retrieval_without_verified_original_post")
            else:
                flags.append("recalled_via_platform_ai_verified_original_post")
                # Never trust AI-recalled social posts as L1; cap at L2 with primary artifact else L3.
                if effective_source_tier == EvidenceTier.L1 and lead.author_type != AuthorType.OFFICIAL:
                    effective_source_tier = EvidenceTier.L2 if lead.has_primary_artifact else EvidenceTier.L3
        elif lead.ai_summary_only:
            is_unsourced_ai = True
            effective_source_tier = EvidenceTier.L4
            flags.append("ai_summary_without_source_flagged")
        elif lead.retrieval_channel == "search_engine_snippet" and not has_verified_url:
            effective_source_tier = EvidenceTier.L4
            flags.append("unverified_search_snippet")

        num_min = lead.reported_score_min if lead.reported_score_min is not None else lead.reported_score
        num_max = lead.reported_score_max if lead.reported_score_max is not None else lead.reported_score
        if num_min is not None and num_max is None:
            num_max = num_min
        if num_max is not None and num_min is None:
            num_min = num_max

        raw_val: str | None = None
        if num_min is not None and num_max is not None:
            raw_val = f"{num_min}" if num_min == num_max else f"{num_min}-{num_max}"
        elif lead.reported_rank is not None:
            raw_val = f"rank:{lead.reported_rank}"

        fingerprint = lead.content_fingerprint
        if not fingerprint and lead.content_text and lead.content_text.strip():
            fingerprint = lead.content_text.strip()

        author_hash = (
            _hash_author(f"{lead.source_platform}:{lead.author_handle}")
            if lead.author_handle and lead.author_handle.strip()
            else None
        )

        adapted.append(
            RawEvidenceCreate(
                id=_stable_evidence_id(f"external-lead:{lead.lead_id}"),
                publish_time=lead.publish_time,
                source_platform=lead.source_platform,
                source_url=lead.original_post_url,
                source_post_id=lead.original_post_id or f"lead-{lead.lead_id}",
                author_id_hash=author_hash,
                author_type=lead.author_type,
                source_tier=effective_source_tier,
                has_primary_artifact=lead.has_primary_artifact and not is_unsourced_ai,
                is_ai_summary_without_source=is_unsourced_ai,
                city=CITY_XIAN,
                admission_unit=ADMISSION_UNIT_XIAN_SIX,
                district=district,
                plan_district=plan_district,
                school_id=school_id,
                school_name=school_name,
                school_code=school_code,
                campus=campus,
                reference_year=lead.reference_year,
                batch=batch,
                admission_type=lead.admission_type,
                metric_type=lead.metric_type,
                raw_value=raw_val,
                numeric_min=num_min,
                numeric_max=num_max,
                score_full_mark=lead.score_full_mark,
                score_basis=lead.score_basis,
                reported_rank=lead.reported_rank,
                conditions_json=conditions,
                content_fingerprint=fingerprint,
                origin_cluster_key=lead.origin_cluster_key,
                marketing_risk_score=lead.marketing_risk_score,
                validation_flags_json=flags,
                raw_payload_json={
                    "lead_id": lead.lead_id,
                    "retrieval_channel": lead.retrieval_channel,
                    "ai_assistant_name": lead.ai_assistant_name,
                    "school_name_raw": lead.school_name_raw,
                    "content_text": lead.content_text,
                },
            )
        )
    return adapted
