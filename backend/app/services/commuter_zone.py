"""Xi'an 11 flat commuter zones, school-to-zone resolver, and intra-tier proximity sorting (P5-3).

Standalone, deterministic, zero-filesystem-dependency module (compatible with isolated
`model_replay_worker.py` replays).

Design guardrails:
  - 11 flat Xi'an commuter zones (6 urban districts + 5 major development zones); never
    swallow 高新区/曲江新区 into 雁塔区 or 经开区 into 未央区.
  - Strict separation from tier assignment & safety guardrails: proximity penalty ONLY
    adjusts intra-tier display order within `reach` / `match` / `safe` after tiering.
  - Never hides out-of-zone schools, never crosses tiers, never alters B_high safe anchors.
  - Automatically halves distance penalty at high score bands (>= 590 on 640 scale).
"""

from __future__ import annotations

import json
import re
from typing import Iterable, Sequence

# 11 flat Xi'an commuter zones (canonical UI & validation order)
XIAN_SIX_DISTRICTS: tuple[str, ...] = (
    "碑林区",
    "雁塔区",
    "莲湖区",
    "新城区",
    "未央区",
    "灞桥区",
)

XIAN_DEV_ZONES: tuple[str, ...] = (
    "高新区",
    "曲江新区",
    "经开区",
    "航天基地",
    "浐灞国际港",
)

XIAN_COMMUTER_ZONES: tuple[str, ...] = (
    "高新区",
    "雁塔区",
    "曲江新区",
    "碑林区",
    "莲湖区",
    "新城区",
    "未央区",
    "经开区",
    "航天基地",
    "灞桥区",
    "浐灞国际港",
)

XIAN_COMMUTER_ZONE_SET: frozenset[str] = frozenset(XIAN_COMMUTER_ZONES)
XIAN_DEV_ZONE_SET: frozenset[str] = frozenset(XIAN_DEV_ZONES)

# Mild intra-tier rank-equivalent distance penalties (distance 0 / 1 / 2 / 3)
COMMUTER_PENALTY_NORMAL: tuple[float, float, float, float] = (0.0, 450.0, 1000.0, 1600.0)
COMMUTER_PENALTY_HIGH_SCORE: tuple[float, float, float, float] = (0.0, 225.0, 500.0, 800.0)
HIGH_SCORE_THRESHOLD_640: float = 590.0
HIGH_SCORE_RATIO_THRESHOLD: float = HIGH_SCORE_THRESHOLD_640 / 640.0

# Symmetric adjacency graph across the 11 flat Xi'an commuter zones:
#   0 = same zone
#   1 = same commuter circle (adjacent / fast daily commute)
#   2 = nearby district
#   3 = cross-city (farther)
_DISTANCE_1_PAIRS: tuple[tuple[str, str], ...] = (
    ("高新区", "雁塔区"),
    ("高新区", "曲江新区"),
    ("雁塔区", "曲江新区"),
    ("雁塔区", "碑林区"),
    ("雁塔区", "航天基地"),
    ("曲江新区", "航天基地"),
    ("曲江新区", "碑林区"),
    ("碑林区", "新城区"),
    ("碑林区", "莲湖区"),
    ("莲湖区", "新城区"),
    ("莲湖区", "未央区"),
    ("莲湖区", "经开区"),
    ("新城区", "未央区"),
    ("新城区", "经开区"),
    ("新城区", "灞桥区"),
    ("未央区", "经开区"),
    ("灞桥区", "浐灞国际港"),
)

_DISTANCE_2_PAIRS: tuple[tuple[str, str], ...] = (
    ("高新区", "碑林区"),
    ("高新区", "莲湖区"),
    ("高新区", "航天基地"),
    ("雁塔区", "莲湖区"),
    ("曲江新区", "新城区"),
    ("曲江新区", "灞桥区"),
    ("碑林区", "航天基地"),
    ("新城区", "浐灞国际港"),
    ("未央区", "浐灞国际港"),
    ("未央区", "灞桥区"),
    ("经开区", "浐灞国际港"),
)

# Extended symmetric proximity for outer Xi'an districts (长安区 / 西咸新区) so schools in those
# districts still get reasonable ordering when compared with the 11 core commuter zones.
_OUTER_DISTANCE_PAIRS: dict[int, tuple[tuple[str, str], ...]] = {
    1: (
        ("长安区", "航天基地"),
        ("长安区", "高新区"),
        ("长安区", "雁塔区"),
        ("长安区", "曲江新区"),
    ),
    2: (
        ("长安区", "碑林区"),
        ("西咸新区", "高新区"),
        ("西咸新区", "莲湖区"),
        ("西咸新区", "未央区"),
        ("西咸新区", "经开区"),
    ),
}


