"""Citywide Xi'an Six-District 116-school roster and read-only multi-source evidence loader (P2-2).

Smoothly scales the P1-2 27-school pilot ingestion pipeline to all 116 Xi'an schools
registered in `legacy-school-details.json` while preserving 100% backward compatibility
with `pilot_loader.py` (identical deterministic evidence IDs and cluster keys for the
27 pilot schools, and collision-free `school_id` keying for shared school codes such as
`010617` 陆港 vs 金湾).

Read-only with respect to repository evidence files. Never writes to `backend/var`.
"""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from statistics import median
from typing import Any, Sequence

from app.services.evidence_calibration.cross_validation_engine import (
    _score_to_rank_and_percentile,
)
from app.services.evidence_calibration.pilot_loader import (
    ADMISSION_UNIT_XIAN_SIX,
    CITY_XIAN,
    PILOT_BY_CODE,
    _hash_author,
    _parse_iso_date,
    _stable_evidence_id,
    default_repo_root,
    load_pilot_score_rank_tables,
    resolve_legacy_school_details_path,
)
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    CalibrationScope,
    CrossValidationContext,
    EvidenceTier,
    HistoricalBaseline,
    MetricType,
    QuotaCapacityContext,
    RawEvidenceCreate,
    ScoreBasis,
    ScoreRankTable,
)
from app.services.school_library_service import school_identity


