"""Xi'an 116-school standard entity disambiguation & cross-region guard (P2-3).

Loads the canonical 116-school roster from `legacy-school-details.json` via
`citywide_loader.load_citywide_school_specs` (works in both repo checkout and
cloud backend-only `/opt/nextpath-api` layouts) and adds colloquial Xi'an social
media aliases plus strict cross-province / cross-city / ambiguous rejection.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from typing import Sequence

from app.services.evidence_calibration.citywide_loader import (
    CitywideSchoolSpec,
    _clean_citywide_school_label,
    load_citywide_school_specs,
)


# Additional colloquial Xi'an social-media aliases keyed by `(school_code, campus)`.
# Carefully avoids ambiguous cross-school collisions (e.g. 西工大附中 vs 西安工大附中;
# 西电附中 vs 西电中学 vs 西科中学; 铁一中本部 vs 铁一陆港/金湾/滨河).
SOCIAL_COLLOQUIAL_ALIASES: dict[tuple[str, str], tuple[str, ...]] = {
    ("010102", "本部"): ("西工大", "瓜大附中", "西工大本部", "西工大附中本部"),
    ("010118", "本部"): ("铁一", "铁一本部", "西安铁一", "西安市铁一中"),
    ("010103", "本部"): ("西交大附中", "交附", "交大本部", "交大附中本部"),
    ("010430", "本部"): ("高新一", "高新本部", "高新一中本部"),
    ("010407", "本部"): ("陕师附", "师大附中本部", "陕师大附中本部"),
    ("010418", "长安校区"): ("陕师大长安", "师大长安", "陕师附长安"),
    ("010530", "本部"): ("西安高中",),
    ("010104", "本部"): ("西安市3中", "3中"),
    ("010301", "本部"): ("西安市1中", "1中"),
    ("010312", "本部"): ("远东一",),
    ("010316", "本部"): ("远东二",),
    ("010313", "本部"): ("庆安",),
    ("010310", "本部"): ("西安西电中学",),
    ("010408", "本部"): ("西电附",),
    ("010527", "本部"): ("西中", "省西安中学"),
    ("010119", "本部"): ("西大附",),
    ("010122", "本部"): ("建大附",),
    ("010441", "本部"): ("曲江一",),
    ("010444", "本部"): ("曲江二",),
    ("010531", "本部"): ("经开一",),
    ("010448", "本部"): ("高新二",),
    ("010440", "本部"): ("高新三",),
    ("010901", "本部"): ("长安一",),
    ("010618", "滨河"): ("铁一滨河高中", "西安铁一中滨河", "西安市铁一中滨河"),
    ("010617", "陆港"): ("铁一陆港高中", "铁一中陆港高中", "西安铁一中陆港", "西安铁一陆港"),
    ("010617", "金湾"): ("铁一金湾中学", "铁一中金湾", "西安铁一中金湾", "西安铁一金湾"),
    ("010443", "航天"): ("交大附中航天", "交大航天高中", "西安交大附中航天"),
    ("010533", "沣东"): ("高新一中沣东", "西安高新一中沣东"),
    ("010623", "陆港"): ("高新一中陆港", "西安高新一中陆港"),
    ("010624", "陆港"): ("陕师大陆港", "师大陆港高中"),
    ("010453", "实验"): ("高新一中实验", "西安高新一中实验"),
    ("010145", "分校"): ("西安市6中分校", "西安六中分校", "西安6中分校"),
    ("010219", "分校"): ("西安八十九中分校", "西安89中分校"),
    ("010548", "秦汉"): ("西咸秦汉中学",),
    ("010545", "创新港"): ("交大创新港中学",),
}

# Non-Xi'an provinces, municipalities, major cities, and other Shaanxi prefectures
# that must trigger immediate cross-region rejection when attached to a school name.
FOREIGN_REGION_PREFIXES: tuple[str, ...] = (
    # Municipalities & major outside cities
    "北京", "上海", "天津", "重庆",
    "成都", "绵阳", "德阳", "乐山", "南充", "宜宾", "泸州",
    "武汉", "宜昌", "襄阳", "荆州", "孝感",
    "南京", "苏州", "无锡", "常州", "南通", "徐州", "扬州", "镇江", "泰州", "盐城", "淮安", "连云港",
    "杭州", "宁波", "温州", "嘉兴", "绍兴", "金华", "台州", "湖州",
    "广州", "深圳", "佛山", "东莞", "珠海", "中山", "惠州", "汕头", "湛江",
    "郑州", "洛阳", "开封", "新乡", "南阳", "焦作", "许昌",
    "合肥", "芜湖", "蚌埠", "安庆", "马鞍山",
    "长沙", "株洲", "湘潭", "衡阳", "岳阳", "常德",
    "青岛", "济南", "烟台", "潍坊", "淄博", "威海", "临沂", "济宁",
    "沈阳", "大连", "鞍山", "抚顺",
    "哈尔滨", "大庆", "齐齐哈尔",
    "长春", "吉林",
    "石家庄", "唐山", "保定", "衡水", "邯郸", "秦皇岛", "廊坊",
    "太原", "大同", "运城", "临汾", "长治",
    "昆明", "大理", "曲靖",
    "贵阳", "遵义",
    "福州", "厦门", "泉州", "漳州", "莆田",
    "南昌", "九江", "赣州",
    "南宁", "桂林", "柳州",
    "海口", "三亚",
    "兰州", "天水", "酒泉",
    "银川", "西宁", "乌鲁木齐", "呼和浩特", "包头", "拉萨",
    # Non-Shaanxi provinces
    "河北", "山西", "辽宁", "吉林", "黑龙江", "江苏", "浙江", "安徽",
    "福建", "江西", "山东", "河南", "湖北", "湖南", "广东", "海南",
    "四川", "贵州", "云南", "甘肃", "青海", "内蒙古", "广西", "西藏", "宁夏", "新疆",
    # Non-Xi'an Shaanxi cities & counties
    "宝鸡", "咸阳", "渭南", "延安", "榆林", "汉中", "安康", "商洛", "铜川", "杨凌",
    "韩城", "兴平", "神木", "府谷", "靖边", "定边", "华阴", "彬州", "子长", "旬阳",
)

# Famous non-Xi'an schools whose short names do not start with a city name above.
FOREIGN_FAMOUS_SCHOOL_PATTERNS: tuple[str, ...] = (
    "人大附中", "清华附中", "北大附中", "北师大附中", "北师大实验", "首师大附中", "十一学校",
    "复旦附中", "华师大二附中", "上中", "交大附中嘉定", "华师一附中", "华中师大一附中",
    "深中", "深外", "深实", "雅礼中学", "长郡中学", "湖南师大附中", "麓山国际",
    "镇海中学", "学军中学", "杭二中", "南外", "金陵中学", "巴蜀中学", "南开中学",
    "石室中学", "树德中学", "绵中", "绵阳南山", "衡水中学", "衡水一中", "毛坦厂",
    "西北师大附中", "兰大附中", "山西大学附中", "东北育才", "东北师大附中",
    "哈三中", "哈师大附中", "江西师大附中", "福建师大附中", "华南师大附中",
    "广东实验中学", "执信中学", "广雅中学", "郑外", "郑州外国语",
    "合工大附中", "中科大附中", "山大附中", "山师附中", "川大附中",
)

# Generic numeric/short aliases that require extra care when post context mentions another city.
GENERIC_SHORT_ALIASES: frozenset[str] = frozenset({
    "一中", "1中", "二中", "2中", "三中", "3中", "六中", "6中", "八中", "8中", "十中", "10中",
    "十一中", "11中", "十九中", "19中", "二十五中", "25中", "二十六中", "26中",
    "三十中", "30中", "三十四中", "34中", "三十八中", "38中",
    "四十二中", "42中", "四十三中", "43中", "四十四中", "44中", "四十五中", "45中", "四十六中", "46中", "四十八中", "48中",
    "五十三中", "53中", "五十五中", "55中", "五十八中", "58中",
    "六十二中", "62中", "六十六中", "66中",
    "七十中", "70中", "七十一中", "71中", "七十二中", "72中", "七十五中", "75中",
    "八十二中", "82中", "八十三中", "83中", "八十五中", "85中", "八十六中", "86中", "八十九中", "89中",
    "师大附中", "交大附中", "工大附中", "外国语学校", "实验中学", "中学",
})

# Explicit ambiguous names that match multiple Xi'an campuses/schools without a qualifier.
AMBIGUOUS_XIAN_SCHOOL_NAMES: frozenset[str] = frozenset({
    "高新中学",
    "铁一分校",
    "交大附中分校",
    "高新一中分校",
    "师大附中分校",
    "港务区中学",
    "西咸中学",
    "经开中学",
    "曲江中学",
    "航天城中学",
    "远东中学",
    "铁一中010617",
})

XIAN_LOCAL_MARKERS: tuple[str, ...] = (
    "西安", "城六区", "城六", "碑林", "莲湖", "雁塔", "新城", "未央", "灞桥",
    "高新区", "曲江", "浐灞", "西咸", "沣东", "泾河", "港务区", "国际港", "陕西",
)

# Regex to capture explicit foreign-region school phrases inside free text so rule-mode
# extraction can surface and explicitly reject them rather than silently dropping them.
_FOREIGN_PREFIX_ALT = "|".join(re.escape(p) for p in sorted(FOREIGN_REGION_PREFIXES, key=len, reverse=True))
_FOREIGN_FAMOUS_ALT = "|".join(re.escape(p) for p in sorted(FOREIGN_FAMOUS_SCHOOL_PATTERNS, key=len, reverse=True))
_FOREIGN_SCHOOL_MENTION_RE = re.compile(
    rf"(?:(?:{_FOREIGN_FAMOUS_ALT})"
    rf"|(?:{_FOREIGN_PREFIX_ALT})(?:市|省|区|县)?"
    rf"(?:第?[一二三四五六七八九十百\d]+(?:中(?:学)?|高(?:中)?)|实验中学|外国语(?:学校|中学)|高级中学|中学|附中))"
)
_FOREIGN_HUANGGANG_RE = re.compile(r"(?:湖北)?黄冈(?:市)?(?:中学|高中|一中)")


@dataclass(frozen=True)
class SchoolResolutionResult:
    """Result of resolving a raw school mention against Xi'an's 116-school roster."""

    matched: bool
    raw_name: str
    spec: CitywideSchoolSpec | None = None
    matched_alias: str | None = None
    rejection_reason: str | None = None
    rejection_detail: str | None = None


@dataclass(frozen=True)
class SchoolMentionSpan:
    """A school mention located inside free-form social text."""

    start: int
    end: int
    raw_text: str
    resolution: SchoolResolutionResult


class XianSchoolResolver:
    """Strict 116-school Xi'an entity disambiguator with cross-region & ambiguity guards."""

    def __init__(self, specs: Sequence[CitywideSchoolSpec]) -> None:
        self.specs: tuple[CitywideSchoolSpec, ...] = tuple(specs)
        self.by_school_id: dict[str, CitywideSchoolSpec] = {s.school_id: s for s in self.specs}
        self.by_code_campus: dict[tuple[str, str], CitywideSchoolSpec] = {
            (s.school_code, s.campus): s for s in self.specs
        }

        code_groups: dict[str, list[CitywideSchoolSpec]] = {}
        for spec in self.specs:
            code_groups.setdefault(spec.school_code, []).append(spec)
        self.unique_by_code: dict[str, CitywideSchoolSpec] = {
            code: group[0] for code, group in code_groups.items() if len(group) == 1
        }
        self.shared_codes: frozenset[str] = frozenset(
            code for code, group in code_groups.items() if len(group) > 1
        )

        # Build collision-checked alias map across all 116 schools.
        alias_candidates: dict[str, list[CitywideSchoolSpec]] = {}

        def _register(alias_text: str, spec: CitywideSchoolSpec) -> None:
            cleaned = _clean_citywide_school_label(alias_text)
            if not cleaned:
                return
            bucket = alias_candidates.setdefault(cleaned, [])
            if spec not in bucket:
                bucket.append(spec)

        for spec in self.specs:
            _register(spec.school_name, spec)
            for alias in spec.aliases:
                _register(alias, spec)
            for extra in SOCIAL_COLLOQUIAL_ALIASES.get((spec.school_code, spec.campus), ()):
                _register(extra, spec)

        # Preserve explicit disambiguation priority when pilot/legacy already assigns an alias.
        # Only register truly unambiguous aliases into `alias_index`; track ambiguous ones separately.
        self.alias_index: dict[str, CitywideSchoolSpec] = {}
        self.ambiguous_aliases: dict[str, tuple[CitywideSchoolSpec, ...]] = {}
        for alias, group in alias_candidates.items():
            if len(group) == 1:
                self.alias_index[alias] = group[0]
            else:
                self.ambiguous_aliases[alias] = tuple(group)

        # Precompile longest-first regex for scanning free-form social media text.
        # Exclude single-char or overly short ambiguous tokens from free-text regex scanning.
        scan_aliases = [
            alias
            for alias in self.alias_index
            if len(alias) >= 2 and alias not in {"黄冈", "博爱", "泾华", "大明宫"}
        ]
        scan_aliases.sort(key=len, reverse=True)
        self._scan_alias_re = re.compile(
            "|".join(re.escape(alias) for alias in scan_aliases)
        )

    @staticmethod
    def _contains_foreign_region(text: str) -> str | None:
        if not text:
            return None
        # Special guard: 黄冈中学 is Hubei unless explicitly qualified with Xi'an/Xixian/Jinghe.
        if "黄冈" in text and not any(tok in text for tok in ("泾河", "西咸", "西安")):
            return "黄冈(非西安)"
        for famous in FOREIGN_FAMOUS_SCHOOL_PATTERNS:
            if famous in text:
                return famous
        for prefix in FOREIGN_REGION_PREFIXES:
            if prefix in text:
                # Allow "陕西省西安中学" or "西安市长安区" (not in FOREIGN_REGION_PREFIXES anyway).
                return prefix
        return None

    def resolve(
        self,
        raw_name: str | None,
        *,
        school_code: str | None = None,
        campus: str | None = None,
        context_text: str | None = None,
    ) -> SchoolResolutionResult:
        raw_display = (raw_name or "").strip()
        cleaned_code = (school_code or "").strip()
        cleaned_campus = (campus or "").strip()

        # 1. Explicit foreign-region / cross-province school name rejection (never guess!).
        if raw_display:
            foreign_hit = self._contains_foreign_region(raw_display)
            if foreign_hit is not None:
                return SchoolResolutionResult(
                    matched=False,
                    raw_name=raw_display,
                    rejection_reason="cross_region_school_rejected",
                    rejection_detail=f"检测到非西安城六区地名/跨省校名特征「{foreign_hit}」，已拦截拒收。",
                )

        # 2. Code-based resolution (collision-safe for shared code `010617`).
        if cleaned_code:
            if cleaned_campus:
                hit = self.by_code_campus.get((cleaned_code, cleaned_campus))
                if hit is not None:
                    return SchoolResolutionResult(
                        matched=True,
                        raw_name=raw_display or hit.school_name,
                        spec=hit,
                        matched_alias=f"{cleaned_code}:{cleaned_campus}",
                    )
            if cleaned_code in self.unique_by_code:
                hit = self.unique_by_code[cleaned_code]
                return SchoolResolutionResult(
                    matched=True,
                    raw_name=raw_display or hit.school_name,
                    spec=hit,
                    matched_alias=cleaned_code,
                )
            if cleaned_code in self.shared_codes and not raw_display:
                return SchoolResolutionResult(
                    matched=False,
                    raw_name=cleaned_code,
                    rejection_reason="ambiguous_school_rejected",
                    rejection_detail=f"招生代码 {cleaned_code} 对应多所学校，缺少校区或校名无法唯一消歧。",
                )

        # 3. Clean label & check explicit ambiguity.
        cleaned_name = _clean_citywide_school_label(raw_display)
        if not cleaned_name:
            return SchoolResolutionResult(
                matched=False,
                raw_name=raw_display,
                rejection_reason="rejected_incomplete",
                rejection_detail="缺少有效学校名称。",
            )

        if cleaned_name in AMBIGUOUS_XIAN_SCHOOL_NAMES or cleaned_name in self.ambiguous_aliases:
            return SchoolResolutionResult(
                matched=False,
                raw_name=raw_display,
                rejection_reason="ambiguous_school_rejected",
                rejection_detail=f"校名「{raw_display}」存在多校/多校区歧义，无法唯一映射西安 116 校。",
            )

        # 4. Context-level cross-region guard for generic short names like "一中"/"三中"/"交大附中".
        if context_text and cleaned_name in GENERIC_SHORT_ALIASES:
            ctx_foreign = self._contains_foreign_region(context_text)
            has_xian_marker = any(marker in context_text for marker in XIAN_LOCAL_MARKERS)
            if ctx_foreign is not None and not has_xian_marker:
                return SchoolResolutionResult(
                    matched=False,
                    raw_name=raw_display,
                    rejection_reason="cross_region_school_rejected",
                    rejection_detail=(
                        f"正文包含外地标识「{ctx_foreign}」且无西安本地语境，"
                        f"通用简称「{raw_display}」疑似跨省重名校，已拦截拒收。"
                    ),
                )

        # 5. Exact alias lookup.
        hit = self.alias_index.get(cleaned_name)
        if hit is not None:
            # Guard shared-code campus mismatch if caller explicitly supplied campus.
            if cleaned_campus and hit.campus and cleaned_campus != hit.campus:
                campus_hit = self.by_code_campus.get((hit.school_code, cleaned_campus))
                if campus_hit is not None:
                    hit = campus_hit
            return SchoolResolutionResult(
                matched=True,
                raw_name=raw_display,
                spec=hit,
                matched_alias=cleaned_name,
            )

        # 6. Strip harmless Xi'an prefix ("西安市"/"西安"/"陕西省") and retry exact alias lookup.
        stripped = re.sub(r"^(?:陕西省|西安市|西安)", "", cleaned_name)
        if stripped and stripped != cleaned_name:
            hit = self.alias_index.get(stripped)
            if hit is not None:
                return SchoolResolutionResult(
                    matched=True,
                    raw_name=raw_display,
                    spec=hit,
                    matched_alias=stripped,
                )

        return SchoolResolutionResult(
            matched=False,
            raw_name=raw_display,
            rejection_reason="unresolved_school",
            rejection_detail=f"校名「{raw_display}」未在西安 116 校标准名录中唯一匹配，已拒收。",
        )

    def scan_mentions(self, text: str) -> list[SchoolMentionSpan]:
        """Locate non-overlapping Xi'an 116-school and cross-region school mentions in text."""
        if not text:
            return []

        raw_spans: list[tuple[int, int, str, SchoolResolutionResult]] = []

        # 1. Scan explicit foreign-region school mentions FIRST so phrases like "北京一中"
        #    are captured as cross-region rejections instead of matching "一中"!
        for match in _FOREIGN_SCHOOL_MENTION_RE.finditer(text):
            phrase = match.group(0)
            res = self.resolve(phrase, context_text=text)
            if not res.matched:
                raw_spans.append((match.start(), match.end(), phrase, res))

        for match in _FOREIGN_HUANGGANG_RE.finditer(text):
            phrase = match.group(0)
            # Only treat as foreign when not immediately followed/preceded by 泾河/西咸
            window = text[max(0, match.start() - 6) : min(len(text), match.end() + 6)]
            if not any(tok in window for tok in ("泾河", "西咸", "西安")):
                res = self.resolve(phrase, context_text=text)
                if not res.matched:
                    raw_spans.append((match.start(), match.end(), phrase, res))

        # 2. Scan Xi'an 116-school aliases (longest match first).
        for match in self._scan_alias_re.finditer(text):
            start, end = match.start(), match.end()
            phrase = match.group(0)

            # Guard against substring collisions inside longer words:
            # e.g., avoid matching "一中" inside "高新一中", "铁一中", "远东一中", "第一中学", "十一中",
            # or matching "3中" inside "83中" / "43中" / "53中" / "2023中".
            prev_char = text[start - 1] if start > 0 else ""
            next_char = text[end] if end < len(text) else ""
            if phrase[0].isdigit() and prev_char.isdigit():
                continue
            if phrase in {"一中", "二中", "三中", "六中", "八中", "十中"} and prev_char in (
                "第", "十", "一", "二", "三", "四", "五", "六", "七", "八", "九",
                "高", "新", "铁", "东", "安", "江", "开", "湖", "城", "航", "灞", "河", "庆",
            ):
                continue
            if phrase == "三中" and prev_char == "十":
                continue
            if phrase == "西中" and next_char in ("考", "学", "心", "部", "医"):
                continue
            if phrase == "铁一" and next_char in ("中", "滨", "陆", "金"):
                continue
            if phrase == "高新一" and next_char == "中":
                continue
            if phrase == "西工大" and next_char in ("附", "本"):
                continue

            # Check if immediately preceded by a foreign city/province token (e.g. "上海交大附中", "成都三中")
            prefix_window = text[max(0, start - 6) : start]
            foreign_prefix = self._contains_foreign_region(prefix_window)
            if foreign_prefix is not None and prefix_window.endswith(foreign_prefix):
                full_start = start - len(foreign_prefix)
                full_phrase = text[full_start:end]
                res = self.resolve(full_phrase, context_text=text)
                raw_spans.append((full_start, end, full_phrase, res))
                continue

            res = self.resolve(phrase, context_text=text)
            raw_spans.append((start, end, phrase, res))

        # 3. Resolve overlapping spans: prefer earlier start, then longer span, then foreign rejection.
        raw_spans.sort(key=lambda item: (item[0], -(item[1] - item[0]), 0 if not item[3].matched else 1))
        selected: list[SchoolMentionSpan] = []
        last_end = -1
        for start, end, phrase, res in raw_spans:
            if start < last_end:
                continue
            selected.append(SchoolMentionSpan(start=start, end=end, raw_text=phrase, resolution=res))
            last_end = end

        return selected


@lru_cache(maxsize=4)
def get_xian_school_resolver(repo_root: str | None = None) -> XianSchoolResolver:
    """Cached factory for the canonical 116-school Xi'an entity resolver."""
    root = Path(repo_root).expanduser().resolve() if repo_root else None
    specs = load_citywide_school_specs(root)
    return XianSchoolResolver(specs)