def _build_distance_matrix() -> dict[str, dict[str, int]]:
    all_nodes = (*XIAN_COMMUTER_ZONES, "长安区", "西咸新区")
    matrix: dict[str, dict[str, int]] = {
        src: {dst: (0 if src == dst else 3) for dst in all_nodes}
        for src in all_nodes
    }
    for a, b in _DISTANCE_2_PAIRS:
        matrix[a][b] = 2
        matrix[b][a] = 2
    for a, b in _DISTANCE_1_PAIRS:
        matrix[a][b] = 1
        matrix[b][a] = 1
    for dist, pairs in _OUTER_DISTANCE_PAIRS.items():
        for a, b in pairs:
            matrix[a][b] = dist
            matrix[b][a] = dist
    return matrix


COMMUTER_DISTANCE_MATRIX: dict[str, dict[str, int]] = _build_distance_matrix()

# Alias normalization for district labels
_DISTRICT_ALIASES: dict[str, str] = {
    "高新": "高新区",
    "高新区": "高新区",
    "西安高新区": "高新区",
    "高新技术产业开发区": "高新区",
    "雁塔": "雁塔区",
    "雁塔区": "雁塔区",
    "曲江": "曲江新区",
    "曲江新区": "曲江新区",
    "碑林": "碑林区",
    "碑林区": "碑林区",
    "莲湖": "莲湖区",
    "莲湖区": "莲湖区",
    "新城": "新城区",
    "新城区": "新城区",
    "未央": "未央区",
    "未央区": "未央区",
    "经开": "经开区",
    "经开区": "经开区",
    "经济技术开发区": "经开区",
    "航天": "航天基地",
    "航天基地": "航天基地",
    "航天城": "航天基地",
    "国家民用航天产业基地": "航天基地",
    "灞桥": "灞桥区",
    "灞桥区": "灞桥区",
    "浐灞": "浐灞国际港",
    "国际港": "浐灞国际港",
    "国际港务区": "浐灞国际港",
    "港务区": "浐灞国际港",
    "浐灞生态区": "浐灞国际港",
    "浐灞国际港": "浐灞国际港",
    "长安": "长安区",
    "长安区": "长安区",
    "西咸": "西咸新区",
    "西咸新区": "西咸新区",
}

_STRIP_RE = re.compile(r"[\s()（）\[\]【】]+")
_TRAILING_PAREN_RE = re.compile(r"[（(][^）)]*[）)]$")


def _norm_key(name: str | None) -> str:
    if not name or not isinstance(name, str):
        return ""
    return _STRIP_RE.sub("", name.strip())


def _base_key(name: str | None) -> str:
    if not name or not isinstance(name, str):
        return ""
    text = re.sub(r"\s+", "", name.strip())
    prev = None
    while text != prev:
        prev = text
        text = _TRAILING_PAREN_RE.sub("", text)
    return _STRIP_RE.sub("", text)