# Verified aliases for the 89 non-pilot schools in legacy-school-details.json,
# keyed by `(school_code, campus)` so shared code `010617` never collides.
# Pilot 27 aliases are automatically inherited from `PILOT_BY_CODE`.
_EXTRA_SCHOOL_ALIASES: dict[tuple[str, str], tuple[str, ...]] = {
    ("010430", "本部"): ("西安高新第一中学", "高新一中", "西安高新一中"),
    ("010407", "本部"): ("陕西师范大学附属中学", "师大附中", "陕师大附中"),
    ("010418", "长安校区"): ("陕西师范大学附属中学长安校区", "师大附中长安校区", "陕师大附中长安校区"),
    ("010618", "滨河"): ("西安铁一中滨河高级中学", "铁一中滨河高级中学", "铁一中滨河", "铁一滨河", "滨河中学"),
    ("010527", "本部"): ("陕西省西安中学", "西安中学"),
    ("010901", "本部"): ("西安市长安区第一中学", "长安区第一中学", "长安一中"),
    ("010202", "本部"): ("西安市第八十三中学", "西安市83中", "八十三中", "83中"),
    ("010406", "本部"): ("西安市第八十五中学", "西安市85中", "八十五中", "85中"),
    ("010533", "沣东"): ("西安高新一中沣东中学", "高新一中沣东中学", "高新沣东"),
    ("010441", "本部"): ("西安市曲江第一中学", "曲江第一中学", "曲江一中"),
    ("010205", "本部"): ("西安市第八十九中学", "西安市89中", "八十九中", "89中"),
    ("010531", "本部"): ("西安市经开第一中学", "经开第一中学", "经开一中"),
    ("010548", "秦汉"): ("西咸新区秦汉中学", "陕西省西咸新区秦汉中学", "秦汉中学"),
    ("010215", "本部"): ("西安市西光中学", "西光中学"),
    ("010440", "本部"): ("西安高新第三中学", "高新第三中学", "高新三中"),
    ("010506", "本部"): ("西安市第七十五中学", "西安市75中", "七十五中", "75中"),
    ("010408", "本部"): ("西安电子科技大学附属中学", "电子科技大学附属中学", "西电附中"),
    ("010609", "本部"): ("西安市东城第一中学", "东城第一中学", "东城一中"),
    ("010510", "本部"): ("西安市西航一中", "西航一中"),
    ("010415", "本部"): ("西安市航天中学", "航天中学"),
    ("010505", "本部"): ("西安市第六十六中学", "西安市66中", "六十六中", "66中"),
    ("010405", "本部"): ("西安市育才中学", "育才中学"),
    ("010513", "本部"): ("西安市车辆中学", "车辆中学"),
    ("010128", "国际合作"): ("西安铁一中国际合作学校", "铁一中国际合作学校", "铁一中国际部"),
    ("010617", "陆港"): ("铁一中陆港高级中学", "西安国际港务区铁一中陆港高级中学", "铁一陆港", "铁一中陆港"),
    ("010436", "本部"): ("西安崇是中学", "崇是中学"),
    ("010617", "金湾"): ("西咸新区铁一中金湾中学", "铁一中金湾中学", "铁一金湾"),
    ("010545", "创新港"): ("西安市创新港中学", "创新港中学", "交大创新港"),
    ("010623", "陆港"): ("高新一中陆港中学", "西安国际港务区高新一中陆港中学", "高新陆港"),
    ("010443", "航天"): (
        "西安交通大学附属中学航天高级中学",
        "西安交大附中航天高级中学",
        "交大附中航天高级中学",
        "交大航天",
    ),
    ("010547", "空港"): ("西咸新区空港实验高级中学", "空港实验高级中学", "交大空港"),
    ("010448", "本部"): ("西安市高新第二高级中学", "高新第二高级中学", "高新二中"),
    ("010121", "本部"): ("西安市太乙路中学", "西安太乙路中学", "太乙路中学"),
    ("010453", "实验"): ("西安高新一中实验中学", "高新一中实验中学", "高新实验中学", "高新实验"),
    ("010219", "分校"): ("西安市第八十九中学分校", "西安市89中分校", "八十九中分校", "89中分校"),
    ("010449", "本部"): ("西安市航天城第一中学", "航天城第一中学", "航天城一中"),
    ("010923", "本部"): ("西安市航天城第二中学", "航天城第二中学", "航天城二中"),
    ("010624", "陆港"): (
        "陕西师范大学陆港高级中学",
        "西安市浐灞国际港陕西师范大学陆港中学",
        "师大陆港",
    ),
    ("010625", "本部"): ("西安国际港务区实验中学", "国际港务区实验中学", "港务区实验中学"),
    ("010434", "本部"): ("西安高新唐南中学", "唐南中学"),
    ("010444", "本部"): ("西安市曲江第二中学", "曲江第二中学", "曲江二中"),
    ("010603", "本部"): ("西安市第五十五中学", "西安市55中", "五十五中", "55中"),
    ("010451", "本部"): ("西安市雁塔区第二中学", "雁塔区第二中学", "雁塔二中"),
    ("010108", "本部"): ("西安市第二中学", "西安市二中", "西安二中", "二中", "2中"),
    ("010209", "本部"): ("西安市第七十二中学", "西安市72中", "七十二中", "72中"),
    ("010532", "浐灞"): ("西安市西大附中浐灞中学", "西大附中浐灞中学", "西大浐灞"),
    ("011004", "本部"): ("高新区第四完全中学", "西安高新区第四完全中学", "高新四完", "高新四完中"),
    ("010452", "本部"): ("西安市阳光中学", "西安阳光中学", "阳光中学"),
    ("010535", "本部"): ("西安市经开第三中学", "经开第三中学", "经开三中"),
    ("010610", "本部"): ("西安市五环中学", "五环中学"),
    ("010214", "本部"): ("西安市黄河中学", "黄河中学"),
    ("010503", "本部"): ("西安市第四十八中学", "西安市48中", "四十八中", "48中"),
    ("010107", "本部"): ("西安市中铁中学", "中铁中学"),
    ("010437", "本部"): ("西安雁南中学", "雁南中学"),
    ("010550", "本部"): ("西安市浐灞第二中学", "浐灞第二中学", "浐灞二中"),
    ("010546", "泾河"): ("西咸新区泾河新城第一中学", "泾河新城第一中学", "泾河一中"),
    ("010216", "本部"): ("西安市华山中学", "华山中学"),
    ("010615", "本部"): ("西安市庆华中学", "庆华中学"),
    ("010501", "本部"): ("西安市第十一中学", "西安市11中", "十一中", "11中"),
    ("010409", "本部"): ("西安东仪中学", "东仪中学"),
    ("010602", "本部"): ("西安市第三十四中学", "西安市34中", "三十四中", "34中"),
    ("010427", "本部"): ("西安太白学校", "太白学校", "太白中学"),
    ("010208", "本部"): ("西安市第三十中学", "西安市30中", "三十中", "30中"),
    ("010526", "本部"): ("西安锦园中学", "锦园中学"),
    ("010424", "本部"): ("西安藤信高级中学", "藤信高级中学", "藤信中学"),
    ("010512", "本部"): ("西安市第五十八中学", "西安市58中", "五十八中", "58中"),
    ("010401", "本部"): ("西安市第四十五中学", "西安市45中", "四十五中", "45中"),
    ("010210", "本部"): ("西安市大明宫中学", "大明宫中学", "大明宫"),
    ("010217", "本部"): ("西安市昆仑中学", "昆仑中学"),
    ("010511", "本部"): ("西安市汉都新苑中学", "汉都新苑中学", "汉都新苑"),
    ("010203", "本部"): ("西安市第三十八中学", "西安市38中", "三十八中", "38中"),
    ("010402", "本部"): ("西安市第四十六中学", "西安市46中", "四十六中", "46中"),
    ("010529", "本部"): ("长庆二中", "西安市未央区长庆二中"),
    ("010218", "本部"): ("西安市东方中学", "东方中学"),
    ("010620", "本部"): ("西安市宇航中学", "宇航中学"),
    ("010403", "本部"): ("西安市第五十三中学", "西安市53中", "五十三中", "53中"),
    ("010206", "本部"): ("西安市第四十三中学", "西安市43中", "四十三中", "43中"),
    ("010413", "本部"): ("西安电子科技中学", "电子科技中学", "西科中学"),
    ("010621", "本部"): ("西安西港花园高级中学", "西港花园高级中学", "西港花园中学"),
    ("010318", "本部"): ("西安外国语学校", "外国语附属中学"),
    ("010601", "本部"): ("西安市第十九中学", "西安市19中", "十九中", "19中"),
    ("010604", "本部"): ("西安市第六十二中学", "西安市62中", "六十二中", "62中"),
    ("010425", "本部"): ("西安博迪学校", "博迪学校", "博迪中学"),
    ("010521", "本部"): ("西安博爱学校", "博爱学校", "博爱"),
    ("010544", "泾河"): ("西咸泾河泾华学校", "泾华学校", "泾华"),
    ("010133", "本部"): ("西安思源中学", "思源中学"),
    ("011008", "本部"): ("西安高新区第五高级中学", "高新区第五高级中学", "高新五中", "高新五中zz"),
    ("010528", "本部"): ("西安市经开第二中学", "经开第二中学", "经开二中"),
    ("011408", "泾河"): ("西咸新区黄冈泾河中学", "黄冈泾河中学", "黄冈"),
}


