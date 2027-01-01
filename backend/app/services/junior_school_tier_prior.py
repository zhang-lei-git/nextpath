"""Objective Xi'an 31-school junior high tier prior (P5-1).

Provides a strictly curated, non-quota-based tier prior for Xi'an six-district
strong junior high schools (T1: 9, T2: 12, T3: 10; unlisted schools -> T0).

Rules:
  - Never uses `directional_quota_total` to classify or tier junior schools.
  - Never shifts unlisted (`T0`) schools or strong schools without any school-local rank.
  - Only applies when `district_rank` is absent/invalid and mature paired school
    calibration (`>=15` samples) is not available.
  - Uses piecewise linear interpolation on school-local percentile `p_s` -> wide
    citywide percentile interval `[pct_low, pct_high]`, clamped smoothly to `[0.5%, 95.0%]`.
  - When only `class_rank` is provided, maps via default `N_class = 48` and class type,
    then widens both sides by `±2.0%`.
  - Exposes a conservative 75th-percentile point `pct_safe_conservative` inside
    `[pct_low, pct_high]` for safe-tier school cutoff without adding noisy UI copy.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

JuniorTierCode = Literal["T1", "T2", "T3"]
JuniorTierOrDefault = Literal["T1", "T2", "T3", "T0"]

DEFAULT_CLASS_SIZE = 48
CLASS_RANK_EXTRA_WIDENING_PP = 2.0
PRIOR_PCT_FLOOR = 0.5
PRIOR_PCT_CEIL = 95.0
SAFE_CONSERVATIVE_QUANTILE = 0.75

_KEY_CLASS_TYPES = frozenset({"重点", "重点班", "实验", "实验班", "创新", "创新班"})
_PARALLEL_CLASS_TYPES = frozenset({"平行", "平行班", "普通", "普通班"})


@dataclass(frozen=True)
class JuniorSchoolTierSpec:
    canonical_name: str
    tier: JuniorTierCode
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class JuniorTierPriorEstimate:
    canonical_school: str
    tier_code: JuniorTierCode
    school_percentile: float
    pct_low: float
    pct_high: float
    pct_center: float
    pct_safe_conservative: float
    basis_kind: Literal["grade_rank", "class_rank"]
    class_type_applied: str


# Curated 31 strong junior high schools in Xi'an six districts (T1: 9, T2: 12, T3: 10).
JUNIOR_SCHOOL_TIER_SPECS: tuple[JuniorSchoolTierSpec, ...] = (
    # T1 (9 schools)
    JuniorSchoolTierSpec(
        "西安市翱翔中学",
        "T1",
        ("翱翔中学", "西工大附中分校", "西北工业大学附属中学分校"),
    ),
    JuniorSchoolTierSpec(
        "西北工业大学附属中学（初中部）",
        "T1",
        ("西工大附中初中", "西北工业大学附属中学初中部"),
    ),
    JuniorSchoolTierSpec(
        "西安高新一中初级中学",
        "T1",
        ("西安市高新一中初级中学", "高新一中初中", "高新初中", "高新一中初中部"),
    ),
    JuniorSchoolTierSpec(
        "西安市辅轮中学",
        "T1",
        ("辅轮中学", "铁一中分校", "西安市铁一中学分校"),
    ),
    JuniorSchoolTierSpec(
        "西安市铁一中学（初中部）",
        "T1",
        ("铁一中初中", "西安铁一中初中部"),
    ),
    JuniorSchoolTierSpec(
        "西安交通大学附属中学（初中部）",
        "T1",
        ("交大附中初中", "西安交大附中初中部"),
    ),
    JuniorSchoolTierSpec(
        "西安交通大学附属中学分校（雁塔校区）",
        "T1",
        ("交大附中分校", "西安交大附中分校"),
    ),
    JuniorSchoolTierSpec(
        "西安市崇是中学",
        "T1",
        ("崇是中学", "陕师大附中分校", "陕西师范大学附属中学分校"),
    ),
    JuniorSchoolTierSpec(
        "陕西师范大学附属中学（初中部）",
        "T1",
        ("陕师大附中初中", "师大附中初中部"),
    ),
    # T2 (12 schools)
    JuniorSchoolTierSpec(
        "西安爱知初级中学",
        "T2",
        ("爱知中学", "西安爱知中学"),
    ),
    JuniorSchoolTierSpec(
        "西安高新唐南中学",
        "T2",
        ("唐南中学", "高新唐南"),
    ),
    JuniorSchoolTierSpec(
        "西安高新逸翠园初级中学",
        "T2",
        ("逸翠园初中", "高新逸翠园", "西安高新逸翠园中学"),
    ),
    JuniorSchoolTierSpec(
        "西安铁一中滨河学校（初中部）",
        "T2",
        ("铁一滨河", "铁一中滨河", "西安铁一中滨河高级中学初中部"),
    ),
    JuniorSchoolTierSpec(
        "西安铁一中湖滨中学",
        "T2",
        ("铁一湖滨", "铁一中湖滨"),
    ),
    JuniorSchoolTierSpec(
        "西安益新中学",
        "T2",
        ("益新中学",),
    ),
    JuniorSchoolTierSpec(
        "西安市曲江第一中学（初中部）",
        "T2",
        ("曲江一中初中", "曲江一中初中部"),
    ),
    JuniorSchoolTierSpec(
        "西安市第三中学（初中部）",
        "T2",
        ("市三中初中", "西安三中初中部", "尊德中学"),
    ),
    JuniorSchoolTierSpec(
        "西安高新第一初级中学",
        "T2",
        ("高新一初",),
    ),
    JuniorSchoolTierSpec(
        "西安高新第三初级中学",
        "T2",
        ("高新三初",),
    ),
    JuniorSchoolTierSpec(
        "西安高新第十一初级中学",
        "T2",
        ("高新十一初",),
    ),
    JuniorSchoolTierSpec(
        "陕西师范大学锦园中学",
        "T2",
        ("师大锦园", "陕师大锦园中学"),
    ),
    # T3 (10 schools)
    JuniorSchoolTierSpec(
        "西安汇知中学",
        "T3",
        ("汇知中学",),
    ),
    JuniorSchoolTierSpec(
        "西安市第八十三中学（初中部）",
        "T3",
        ("83中初中", "八十三中初中部", "行知中学"),
    ),
    JuniorSchoolTierSpec(
        "西安市含光中学",
        "T3",
        ("含光中学", "西工大含光"),
    ),
    JuniorSchoolTierSpec(
        "西安市第二十六中学",
        "T3",
        ("26中", "西安26中"),
    ),
    JuniorSchoolTierSpec(
        "西安市第七十中学",
        "T3",
        ("70中", "西安70中"),
    ),
    JuniorSchoolTierSpec(
        "西安市第八十五中学",
        "T3",
        ("85中", "西安85中"),
    ),
    JuniorSchoolTierSpec(
        "西安电子科技大学附属中学（初中部）",
        "T3",
        ("西电附中初中", "西电附中初中部"),
    ),
    JuniorSchoolTierSpec(
        "西北大学附属中学（初中部）",
        "T3",
        ("西大附中初中", "西大附中初中部"),
    ),
    JuniorSchoolTierSpec(
        "西安经开第一中学",
        "T3",
        ("经开一中", "经开第一学校", "经开一校"),
    ),
    JuniorSchoolTierSpec(
        "西安市第八十九中学（初中部）",
        "T3",
        ("89中初中", "八十九中初中部"),
    ),
)

# Piecewise linear interpolation anchors: school percentile (%) -> (citywide pct_low %, pct_high %).
TIER_INTERPOLATION_TABLES: dict[JuniorTierCode, tuple[tuple[float, float, float], ...]] = {
    "T1": (
        (10.0, 1.5, 5.5),
        (30.0, 6.5, 14.5),
        (50.0, 15.0, 26.0),
        (70.0, 27.0, 40.0),
        (85.0, 40.0, 55.0),
        (95.0, 53.0, 68.0),
    ),
    "T2": (
        (10.0, 3.0, 8.0),
        (30.0, 11.0, 20.0),
        (50.0, 22.0, 34.0),
        (70.0, 36.0, 49.0),
        (85.0, 49.0, 63.0),
        (95.0, 60.0, 75.0),
    ),
    "T3": (
        (10.0, 5.0, 11.0),
        (30.0, 16.0, 26.0),
        (50.0, 30.0, 43.0),
        (70.0, 45.0, 58.0),
        (85.0, 57.0, 71.0),
        (95.0, 67.0, 82.0),
    ),
}

_STRIP_CHARS_RE = re.compile(r"[\s()（）\[\]【】]+")


def normalize_junior_school_name(name: str | None) -> str:
    """Normalize a junior school name by removing whitespace and parentheses."""
    if not name or not isinstance(name, str):
        return ""
    return _STRIP_CHARS_RE.sub("", name.strip()).lower()


def _build_lookup() -> dict[str, JuniorSchoolTierSpec]:
    lookup: dict[str, JuniorSchoolTierSpec] = {}
    for spec in JUNIOR_SCHOOL_TIER_SPECS:
        for candidate in (spec.canonical_name, *spec.aliases):
            key = normalize_junior_school_name(candidate)
            if key:
                lookup[key] = spec
    return lookup


_SCHOOL_LOOKUP: dict[str, JuniorSchoolTierSpec] = _build_lookup()


def match_junior_school_tier(junior_school: str | None) -> JuniorSchoolTierSpec | None:
    """Match a junior school name (or alias) to one of the 31 curated strong schools."""
    key = normalize_junior_school_name(junior_school)
    if not key:
        return None
    return _SCHOOL_LOOKUP.get(key)


def resolve_junior_school_tier(junior_school: str | None) -> JuniorTierOrDefault:
    """Return 'T1' / 'T2' / 'T3' for curated strong schools, or 'T0' otherwise."""
    spec = match_junior_school_tier(junior_school)
    return spec.tier if spec is not None else "T0"


def _clip(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def _interpolate_tier_interval(tier: JuniorTierCode, school_pct: float) -> tuple[float, float]:
    """Piecewise linear interpolation with smooth boundary clamping to [0.5%, 95.0%]."""
    table = TIER_INTERPOLATION_TABLES[tier]
    if school_pct <= table[0][0]:
        x0, lo0, hi0 = table[0]
        x1, lo1, hi1 = table[1]
        t = (school_pct - x0) / (x1 - x0)
        low = lo0 + t * (lo1 - lo0)
        high = hi0 + t * (hi1 - hi0)
    elif school_pct >= table[-1][0]:
        x0, lo0, hi0 = table[-2]
        x1, lo1, hi1 = table[-1]
        t = (school_pct - x1) / (x1 - x0)
        low = lo1 + t * (lo1 - lo0)
        high = hi1 + t * (hi1 - hi0)
    else:
        low, high = table[-1][1], table[-1][2]
        for (x0, lo0, hi0), (x1, lo1, hi1) in zip(table, table[1:]):
            if x0 <= school_pct <= x1:
                t = (school_pct - x0) / (x1 - x0)
                low = lo0 + t * (lo1 - lo0)
                high = hi0 + t * (hi1 - hi0)
                break
    low_c = _clip(low, PRIOR_PCT_FLOOR, PRIOR_PCT_CEIL)
    high_c = _clip(high, PRIOR_PCT_FLOOR, PRIOR_PCT_CEIL)
    if high_c < low_c:
        high_c = low_c
    return low_c, high_c


def _class_percentile_to_school_percentile(
    class_rank: int,
    class_type_standard: str | None,
    *,
    class_size: int = DEFAULT_CLASS_SIZE,
) -> tuple[float, str]:
    p_c = _clip(class_rank / float(class_size), 0.02, 0.98)
    cleaned = (class_type_standard or "").strip()
    if cleaned in _KEY_CLASS_TYPES:
        return 0.05 + 0.35 * p_c, "重点"
    if cleaned in _PARALLEL_CLASS_TYPES:
        return 0.25 + 0.70 * p_c, "平行"
    return p_c, "均衡/未知"


def estimate_junior_tier_prior(
    *,
    junior_school: str | None,
    class_type_standard: str | None = None,
    grade_rank: int | None = None,
    grade_size: int | None = None,
    class_rank: int | None = None,
) -> JuniorTierPriorEstimate | None:
    """Estimate a citywide percentile interval from a strong junior school's local rank.

    Returns None when:
      - `junior_school` is not in the curated 31-school T1/T2/T3 registry (`T0`), or
      - neither valid `(grade_rank, grade_size)` nor valid `class_rank` is present.
    """
    spec = match_junior_school_tier(junior_school)
    if spec is None:
        return None

    has_grade = (
        grade_rank is not None
        and grade_size is not None
        and grade_rank > 0
        and grade_size > 0
        and grade_rank <= grade_size
    )
    has_class = class_rank is not None and class_rank > 0

    if has_grade:
        assert grade_rank is not None and grade_size is not None
        p_s = _clip(grade_rank / float(grade_size), 0.01, 0.99)
        school_pct = p_s * 100.0
        pct_low, pct_high = _interpolate_tier_interval(spec.tier, school_pct)
        basis_kind: Literal["grade_rank", "class_rank"] = "grade_rank"
        class_type_applied = (class_type_standard or "未知").strip() or "未知"
    elif has_class:
        assert class_rank is not None
        p_s, class_type_applied = _class_percentile_to_school_percentile(
            class_rank, class_type_standard
        )
        school_pct = p_s * 100.0
        base_low, base_high = _interpolate_tier_interval(spec.tier, school_pct)
        pct_low = _clip(base_low - CLASS_RANK_EXTRA_WIDENING_PP, PRIOR_PCT_FLOOR, PRIOR_PCT_CEIL)
        pct_high = _clip(base_high + CLASS_RANK_EXTRA_WIDENING_PP, PRIOR_PCT_FLOOR, PRIOR_PCT_CEIL)
        if pct_high < pct_low:
            pct_high = pct_low
        basis_kind = "class_rank"
    else:
        return None

    pct_low_r = round(pct_low, 1)
    pct_high_r = round(pct_high, 1)
    pct_center_r = round((pct_low_r + pct_high_r) / 2.0, 2)
    pct_safe_r = round(
        pct_low_r + SAFE_CONSERVATIVE_QUANTILE * (pct_high_r - pct_low_r),
        2,
    )
    return JuniorTierPriorEstimate(
        canonical_school=spec.canonical_name,
        tier_code=spec.tier,
        school_percentile=round(school_pct, 2),
        pct_low=pct_low_r,
        pct_high=pct_high_r,
        pct_center=pct_center_r,
        pct_safe_conservative=pct_safe_r,
        basis_kind=basis_kind,
        class_type_applied=class_type_applied,
    )