# Explicit curated school -> commuter zone registry covering:
#   - All 116 Xi'an high schools in legacy-school-details.json
#   - All 8 extra 2026 public reference school names
#   - All 31 curated strong junior high schools & common aliases
_EXPLICIT_SCHOOL_ZONES_RAW: dict[str, tuple[str, ...]] = {
    "高新区": (
        "西安高新第一中学",
        "高新一中",
        "西安高新一中",
        "西安高新第三中学",
        "高新三中",
        "西安市高新第二高级中学",
        "高新二中",
        "西安高新一中实验中学",
        "高新实验中学",
        "西安高新唐南中学",
        "西安市高新唐南中学",
        "唐南中学",
        "高新区第四完全中学",
        "西安高新区第四完全中学",
        "高新四完",
        "高新四完中",
        "西安高新区第五高级中学",
        "高新五中",
        "西安高新一中初级中学",
        "西安市高新一中初级中学",
        "高新一中初中",
        "高新一中初中部",
        "高新初中",
        "西安高新逸翠园初级中学",
        "西安市高新逸翠园初级中学",
        "西安高新逸翠园中学",
        "西安市高新逸翠园中学",
        "逸翠园初中",
        "高新逸翠园",
        "西安高新第一初级中学",
        "西安市高新第一初级中学",
        "西安高新区第一初级中学",
        "高新一初",
        "西安高新第三初级中学",
        "西安市高新第三初级中学",
        "西安高新区第三初级中学",
        "高新三初",
        "西安高新第十一初级中学",
        "西安市高新第十一初级中学",
        "西安高新区第十一初级中学",
        "高新十一初",
    ),
    "曲江新区": (
        "西安市曲江第一中学",
        "西安曲江第一中学",
        "西安市曲江第一中学（初中部）",
        "曲江一中",
        "曲江一中初中",
        "西安市曲江第二中学",
        "曲江二中",
        "西安铁一中湖滨中学",
        "西安市铁一中湖滨中学",
        "铁一湖滨",
        "铁一中湖滨",
    ),
    "经开区": (
        "陕西省西安中学",
        "西安中学",
        "西安市经开第一中学",
        "西安经开第一中学",
        "西安市经开第一中学初中部",
        "经开一中",
        "西安市经开第二中学",
        "西安经开第二中学",
        "经开二中",
        "西安市经开第三中学",
        "西安经开第三中学",
        "经开三中",
    ),
    "航天基地": (
        "西安市航天中学",
        "航天中学",
        "西安交通大学附属中学航天高级中学",
        "西安交大附中航天高级中学",
        "交大附中航天高级中学",
        "交大航天",
        "西安市航天城第一中学",
        "航天城一中",
        "西安市航天城第二中学",
        "航天城二中",
        "西安市宇航中学",
        "宇航中学",
    ),
    "浐灞国际港": (
        "西安铁一中滨河高级中学",
        "西安铁一中滨河学校",
        "西安市铁一中滨河学校",
        "西安铁一中滨河学校（初中部）",
        "西安滨河学校",
        "铁一中滨河",
        "铁一滨河",
        "铁一中陆港高级中学",
        "西安国际港务区铁一中陆港高级中学",
        "铁一陆港",
        "高新一中陆港中学",
        "西安国际港务区高新一中陆港中学",
        "高新陆港",
        "陕西师范大学陆港高级中学",
        "浐灞国际港陕西师范大学陆港学校",
        "西安市浐灞国际港陕西师范大学陆港中学",
        "师大陆港",
        "西安国际港务区实验中学",
        "港务区实验中学",
        "西安市西大附中浐灞中学",
        "西大附中浐灞中学",
        "西安市浐灞第二中学",
        "浐灞二中",
        "交大附中浐灞右岸学校",
        "西安市浐灞丝路学校",
    ),
    "碑林区": (
        "西北工业大学附属中学",
        "西北工业大学附属中学（初中部）",
        "西工大附中",
        "西工大附中初中",
        "西安市翱翔中学",
        "西安翱翔中学",
        "翱翔中学",
        "西工大附中分校",
        "西北工业大学附属中学分校",
        "西安市铁一中学",
        "西安铁一中学",
        "西安市铁一中学（初中部）",
        "西安铁一中初中部",
        "铁一中",
        "铁一中初中",
        "西安市辅轮中学",
        "西安辅轮中学",
        "辅轮中学",
        "铁一中分校",
        "西安市铁一中学分校",
        "西安交通大学附属中学",
        "西安交通大学附属中学（初中部）",
        "西安交大附中初中部",
        "交大附中",
        "交大附中初中",
        "西安市第三中学",
        "西安第三中学",
        "西安市第三中学（初中部）",
        "西安三中初中部",
        "市三中初中",
        "尊德中学",
        "西安尊德中学",
        "西安市第二十六中学",
        "西安第二十六中学",
        "26中",
        "西安26中",
        "西北大学附属中学",
        "西北大学附属中学（初中部）",
        "西大附中",
        "西大附中初中",
        "西安市第六中学",
        "西安建筑科技大学附属中学",
        "西安市育才中学",
        "西安铁一中国际合作学校",
        "西安市太乙路中学",
        "西安太乙路中学",
        "太乙路中学(二十六中分校)",
        "太乙路中学",
        "西安市第八中学",
        "西安市第六中学分校",
        "西安市含光中学",
        "西安含光中学",
        "含光中学",
        "西工大含光",
        "西安市第八十二中学",
        "西安市中铁中学",
        "西安市第八十六中学",
        "西安市第七十一中学",
        "西安工业大学附中",
        "西安市第二中学",
        "西安市第二中学(三中二分校)",
    ),
    "雁塔区": (
        "陕西师范大学附属中学",
        "陕西师范大学附属中学（初中部）",
        "陕师大附中",
        "陕师大附中初中",
        "师大附中",
        "师大附中初中部",
        "西安市崇是中学",
        "西安崇是中学",
        "崇是中学",
        "陕师大附中分校",
        "陕西师范大学附属中学分校",
        "西安交通大学附属中学分校（雁塔校区）",
        "西安交通大学附属中学雁塔校区",
        "西安交通大学附属中学（雁塔校区）",
        "西安交大附中分校",
        "交大附中分校",
        "交大附中雁塔校区",
        "西安市第八十五中学",
        "西安第八十五中学",
        "85中",
        "西安85中",
        "西安电子科技大学附属中学",
        "西安电子科技大学附属中学（初中部）",
        "西电附中",
        "西电附中初中",
        "西安市雁塔区第二中学",
        "西安市阳光中学",
        "西安阳光中学",
        "西安雁南中学",
        "西安东仪中学",
        "西安太白学校",
        "西安藤信高级中学",
        "西安市第四十五中学",
        "西安市第四十六中学",
        "西安市第五十三中学",
        "西安电子科技中学",
        "西安博迪学校",
    ),
    "莲湖区": (
        "西安市第一中学",
        "西安高级中学",
        "西安市远东第一中学",
        "西安市庆安高级中学",
        "西安市远东第二中学",
        "西安市第七十中学",
        "西安第七十中学",
        "70中",
        "西安70中",
        "西安市莲湖第一中学",
        "西安市西电中学",
        "西安市第四十四中学",
        "西安市第四十二中学",
        "西安外国语学校",
        "西安市第二十五中学",
        "西安市第十中学",
        "西安市第三十一中学",
        "西安益新中学",
        "西安市益新中学",
        "益新中学",
    ),
    "新城区": (
        "西安市第八十三中学",
        "西安第八十三中学",
        "西安市第八十三中学（初中部）",
        "83中初中",
        "八十三中初中部",
        "行知中学",
        "西安行知中学",
        "西安市第八十九中学",
        "西安第八十九中学",
        "西安市第八十九中学（初中部）",
        "89中初中",
        "八十九中初中部",
        "西安市第八十九中学分校",
        "西安市西光中学",
        "西安市第七十二中学",
        "西安市第七十二中学(西光分校)",
        "西安市黄河中学",
        "西安市华山中学",
        "西安市第三十中学",
        "西安市昆仑中学",
        "西安市第三十八中学",
        "西安市东方中学",
        "西安市第四十三中学",
        "西安爱知初级中学",
        "陕西省西安爱知中学",
        "西安市爱知初级中学",
        "西安市爱知中学",
        "西安爱知中学",
        "爱知中学",
        "西安汇知中学",
        "西安市汇知中学",
        "汇知中学",
    ),
    "未央区": (
        "西安市第七十五中学",
        "西安市西航一中",
        "西安市第六十六中学",
        "西安市车辆中学",
        "西安市第四十八中学",
        "西安市第十一中学",
        "西安锦园中学",
        "西安市锦园中学",
        "陕西师范大学锦园中学",
        "陕师大锦园中学",
        "师大锦园",
        "锦园中学",
        "西安市第五十八中学",
        "西安市大明宫中学",
        "西安市汉都新苑中学",
        "长庆二中",
        "西安市未央区长庆二中",
        "西安博爱学校",
    ),
    "灞桥区": (
        "西安市东城第一中学",
        "西安市第五十五中学",
        "西安市五环中学",
        "西安市庆华中学",
        "西安市第三十四中学",
        "西安西港花园高级中学",
        "西安市第十九中学",
        "西安市第六十二中学",
        "西安思源中学",
    ),
    "长安区": (
        "陕西师范大学附属中学长安校区",
        "西安市长安区第一中学",
        "长安一中",
    ),
    "西咸新区": (
        "西安高新一中沣东中学",
        "高新一中沣东中学",
        "西咸新区秦汉中学",
        "陕西省西咸新区秦汉中学",
        "西咸新区铁一中金湾中学",
        "西安市创新港中学",
        "西咸新区空港实验高级中学",
        "西咸新区泾河新城第一中学",
        "西咸泾河泾华学校",
        "西咸新区黄冈泾河中学",
    ),
}