@dataclass(frozen=True)
class CitywideSchoolSpec:
    """Canonical identity and metadata for any of the 116 Xi'an schools."""

    school_code: str
    school_name: str
    campus: str
    district: str
    plan_district: str
    batch: str
    ownership: str
    aliases: tuple[str, ...]
    id_key: str

    @property
    def school_id(self) -> str:
        return school_identity(CITY_XIAN, self.school_name, self.school_code, self.campus)


def _clean_citywide_school_label(raw_name: str | None) -> str:
    if not raw_name:
        return ""
    text = re.sub(r"\s+", "", str(raw_name).strip())
    # Repeatedly strip trailing parenthetical / bracket qualifiers such as
    # `(普高)`, `(省示范)`, `（西安交通大学附属中学空港高级中学）`, `【1.1w】`, `（西光中学分校）`.
    prev = None
    while text != prev:
        prev = text
        text = re.sub(r"[（(][^）)]*[）)]$", "", text)
        text = re.sub(r"【[^】]*】$", "", text)
    return text.strip()


def _parse_2025_handbook_score(raw_value: str | int | float | None) -> float | None:
    """Parse an 820-scale 2025 cutoff score from handbook strings, ignoring `补录<count>` vacancy notes."""
    if raw_value is None:
        return None
    if isinstance(raw_value, (int, float)):
        val = float(raw_value)
        return val if 450.0 <= val <= 820.0 else None

    text = str(raw_value).strip()
    if not text:
        return None
    # Strip supplementary recruitment seat counts like `城六补录179` or `补录237`
    cleaned = re.sub(r"(?:城六(?:区)?)?补录\s*\d+(?:\.\d+)?", "", text)
    if not cleaned.strip():
        return None

    # Prefer explicit `城六` / `城六区` score when both 城六 and 长安/鄠县 lines are listed
    six_match = re.search(r"城六(?:区)?\s*(\d{3}(?:\.\d+)?)", cleaned)
    if six_match:
        val = float(six_match.group(1))
        if 450.0 <= val <= 820.0:
            return val

    match = re.search(r"(\d{3}(?:\.\d+)?)", cleaned)
    if not match:
        return None
    val = float(match.group(1))
    return val if 450.0 <= val <= 820.0 else None


class CitywideSchoolResolver:
    """Collision-safe resolver for all 116 Xi'an schools."""

    def __init__(self, specs: Sequence[CitywideSchoolSpec]) -> None:
        self.specs: tuple[CitywideSchoolSpec, ...] = tuple(specs)
        self.by_school_id: dict[str, CitywideSchoolSpec] = {s.school_id: s for s in self.specs}
        self.by_code_campus: dict[tuple[str, str], CitywideSchoolSpec] = {
            (s.school_code, s.campus): s for s in self.specs
        }
        code_groups: dict[str, list[CitywideSchoolSpec]] = {}
        for s in self.specs:
            code_groups.setdefault(s.school_code, []).append(s)
        # Only index unambiguous school codes; shared codes like `010617` MUST resolve via name/campus.
        self.unique_by_code: dict[str, CitywideSchoolSpec] = {
            code: group[0] for code, group in code_groups.items() if len(group) == 1
        }
        self.alias_index: dict[str, CitywideSchoolSpec] = {}
        for s in self.specs:
            for alias in s.aliases:
                cleaned = _clean_citywide_school_label(alias)
                if cleaned:
                    self.alias_index[cleaned] = s

    def resolve(
        self,
        raw_name: str | None,
        *,
        school_code: str | None = None,
        campus: str | None = None,
    ) -> CitywideSchoolSpec | None:
        cleaned_code = (school_code or "").strip()
        cleaned_campus = (campus or "").strip()
        if cleaned_code and cleaned_campus:
            hit = self.by_code_campus.get((cleaned_code, cleaned_campus))
            if hit is not None:
                return hit
        if cleaned_code and cleaned_code in self.unique_by_code:
            return self.unique_by_code[cleaned_code]

        cleaned_name = _clean_citywide_school_label(raw_name)
        if not cleaned_name:
            return None
        return self.alias_index.get(cleaned_name)


def _load_official_plan_districts(
    root: Path,
    base_resolver: CitywideSchoolResolver,
) -> dict[str, str]:
    """Extract canonical official `plan_district` per `school_id` from 2025/2026 official plan JSONs."""
    plan_districts: dict[str, str] = {}
    # Read 2025 first, then 2026 so 2026 takes precedence when both exist.
    for rel in (
        "docs/business/evidence/phase2-20261125/2025-school-plan-extracted.json",
        "docs/business/evidence/phase2-20261125/2026-school-plan-extracted-candidates.json",
    ):
        path = root / rel
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for src in data.get("sources", []):
            for row in src.get("rows", []):
                spec = base_resolver.resolve(row.get("school_name_raw"))
                plan_dist = (row.get("plan_district") or "").strip()
                if spec is not None and plan_dist:
                    plan_districts[spec.school_id] = plan_dist
    return plan_districts