_EXACT_SCHOOL_ZONE_INDEX: dict[str, str] = {}
_BASE_SCHOOL_ZONE_INDEX: dict[str, str] = {}
for _zone, _names in _EXPLICIT_SCHOOL_ZONES_RAW.items():
    for _name in _names:
        _nk = _norm_key(_name)
        if _nk:
            _EXACT_SCHOOL_ZONE_INDEX[_nk] = _zone
        _bk = _base_key(_name)
        if _bk and _bk not in _BASE_SCHOOL_ZONE_INDEX:
            _BASE_SCHOOL_ZONE_INDEX[_bk] = _zone

# Keyword priority order: outer-district & specific campus qualifiers BEFORE broad dev-zone keywords
# so e.g. `高新一中陆港中学` -> `浐灞国际港` and `西安高新一中沣东中学` -> `西咸新区`.
_KEYWORD_ZONE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("西咸新区", ("西咸", "沣东", "沣西", "秦汉", "泾河", "空港", "金湾", "创新港")),
    ("长安区", ("长安校区", "长安区", "长安一中", "长安二中")),
    ("浐灞国际港", ("浐灞", "国际港", "陆港", "港务", "铁一中滨河", "铁一滨河", "滨河高级中学", "滨河学校")),
    ("航天基地", ("航天", "宇航中学")),
    ("曲江新区", ("曲江", "铁一湖滨", "铁一中湖滨")),
    ("经开区", ("经开",)),
    ("高新区", ("高新", "唐南", "逸翠园")),
    ("碑林区", ("碑林",)),
    ("雁塔区", ("雁塔",)),
    ("莲湖区", ("莲湖",)),
    ("新城区", ("新城",)),
    ("未央区", ("未央",)),
    ("灞桥区", ("灞桥",)),
)