def load_citywide_school_specs(repo_root: Path | None = None) -> tuple[CitywideSchoolSpec, ...]:
    """Load all 116 Xi'an schools from `legacy-school-details.json` with verified aliases & official `plan_district`."""
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    legacy_path = resolve_legacy_school_details_path(root)
    legacy_rows = json.loads(legacy_path.read_text(encoding="utf-8"))

    code_counts = Counter((row.get("code") or "").strip() for row in legacy_rows)

    base_specs: list[CitywideSchoolSpec] = []
    for row in legacy_rows:
        code = (row.get("code") or "").strip()
        name = (row.get("name") or "").strip()
        campus = (row.get("campus") or "本部").strip() or "本部"
        district = (row.get("district") or "").strip()
        batch = (row.get("batch") or "第二批次").strip() or "第二批次"
        plan_info = row.get("plan") or {}
        ownership = (plan_info.get("source") or "公办").strip() or "公办"

        pilot_spec = PILOT_BY_CODE.get(code)
        alias_list: list[str] = [name]
        if pilot_spec is not None and pilot_spec.school_name == name:
            alias_list.extend(pilot_spec.aliases)
            default_plan_district = pilot_spec.plan_district
        else:
            default_plan_district = district
        alias_list.extend(_EXTRA_SCHOOL_ALIASES.get((code, campus), ()))

        # Deduplicate aliases preserving order
        seen_aliases: set[str] = set()
        deduped_aliases: list[str] = []
        for a in alias_list:
            if a and a not in seen_aliases:
                seen_aliases.add(a)
                deduped_aliases.append(a)

        # Keep `id_key == school_code` for unique codes so all 27 pilot schools keep 100% identical IDs!
        id_key = code if code_counts[code] == 1 else f"{code}-{campus}"

        base_specs.append(
            CitywideSchoolSpec(
                school_code=code,
                school_name=name,
                campus=campus,
                district=district,
                plan_district=default_plan_district,
                batch=batch,
                ownership=ownership,
                aliases=tuple(deduped_aliases),
                id_key=id_key,
            )
        )

    base_resolver = CitywideSchoolResolver(base_specs)
    official_plan_districts = _load_official_plan_districts(root, base_resolver)

    enriched: list[CitywideSchoolSpec] = []
    for spec in base_specs:
        official_pd = official_plan_districts.get(spec.school_id)
        if official_pd and official_pd != spec.plan_district:
            enriched.append(
                CitywideSchoolSpec(
                    school_code=spec.school_code,
                    school_name=spec.school_name,
                    campus=spec.campus,
                    district=spec.district,
                    plan_district=official_pd,
                    batch=spec.batch,
                    ownership=spec.ownership,
                    aliases=spec.aliases,
                    id_key=spec.id_key,
                )
            )
        else:
            enriched.append(spec)

    return tuple(enriched)


@dataclass(frozen=True)
class CitywideOfficialPlanSummary:
    """Citywide and per-school (keyed by `school_id`) L1 official plan metrics for 2025 & 2026."""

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