def normalize_zone_label(label: str | None) -> str | None:
    """Normalize a district/zone string to its canonical zone label (or None if unknown)."""
    if not label or not isinstance(label, str):
        return None
    cleaned = label.strip()
    if not cleaned:
        return None
    return _DISTRICT_ALIASES.get(cleaned)


def sanitize_commuter_zones(zones: Iterable[str] | None) -> list[str]:
    """Validate and deduplicate zones into the 11 flat Xi'an commuter zones, preserving order."""
    if not zones:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in zones:
        if not isinstance(raw, str):
            continue
        canonical = normalize_zone_label(raw)
        if canonical and canonical in XIAN_COMMUTER_ZONE_SET and canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return result


def parse_preferred_zones_json(raw: str | list[str] | None) -> list[str]:
    """Parse `student_profiles.preferred_zones_json` safely into a sanitized list of zones."""
    if not raw:
        return []
    if isinstance(raw, list):
        return sanitize_commuter_zones(raw)
    if not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    return sanitize_commuter_zones(parsed)


def serialize_preferred_zones_json(zones: Iterable[str] | None) -> str | None:
    """Serialize sanitized zones into nullable JSON text (None when empty)."""
    cleaned = sanitize_commuter_zones(zones)
    if not cleaned:
        return None
    return json.dumps(cleaned, ensure_ascii=False)


def resolve_commuter_zone(school_name: str | None, district: str | None = None) -> str | None:
    """Resolve a Xi'an school (high school or junior high) to its accurate commuter zone.

    Priority:
      1. Curated explicit registry (exact normalized name, then suffix-stripped base name).
      2. School name keyword rules (dev zones & campus qualifiers beat parent districts).
      3. Provided `district` argument normalized to canonical zone label.
    """
    if school_name and isinstance(school_name, str):
        nk = _norm_key(school_name)
        if nk:
            direct = _EXACT_SCHOOL_ZONE_INDEX.get(nk)
            if direct:
                return direct
            # Strip common 初中部 suffix for junior school inputs
            if nk.endswith("初中部"):
                direct_wo = _EXACT_SCHOOL_ZONE_INDEX.get(nk[:-3])
                if direct_wo:
                    return direct_wo
        bk = _base_key(school_name)
        if bk:
            base_hit = _BASE_SCHOOL_ZONE_INDEX.get(bk)
            if base_hit:
                return base_hit
        for zone, keywords in _KEYWORD_ZONE_RULES:
            if any(kw in school_name for kw in keywords):
                return zone

    return normalize_zone_label(district)


def align_display_district(school_name: str | None, district: str | None = None) -> str | None:
    """Align parent-facing district label with accurate commuter zone when applicable."""
    zone = resolve_commuter_zone(school_name, district=district)
    if zone is not None:
        return zone
    cleaned = (district or "").strip()
    return cleaned or None


def infer_commuter_zones(
    target_school: str | None = None,
    junior_school: str | None = None,
) -> list[str]:
    """Automatically infer preferred Xi'an commuter zones from target high school & junior school.

    Deduplicates while preserving priority order (target high school zone first, then junior school).
    Only includes zones within the 11 flat Xi'an commuter zones.
    """
    inferred: list[str] = []
    for school in (target_school, junior_school):
        zone = resolve_commuter_zone(school)
        if zone and zone in XIAN_COMMUTER_ZONE_SET and zone not in inferred:
            inferred.append(zone)
    return inferred


def resolve_preferred_zones(
    explicit_zones: Iterable[str] | None = None,
    target_school: str | None = None,
    junior_school: str | None = None,
) -> tuple[list[str], list[str]]:
    """Return `(effective_preferred_zones, inferred_zones)`.

    Rules:
      1. If parent explicitly chose `explicit_zones` (valid 11 zones), use them directly.
      2. Otherwise fall back to zones inferred from `(target_school, junior_school)`.
      3. If neither yields a valid zone, return empty list (no proximity weighting).
    """
    inferred = infer_commuter_zones(target_school=target_school, junior_school=junior_school)
    explicit = sanitize_commuter_zones(explicit_zones)
    if explicit:
        return explicit, inferred
    return list(inferred), inferred


def commuter_zone_distance(zone_a: str | None, zone_b: str | None) -> int | None:
    """Return symmetric commuter distance (0..3) between two Xi'an zones, or None if unknown."""
    a = normalize_zone_label(zone_a)
    b = normalize_zone_label(zone_b)
    if not a or not b:
        return None
    if a == b:
        return 0
    row = COMMUTER_DISTANCE_MATRIX.get(a)
    if row is None or b not in row:
        return None
    return row[b]


def min_commuter_distance(school_zone: str | None, preferred_zones: Sequence[str]) -> int | None:
    """Minimum commuter distance from `school_zone` to any zone in `preferred_zones`."""
    if not school_zone or not preferred_zones:
        return None
    distances = [
        d
        for pref in preferred_zones
        if (d := commuter_zone_distance(school_zone, pref)) is not None
    ]
    return min(distances) if distances else None


def is_high_score_band(
    center_score: float | None,
    total_full_mark: float | None = 640.0,
) -> bool:
    """Return True when student's estimated center score is in the 590+ (640-scale) top band."""
    if center_score is None:
        return False
    full_mark = float(total_full_mark) if total_full_mark and total_full_mark > 0 else 640.0
    if abs(full_mark - 640.0) <= 1.0:
        return float(center_score) >= HIGH_SCORE_THRESHOLD_640
    return (float(center_score) / full_mark) >= HIGH_SCORE_RATIO_THRESHOLD


def commuter_rank_penalty(
    school_name: str,
    preferred_zones: Sequence[str],
    *,
    school_district: str | None = None,
    center_score: float | None = None,
    total_full_mark: float | None = 640.0,
) -> float:
    """Compute mild intra-tier rank-equivalent penalty for a school relative to `preferred_zones`.

    Returns 0.0 when `preferred_zones` is empty or school zone is unknown (preserving legacy behavior).
    Penalties (rank-equivalent):
      - Normal (< 590): distance 0 -> +0, 1 -> +450, 2 -> +1000, 3 -> +1600
      - High (>= 590):  distance 0 -> +0, 1 -> +225, 2 -> +500,  3 -> +800
    """
    if not preferred_zones:
        return 0.0
    school_zone = resolve_commuter_zone(school_name, district=school_district)
    dist = min_commuter_distance(school_zone, preferred_zones)
    if dist is None:
        return 0.0
    table = (
        COMMUTER_PENALTY_HIGH_SCORE
        if is_high_score_band(center_score, total_full_mark)
        else COMMUTER_PENALTY_NORMAL
    )
    clamped = max(0, min(3, int(dist)))
    return float(table[clamped])


def ordered_zone_pills(preferred_zones: Sequence[str] = (), inferred_zones: Sequence[str] = ()) -> list[str]:
    """Order the 11 flat commuter zones with active/inferred zones pinned first."""
    pinned: list[str] = []
    for z in (*sanitize_commuter_zones(preferred_zones), *sanitize_commuter_zones(inferred_zones)):
        if z not in pinned:
            pinned.append(z)
    rest = [z for z in XIAN_COMMUTER_ZONES if z not in pinned]
    return [*pinned, *rest]