def load_citywide_official_plan_evidence(
    resolver: CitywideSchoolResolver,
    repo_root: Path | None = None,
) -> CitywideOfficialPlanSummary:
    """Load L1 official 2025 & 2026 PDF-extracted admission plans across all 116 schools."""
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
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
        seen_ids: set[str] = set()

        for src in data["sources"]:
            src_url = src.get("url")
            src_file = src.get("source_file", f"{year}-plans.pdf")
            src_sha = src.get("sha256", "")
            for row in src["rows"]:
                total = int(row["total"])
                unified = int(row["unified_category"] or 0)
                city_total += total
                city_unified += unified

                spec = resolver.resolve(row.get("school_name_raw"))
                if spec is None:
                    continue

                ev_id = _stable_evidence_id(f"official-plan-{year}-{spec.id_key}")
                if ev_id in seen_ids:
                    continue
                seen_ids.add(ev_id)

                plan_dist = row.get("plan_district") or spec.plan_district
                school_map[spec.school_id] = {
                    "total": total,
                    "unified_category": row.get("unified_category"),
                    "special_curriculum_within_unified": row.get("special_curriculum_within_unified"),
                    "directional_category": row.get("directional_category"),
                    "plan_district": plan_dist,
                    "source_file": src_file,
                }
                items.append(
                    RawEvidenceCreate(
                        id=ev_id,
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
                            "ownership": src.get("ownership", spec.ownership),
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
    return CitywideOfficialPlanSummary(
        citywide_total_2025=t25,
        citywide_total_2026=t26,
        citywide_unified_2025=u25,
        citywide_unified_2026=u26,
        school_plans_2025=map25,
        school_plans_2026=map26,
        evidence_items=[*items25, *items26],
    )


def load_citywide_historical_cutoff_evidence(
    resolver: CitywideSchoolResolver,
    repo_root: Path | None = None,
) -> list[RawEvidenceCreate]:
    """Load 2023-2025 historical cutoffs from `legacy-school-details.json` & `2025-school-rows.json`."""
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    items: list[RawEvidenceCreate] = []

    legacy_path = resolve_legacy_school_details_path(root)
    legacy_rows = json.loads(legacy_path.read_text(encoding="utf-8"))
    full_marks_by_year = {2023: 700.0, 2024: 700.0, 2025: 820.0}

    for row in legacy_rows:
        spec = resolver.resolve(
            row.get("name"),
            school_code=row.get("code"),
            campus=row.get("campus"),
        )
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
                    id=_stable_evidence_id(f"legacy-details-{year}-{spec.id_key}"),
                    publish_time=datetime(year, 8, 15, tzinfo=timezone.utc),
                    source_platform="legacy_volunteer_directory",
                    source_url=None,
                    source_post_id=f"legacy-details-{year}-{spec.id_key}",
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
                    origin_cluster_key=f"legacy-details-{year}-{spec.id_key}",
                    marketing_risk_score=0.0,
                    raw_payload_json={"source": "legacy-school-details.json", "year": year, "raw_score": score_val},
                )
            )

    s25_path = root / "docs/business/evidence/admission-ranks-2025-2026/2025-school-rows.json"
    s25_data = json.loads(s25_path.read_text(encoding="utf-8"))
    seen_s25_ids: set[str] = set()
    for row in s25_data["rows"]:
        spec = resolver.resolve(row.get("school"))
        if spec is None:
            continue
        score = _parse_2025_handbook_score(row.get("score_raw"))
        if score is None:
            continue
        ev_id = _stable_evidence_id(f"2025-school-rows-{spec.id_key}")
        if ev_id in seen_s25_ids:
            continue
        seen_s25_ids.add(ev_id)
        items.append(
            RawEvidenceCreate(
                id=ev_id,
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
                origin_cluster_key=f"handbook-2025-{spec.id_key}",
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


def load_citywide_2026_social_evidence(
    resolver: CitywideSchoolResolver,
    repo_root: Path | None = None,
) -> list[RawEvidenceCreate]:
    """Load all real 2026 multi-channel social media observations for all 116 Xi'an schools.

    Preserves every real dirty / outlier / conflicting sample untouched so the P1-1
    5-step cross-validation engine arbitrates them authentically.
    """
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    items: list[RawEvidenceCreate] = []

    # Channel 1: 小红书 (xhs-2026-admission-candidates.json)
    xhs_path = root / "docs/business/evidence/phase2-20261125/xhs-2026-admission-candidates.json"
    xhs_data = json.loads(xhs_path.read_text(encoding="utf-8"))
    xhs_src = xhs_data["source"]
    xhs_seen: dict[str, int] = {}
    for row in xhs_data["rows"]:
        spec = resolver.resolve(
            row.get("school_name_raw"),
            school_code=row.get("school_code"),
            campus=row.get("campus"),
        )
        if spec is None:
            continue
        score = row.get("reported_score")
        if score is None:
            continue
        dup_idx = xhs_seen.get(spec.school_id, 0)
        xhs_seen[spec.school_id] = dup_idx + 1
        id_suffix = "" if dup_idx == 0 else f"-dup{dup_idx}"
        items.append(
            RawEvidenceCreate(
                id=_stable_evidence_id(f"xhs-2026-{spec.id_key}{id_suffix}"),
                publish_time=datetime(2026, 10, 11, tzinfo=timezone.utc),
                source_platform="xiaohongshu",
                source_url=xhs_src.get("canonical_url"),
                source_post_id=f"xhs-{xhs_src.get('note_id')}{id_suffix}",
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
                origin_cluster_key=f"xhs-6acb48ed-{spec.id_key}",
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
    wc_seen: dict[str, int] = {}
    for row in wc_data["rows"]:
        spec = resolver.resolve(row.get("school"))
        if spec is None:
            continue
        score = row.get("score")
        if score is None:
            continue
        rep_rank = int(row["reported_rank"]) if row.get("reported_rank") else None
        dup_idx = wc_seen.get(spec.school_id, 0)
        wc_seen[spec.school_id] = dup_idx + 1
        id_suffix = "" if dup_idx == 0 else f"-dup{dup_idx}"
        items.append(
            RawEvidenceCreate(
                id=_stable_evidence_id(f"wechat-chuangyi-2026-{spec.id_key}{id_suffix}"),
                publish_time=wc_pub_dt,
                source_platform="wechat_mp",
                source_url=wc_data.get("source_url"),
                source_post_id=f"wx-chuangyi-2247489898{id_suffix}",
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
                origin_cluster_key=f"wx-chuangyi-2247489898-{spec.id_key}",
                marketing_risk_score=0.25,
                raw_payload_json={
                    "channel": "2026-wechat-school-table.json",
                    "publisher": wc_data.get("publisher"),
                    "row": row.get("row"),
                    "school_raw": row.get("school"),
                },
            )
        )

    # Channel 3: 3 图 TSV (2026-school-rows.tsv) - primary archived admission images transcribed (L2)
    tsv_path = root / "docs/business/evidence/admission-ranks-2025-2026/2026-school-rows.tsv"
    tsv_seen: dict[str, int] = {}
    with tsv_path.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            spec = resolver.resolve(row.get("school"))
            if spec is None:
                continue
            raw_score = (row.get("score") or "").strip()
            try:
                score_val = float(raw_score)
            except ValueError:
                continue
            raw_rank = (row.get("reported_rank") or "").strip()
            rep_rank = int(raw_rank) if raw_rank.isdigit() else None
            dup_idx = tsv_seen.get(spec.school_id, 0)
            tsv_seen[spec.school_id] = dup_idx + 1
            id_suffix = "" if dup_idx == 0 else f"-dup{dup_idx}"
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"tsv-3img-2026-{spec.id_key}{id_suffix}"),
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
                    origin_cluster_key=f"tsv-3img-2026-{spec.id_key}",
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
    er_seen_general_ids: set[str] = set()

    for row in er_data.get("school_rows", []):
        spec = resolver.resolve(row.get("school"), school_code=row.get("school_code"))
        if spec is None:
            continue
        unified_score = row.get("unified")
        continuation_score = row.get("continuation")

        if unified_score is not None:
            er_seen_general_ids.add(spec.school_id)
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"planner-zhengyan-2026-general-{spec.id_key}"),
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
                    origin_cluster_key=f"bjh-zhengyan-general-{spec.id_key}",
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
                    id=_stable_evidence_id(f"planner-zhengyan-2026-d2g-{spec.id_key}"),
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
                    origin_cluster_key=f"bjh-zhengyan-d2g-{spec.id_key}",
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
                spec = resolver.resolve(row[0])
                if spec is None:
                    continue
                score = float(row[1])
                items.append(
                    RawEvidenceCreate(
                        id=_stable_evidence_id(f"wechat-xinxi-2026-{spec.id_key}"),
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
                        origin_cluster_key=f"wx-xinxi-2650678229-{spec.id_key}",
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
                spec = resolver.resolve(row[0])
                if spec is None or spec.school_id in er_seen_general_ids:
                    continue
                score = float(row[1])
                items.append(
                    RawEvidenceCreate(
                        id=_stable_evidence_id(f"planner-zhengyan-2026-general-{spec.id_key}"),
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
                        origin_cluster_key=f"bjh-zhengyan-general-{spec.id_key}",
                        marketing_risk_score=0.20,
                        raw_payload_json={
                            "channel": "social-public-source-pilot.json",
                            "publisher": publisher,
                            "school_raw": row[0],
                        },
                    )
                )

    # Channel 6: 公开自然检索摘录 (2026-school-search-evidence-20261108.json) -> L4 clue (weight 0)
    se_path = root / "docs/internal/2026-school-search-evidence-20261108.json"
    if se_path.exists():
        se_data = json.loads(se_path.read_text(encoding="utf-8"))
        src_meta = se_data.get("sources", {}).get("school_summary_1108", {})
        for row in se_data.get("candidates", []):
            spec = resolver.resolve(row.get("school"))
            if spec is None:
                continue
            score = row.get("score")
            if score is None:
                continue
            items.append(
                RawEvidenceCreate(
                    id=_stable_evidence_id(f"search-snippet-1108-2026-{spec.id_key}"),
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
                    origin_cluster_key=f"sogou-snippet-1108-{spec.id_key}",
                    marketing_risk_score=0.0,
                    raw_payload_json={
                        "channel": "2026-school-search-evidence-20261108.json",
                        "original_access": src_meta.get("original_access"),
                    },
                )
            )

    return items


@dataclass(frozen=True)
class CitywideDatasetBundle:
    """Complete read-only bundle loaded from repository evidence files for all 116 Xi'an schools."""

    schools: tuple[CitywideSchoolSpec, ...]
    resolver: CitywideSchoolResolver
    score_rank_tables: list[ScoreRankTable]
    plan_summary: CitywideOfficialPlanSummary
    historical_cutoff_evidence: list[RawEvidenceCreate]
    social_2026_evidence: list[RawEvidenceCreate]

    @property
    def all_raw_evidence(self) -> list[RawEvidenceCreate]:
        return [
            *self.plan_summary.evidence_items,
            *self.historical_cutoff_evidence,
            *self.social_2026_evidence,
        ]


def load_citywide_dataset_bundle(repo_root: Path | None = None) -> CitywideDatasetBundle:
    """Load the full 116-school Xi'an Six-District dataset bundle (strictly read-only)."""
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    specs = load_citywide_school_specs(root)
    resolver = CitywideSchoolResolver(specs)
    return CitywideDatasetBundle(
        schools=specs,
        resolver=resolver,
        score_rank_tables=load_pilot_score_rank_tables(root),
        plan_summary=load_citywide_official_plan_evidence(resolver, root),
        historical_cutoff_evidence=load_citywide_historical_cutoff_evidence(resolver, root),
        social_2026_evidence=load_citywide_2026_social_evidence(resolver, root),
    )


def build_citywide_2026_calibration_contexts(
    bundle: CitywideDatasetBundle,
) -> dict[str, CrossValidationContext]:
    """Build per-school CrossValidationContext keyed by `school_id` using ONLY <=2025 history, curves & L1 plans."""
    table_2025 = next(t for t in bundle.score_rank_tables if t.year == 2025)
    table_2026 = next(t for t in bundle.score_rank_tables if t.year == 2026)

    hist_2025_scores: dict[str, list[float]] = {s.school_id: [] for s in bundle.schools}
    for ev in bundle.historical_cutoff_evidence:
        if ev.reference_year == 2025 and ev.school_id in hist_2025_scores and ev.numeric_min is not None:
            hist_2025_scores[ev.school_id].append(ev.numeric_min)

    contexts: dict[str, CrossValidationContext] = {}
    for spec in bundle.schools:
        baselines: list[HistoricalBaseline] = []
        s25_list = hist_2025_scores.get(spec.school_id, [])
        if s25_list:
            s25_med = float(median(s25_list))
            r25, _ = _score_to_rank_and_percentile(table_2025, s25_med)
            baselines.append(
                HistoricalBaseline(
                    reference_year=2025,
                    cutoff_score=round(s25_med, 2),
                    score_full_mark=820.0,
                    cutoff_rank=r25,
                    cutoff_percentile=None,
                    admission_type=AdmissionType.GENERAL,
                    is_official=False,
                )
            )

        plan_26 = bundle.plan_summary.school_plans_2026.get(spec.school_id)
        qctx = (
            QuotaCapacityContext(
                planned_quota=int(plan_26["total"]),
                total_candidates=table_2026.total_candidates,
            )
            if plan_26
            else None
        )

        contexts[spec.school_id] = CrossValidationContext(
            target_score_full_mark=640.0,
            score_rank_tables=bundle.score_rank_tables,
            historical_baselines=baselines,
            quota_capacity_context=qctx,
        )
    return contexts


def make_citywide_scope(
    spec: CitywideSchoolSpec,
    *,
    reference_year: int,
    admission_type: AdmissionType = AdmissionType.GENERAL,
    metric_type: MetricType = MetricType.CUTOFF_SCORE,
) -> CalibrationScope:
    return CalibrationScope(
        city=CITY_XIAN,
        admission_unit=ADMISSION_UNIT_XIAN_SIX,
        district=spec.district,
        plan_district=spec.plan_district,
        school_id=spec.school_id,
        school_name=spec.school_name,
        school_code=spec.school_code,
        campus=spec.campus,
        reference_year=reference_year,
        batch=spec.batch,
        admission_type=admission_type,
        metric_type=metric_type,
    )
