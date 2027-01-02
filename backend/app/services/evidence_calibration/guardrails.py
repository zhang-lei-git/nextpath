"""Confidence grading display rules, four-element caliber tags, and parent safety guardrails (P1-3).

Decoupled adapter layer over P1-1 `calibrated_admission_fact` records.
Strictly preserves legacy `DataFact.confidence` (`official/verified/observation`)
and `Forecast.confidence` (`low/medium/high`) enums while adding incremental
optional confidence-grade and safety-guardrail fields for schools, recommendations,
and single-exam reports.
"""

from __future__ import annotations

from typing import Any, Iterable, Literal, Mapping

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evidence_models import CalibratedAdmissionFact
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    ConfidenceGrade,
    ConflictStatus,
    EffectiveStatus,
    MetricType,
)
from app.services.commuter_zone import align_display_district, resolve_commuter_zone
from app.services.scoring_scheme import scoring_scheme_for_region

DisplayValueMode = Literal[
    "exact",
    "narrow_interval",
    "interval_only",
    "hidden_unverified",
    "uncalibrated",
]

GuardrailAudience = Literal["ops", "parent"]

# Ops / governance portal (/ops/) retains full engineering & calibration terminology.
CONFIDENCE_GRADE_LABELS: dict[str, str] = {
    ConfidenceGrade.A_OFFICIAL.value: "官方发布",
    ConfidenceGrade.B_HIGH.value: "多源交叉验证",
    ConfidenceGrade.C_MEDIUM.value: "参考区间（存在波动）",
    ConfidenceGrade.D_LOW_LEAD.value: "线索待验证",
}

UNCALIBRATED_CONFIDENCE_LABEL = "暂无已校准事实"

# Parent-facing mini-program & report copy: plain, calm Chinese with zero internal jargon.
PARENT_CONFIDENCE_GRADE_LABELS: dict[str, str] = {
    ConfidenceGrade.A_OFFICIAL.value: "官方公布",
    ConfidenceGrade.B_HIGH.value: "多方核对",
    ConfidenceGrade.C_MEDIUM.value: "区间参考",
    ConfidenceGrade.D_LOW_LEAD.value: "暂缺公开参考",
}

PARENT_UNCALIBRATED_LABEL = "历史资料参考"

DISPLAY_VALUE_MODES: dict[str, DisplayValueMode] = {
    ConfidenceGrade.A_OFFICIAL.value: "exact",
    ConfidenceGrade.B_HIGH.value: "narrow_interval",
    ConfidenceGrade.C_MEDIUM.value: "interval_only",
    ConfidenceGrade.D_LOW_LEAD.value: "hidden_unverified",
}

D_GRADE_EXCLUSION_NOTICE = "有效独立样本不足，暂未纳入录取匹配计算，请勿据此安排保底志愿"
PARENT_D_GRADE_NOTICE = "暂缺近年公开分数参考"
PROVISIONAL_SAFETY_LABEL = "参考备选·建议核实当年招生要求"

ALLOWED_ACTIVE_C_MEDIUM_CONFLICTS = frozenset(
    {
        ConflictStatus.CONSISTENT.value,
        ConflictStatus.MINOR_SPREAD.value,
    }
)

PROHIBITED_PROMISE_TERMS: tuple[str, ...] = (
    "稳录",
    "必录",
    "100%录取",
    "100% 录取",
    "百分之百录取",
    "保上",
    "内部准确线",
    "包录",
    "必上",
    "一定录取",
    "铁定录取",
)

PARENT_PROHIBITED_JARGON_TERMS: tuple[str, ...] = (
    "A_official",
    "B_high",
    "C_medium",
    "D_low_lead",
    "A ·",
    "B ·",
    "C ·",
    "D ·",
    "校准区间",
    "真实校准区间",
    "已校准事实",
    "校准参考位次",
    "防呆",
    "保底护栏",
    "护栏提醒",
    "保底锚点",
    "多源交叉验证",
    "多源收敛区间",
    "N_eff",
    "有效独立样本",
    "独立平台",
    "线索待验证",
    "待验证线索",
    "高确定性保底门槛",
    "严防滑档",
    "已拦截",
)

_STATUS_PRIORITY = {
    EffectiveStatus.ACTIVE.value: 0,
    EffectiveStatus.DOWNGRADED.value: 1,
    EffectiveStatus.FROZEN_ANOMALY.value: 2,
    EffectiveStatus.SUPERSEDED.value: 3,
}

_ADMISSION_TYPE_PRIORITY = {
    AdmissionType.GENERAL.value: 0,
    AdmissionType.DIRECTED_TO_GENERAL.value: 1,
    AdmissionType.DIRECTED.value: 2,
    AdmissionType.SUPPLEMENTARY.value: 3,
}

_METRIC_TYPE_PRIORITY = {
    MetricType.CUTOFF_SCORE.value: 0,
    MetricType.CUTOFF_RANK.value: 1,
}


class CaliberTags(BaseModel):
    """Four-element premise tags rendered alongside every school/recommendation/report card."""

    reference_year: int | None = None
    year_label: str
    admission_type: str
    score_full_mark: float | None = None
    full_mark_label: str
    confidence_grade: str | None = None
    confidence_label: str
    tags: list[str] = Field(default_factory=list)


class EvidenceDisclosure(BaseModel):
    """Structured provenance & sample disclosure tailored to A/B/C/D grades."""

    grade: str | None = None
    label: str
    publisher: str | None = None
    reference_year: int | None = None
    admission_type: str | None = None
    score_full_mark: float | None = None
    independent_platform_count: int | None = None
    effective_independent_samples: float | None = None
    raw_post_count: int | None = None
    conflict_status: str | None = None
    summary: str


class SchoolGuardrailView(BaseModel):
    """Normalized parent-facing display & guardrail payload for a single school fact."""

    school_name: str
    school_code: str | None = None
    campus: str | None = None
    district: str | None = None
    commuter_zone: str | None = None
    school_nature: str | None = None
    reference_rank: int | None = None
    calibrated: bool = False
    fact_id: str | None = None
    calibrated_at: str | None = None
    effective_status: str | None = None
    batch: str | None = None
    reference_year: int | None = None
    admission_type: str | None = None
    score_full_mark: float | None = None

    confidence_grade: str | None = None
    confidence_label: str
    display_value_mode: DisplayValueMode
    display_score_text: str | None = None
    display_rank_text: str | None = None
    display_point_estimate: float | None = None
    display_interval: tuple[float, float] | None = None
    display_rank_range: tuple[int, int] | None = None

    caliber_tags: CaliberTags
    can_enter_prediction_model: bool = True
    ranking_excluded: bool = False
    safety_anchor_eligible: bool = False
    safety_guardrail_warning: str | None = None
    evidence_disclosure: EvidenceDisclosure


def _format_number(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    rounded = round(float(value), 1)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:g}"


def _format_full_mark_label(
    full_mark: float | None,
    *,
    audience: GuardrailAudience = "ops",
) -> str:
    if full_mark is None or full_mark <= 0:
        return "满分待确认" if audience == "parent" else "满分制待核实"
    return f"{_format_number(full_mark)}分制"


def _format_admission_type(
    admission_type: str | None,
    *,
    audience: GuardrailAudience = "ops",
) -> str:
    cleaned = (admission_type or "").strip()
    if not cleaned or cleaned in ("未知", "历史参考", "历史录取参考"):
        return "录取参考" if audience == "parent" else "路径待核实"
    if cleaned == "统招参考":
        return "统招"
    return cleaned


def resolve_full_mark_for_year(
    reference_year: int | None,
    region: str | None = None,
    *,
    explicit_full_mark: float | None = None,
) -> float | None:
    """Resolve the scoring full mark consistent with `reference_year` (e.g. Xi'an 2025->820, 2026+->640)."""
    if reference_year is not None:
        normalized_region = "西安城六区" if region in (None, "", "西安", "西安城六区") else region
        scheme = scoring_scheme_for_region(normalized_region, reference_year)
        if scheme is not None:
            return float(scheme.total_full_mark)
    if explicit_full_mark is not None and explicit_full_mark > 0:
        return float(explicit_full_mark)
    return None


def _format_rank_range_text(low: int | None, high: int | None) -> str | None:
    if low is None and high is None:
        return None
    if low is not None and high is not None:
        lo, hi = (low, high) if low <= high else (high, low)
        if lo == hi:
            return f"第 {lo:,} 名"
        return f"第 {lo:,}–{hi:,} 名"
    val = low if low is not None else high
    return f"第 {val:,} 名" if val is not None else None


def _build_caliber_tags(
    *,
    reference_year: int | None,
    admission_type: str | None,
    score_full_mark: float | None,
    confidence_grade: str | None,
    confidence_label: str,
    audience: GuardrailAudience = "ops",
) -> CaliberTags:
    year_label = f"{reference_year}年" if reference_year else ("近年" if audience == "parent" else "年份待核实")
    path_label = _format_admission_type(admission_type, audience=audience)
    full_mark_label = _format_full_mark_label(score_full_mark, audience=audience)
    return CaliberTags(
        reference_year=reference_year,
        year_label=year_label,
        admission_type=path_label,
        score_full_mark=score_full_mark,
        full_mark_label=full_mark_label,
        confidence_grade=confidence_grade,
        confidence_label=confidence_label,
        tags=[year_label, path_label, full_mark_label, confidence_label],
    )


def build_safety_warning(
    *,
    school_name: str,
    confidence_grade: str | None,
    safety_anchor_eligible: bool,
    context: Literal["safe_tier", "target", "school_detail"] = "school_detail",
    audience: GuardrailAudience = "ops",
) -> str | None:
    """Return a safety notice whenever a school cannot serve as a high-certainty safe anchor."""
    if safety_anchor_eligible:
        return None
    if audience == "parent":
        if confidence_grade == ConfidenceGrade.D_LOW_LEAD.value:
            return f"{school_name}近年公开分数参考较少，正式填报建议再多备一所历史位次更稳的学校。"
        if confidence_grade == ConfidenceGrade.C_MEDIUM.value:
            return f"{school_name}近年分数参考存在一定波动，正式填报建议再多备一所历史位次更稳的学校。"
        if confidence_grade in (ConfidenceGrade.A_OFFICIAL.value, ConfidenceGrade.B_HIGH.value):
            return f"{school_name}近年录取信息有待进一步确认，正式填报建议再多备一所历史位次更稳的学校。"
        return f"{school_name}近年公开分数参考较少，正式填报建议再多备一所历史位次更稳的学校。"

    if confidence_grade == ConfidenceGrade.D_LOW_LEAD.value:
        return (
            f"{school_name}当前为「线索待验证」，{D_GRADE_EXCLUSION_NOTICE}；"
            "建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。"
        )
    if confidence_grade == ConfidenceGrade.C_MEDIUM.value:
        if context == "safe_tier":
            return (
                f"{school_name}当前为「参考区间（存在波动）」，未达到高确定性保底门槛，已拦截作为保底锚点；"
                "请以学校招办核实为准，并建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。"
            )
        return (
            f"{school_name}当前为「参考区间（存在波动）」，存在波动风险且未达到高确定性保底门槛，不得作为保底锚点；"
            "请以学校招办核实为准，并建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。"
        )
    if confidence_grade in (ConfidenceGrade.A_OFFICIAL.value, ConfidenceGrade.B_HIGH.value):
        return (
            f"{school_name}当前校准记录存在降级或冲突状态，暂不满足高确定性保底门槛；"
            "建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。"
        )
    if context == "safe_tier":
        return (
            f"{school_name}暂无已校准的官方或高置信度录取事实，未达到高确定性保底门槛，已拦截作为保底锚点；"
            "建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。"
        )
    return (
        f"{school_name}暂无已校准的官方或高置信度录取事实，未达到高确定性保底门槛；"
        "请勿将其单独作为保底校，建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。"
    )


def _resolve_school_metadata(
    school_name: str,
    *,
    fact: CalibratedAdmissionFact | None = None,
    region: str | None = None,
    school_meta: Mapping[str, Any] | None = None,
) -> tuple[str | None, str | None, str | None, int | None]:
    meta = school_meta or {}
    district = meta.get("district") or (fact.district if fact is not None else None)
    school_nature = meta.get("school_nature") or meta.get("ownership")
    if not school_nature and fact is not None:
        conds = fact.applicability_conditions_json or {}
        school_nature = conds.get("ownership") or conds.get("school_nature")
    is_xian = region in (None, "", "西安", "西安城六区")
    if (not district or not school_nature) and is_xian:
        try:
            from app.services.school_reference import legacy_school
            legacy = legacy_school(school_name)
            if legacy:
                if not district:
                    district = legacy.get("district")
                if not school_nature:
                    school_nature = (legacy.get("plan") or {}).get("source")
        except Exception:
            pass
    commuter_zone: str | None = None
    if is_xian:
        commuter_zone = meta.get("commuter_zone") or resolve_commuter_zone(school_name, district=district)
        aligned_district = align_display_district(school_name, district=district)
        if aligned_district:
            district = aligned_district
    raw_rank = meta.get("reference_rank")
    reference_rank: int | None = int(raw_rank) if isinstance(raw_rank, (int, float)) and not isinstance(raw_rank, bool) and raw_rank > 0 else None
    return (
        str(district).strip() or None if district else None,
        str(commuter_zone).strip() or None if commuter_zone else None,
        str(school_nature).strip() or None if school_nature else None,
        reference_rank,
    )


def build_school_guardrail(
    fact: CalibratedAdmissionFact | None,
    *,
    school_name: str,
    school_code: str | None = None,
    campus: str | None = None,
    region: str | None = None,
    fallback_year: int | None = None,
    fallback_admission_type: str | None = None,
    fallback_full_mark: float | None = None,
    school_meta: Mapping[str, Any] | None = None,
    context: Literal["safe_tier", "target", "school_detail"] = "school_detail",
    audience: GuardrailAudience = "ops",
) -> SchoolGuardrailView:
    """Convert an optional `CalibratedAdmissionFact` into an ops or parent-facing guardrail view."""
    is_parent = audience == "parent"
    labels_map = PARENT_CONFIDENCE_GRADE_LABELS if is_parent else CONFIDENCE_GRADE_LABELS
    uncalibrated_label = PARENT_UNCALIBRATED_LABEL if is_parent else UNCALIBRATED_CONFIDENCE_LABEL
    meta_district, meta_commuter_zone, meta_nature, meta_ref_rank = _resolve_school_metadata(
        school_name,
        fact=fact,
        region=region,
        school_meta=school_meta,
    )

    if fact is None:
        resolved_full_mark = resolve_full_mark_for_year(
            fallback_year,
            region,
            explicit_full_mark=fallback_full_mark,
        )
        caliber = _build_caliber_tags(
            reference_year=fallback_year,
            admission_type=fallback_admission_type,
            score_full_mark=resolved_full_mark,
            confidence_grade=None,
            confidence_label=uncalibrated_label,
            audience=audience,
        )
        warning = build_safety_warning(
            school_name=school_name,
            confidence_grade=None,
            safety_anchor_eligible=False,
            context=context,
            audience=audience,
        )
        uncal_summary = (
            f"{caliber.year_label}{caliber.admission_type} · {caliber.full_mark_label} · "
            "依据往年公开资料整理，正式填报建议以学校招办当年公布为准。"
            if is_parent
            else "暂无已校准事实记录，当前仅基于历史公开资料参考，请以学校招办当年公告为准。"
        )
        disclosure = EvidenceDisclosure(
            grade=None,
            label=uncalibrated_label,
            reference_year=fallback_year,
            admission_type=caliber.admission_type,
            score_full_mark=resolved_full_mark,
            summary=uncal_summary,
        )
        return SchoolGuardrailView(
            school_name=school_name,
            school_code=school_code,
            campus=campus,
            district=meta_district,
            commuter_zone=meta_commuter_zone,
            school_nature=meta_nature,
            reference_rank=meta_ref_rank,
            calibrated=False,
            reference_year=fallback_year,
            admission_type=caliber.admission_type,
            score_full_mark=resolved_full_mark,
            confidence_grade=None,
            confidence_label=uncalibrated_label,
            display_value_mode="uncalibrated",
            caliber_tags=caliber,
            can_enter_prediction_model=True,
            ranking_excluded=False,
            safety_anchor_eligible=False,
            safety_guardrail_warning=warning,
            evidence_disclosure=disclosure,
        )

    effective_status = fact.effective_status or EffectiveStatus.ACTIVE.value
    grade = fact.confidence_grade or ConfidenceGrade.D_LOW_LEAD.value
    non_live_status = effective_status in (
        EffectiveStatus.FROZEN_ANOMALY.value,
        EffectiveStatus.SUPERSEDED.value,
    )
    if non_live_status:
        grade = ConfidenceGrade.D_LOW_LEAD.value

    label = labels_map.get(grade, labels_map[ConfidenceGrade.D_LOW_LEAD.value])
    mode: DisplayValueMode = DISPLAY_VALUE_MODES.get(grade, "hidden_unverified")

    can_enter = bool(
        fact.can_enter_prediction_model
        and grade != ConfidenceGrade.D_LOW_LEAD.value
        and not non_live_status
    )
    ranking_excluded = not can_enter
    safety_eligible = bool(
        fact.can_serve_as_safety_anchor
        and can_enter
        and grade in (ConfidenceGrade.A_OFFICIAL.value, ConfidenceGrade.B_HIGH.value)
        and not non_live_status
    )

    conditions = dict(fact.applicability_conditions_json or {})
    default_publisher = "教育考试院或学校官方" if is_parent else "教育考试院/学校官方发布"
    publisher = (
        conditions.get("publisher")
        or conditions.get("official_publisher")
        or conditions.get("source_org")
        or (default_publisher if grade == ConfidenceGrade.A_OFFICIAL.value else None)
    )
    admission_type_str = fact.admission_type or fallback_admission_type or AdmissionType.GENERAL.value
    score_full_mark = (
        fact.score_full_mark
        if fact.score_full_mark is not None
        else resolve_full_mark_for_year(
            fact.reference_year,
            fact.admission_unit or fact.city or region,
            explicit_full_mark=fallback_full_mark,
        )
    )
    caliber = _build_caliber_tags(
        reference_year=fact.reference_year,
        admission_type=admission_type_str,
        score_full_mark=score_full_mark,
        confidence_grade=grade,
        confidence_label=label,
        audience=audience,
    )

    display_point: float | None = None
    display_interval: tuple[float, float] | None = None
    display_score_text: str | None = None
    display_rank_range: tuple[int, int] | None = None
    display_rank_text: str | None = None

    raw_low = fact.interval_low
    raw_high = fact.interval_high
    if raw_low is not None and raw_high is not None:
        interval_pair: tuple[float, float] | None = (
            min(float(raw_low), float(raw_high)),
            max(float(raw_low), float(raw_high)),
        )
    elif fact.point_estimate is not None:
        interval_pair = (float(fact.point_estimate), float(fact.point_estimate))
    else:
        interval_pair = None

    rank_pair: tuple[int, int] | None = None
    if fact.rank_interval_low is not None and fact.rank_interval_high is not None:
        rank_pair = (
            min(int(fact.rank_interval_low), int(fact.rank_interval_high)),
            max(int(fact.rank_interval_low), int(fact.rank_interval_high)),
        )
    elif fact.rank_interval_low is not None:
        rank_pair = (int(fact.rank_interval_low), int(fact.rank_interval_low))
    elif fact.rank_interval_high is not None:
        rank_pair = (int(fact.rank_interval_high), int(fact.rank_interval_high))

    if grade == ConfidenceGrade.A_OFFICIAL.value:
        display_point = float(fact.point_estimate) if fact.point_estimate is not None else (
            interval_pair[0] if interval_pair and interval_pair[0] == interval_pair[1] else None
        )
        display_interval = interval_pair
        if display_point is not None:
            display_score_text = f"{_format_number(display_point)} 分"
        elif display_interval is not None:
            lo, hi = display_interval
            lo_str, hi_str = _format_number(lo), _format_number(hi)
            display_score_text = f"{lo_str} 分" if (lo == hi or lo_str == hi_str) else f"{lo_str}–{hi_str} 分"
        display_rank_range = rank_pair
        display_rank_text = _format_rank_range_text(rank_pair[0], rank_pair[1]) if rank_pair else None
        if is_parent:
            disclosure_summary = (
                f"{caliber.year_label}{caliber.admission_type} · {caliber.full_mark_label} · "
                f"数据来自{publisher}公布，仅供志愿参考，以当年招生政策为准。"
            )
        else:
            disclosure_summary = (
                f"官方发布（{publisher} · {caliber.year_label} · {caliber.admission_type} · {caliber.full_mark_label}），"
                "可展示精确分数与官方位次参考。"
            )
    elif grade == ConfidenceGrade.B_HIGH.value:
        display_point = None
        display_interval = interval_pair
        if display_interval is not None:
            lo, hi = display_interval
            lo_str, hi_str = _format_number(lo), _format_number(hi)
            if lo == hi or lo_str == hi_str:
                display_score_text = (
                    f"{lo_str} 分"
                    if is_parent
                    else f"{lo_str} 分（多源收敛区间）"
                )
            else:
                display_score_text = f"{lo_str}–{hi_str} 分"
        display_rank_range = rank_pair
        display_rank_text = _format_rank_range_text(rank_pair[0], rank_pair[1]) if rank_pair else None
        if is_parent:
            disclosure_summary = (
                f"{caliber.year_label}{caliber.admission_type} · {caliber.full_mark_label} · "
                "数据来自多方公开信息整理，可供参考，建议以学校招办公布为准。"
            )
        else:
            neff = round(float(fact.effective_independent_samples or 0.0), 1)
            platforms = int(fact.independent_platform_count or 0)
            disclosure_summary = (
                f"多源交叉验证（{platforms} 个独立平台，有效独立样本量 N_eff={_format_number(neff)}），"
                f"收敛窄区间基于 {caliber.year_label} {caliber.admission_type}（{caliber.full_mark_label}）统计。"
            )
    elif grade == ConfidenceGrade.C_MEDIUM.value:
        # Strict C-grade rule: interval ONLY, never expose single-point exact line.
        display_point = None
        display_interval = interval_pair
        if display_interval is not None:
            lo, hi = display_interval
            lo_str, hi_str = _format_number(lo), _format_number(hi)
            if lo == hi or lo_str == hi_str:
                # Avoid presenting a single-point cutoff line for C_medium.
                lo_adj, hi_adj = round(max(0.0, lo - 1.0), 1), round(hi + 1.0, 1)
                display_interval = (lo_adj, hi_adj)
                display_score_text = (
                    f"{_format_number(lo_adj)}–{_format_number(hi_adj)} 分"
                    if is_parent
                    else f"{_format_number(lo_adj)}–{_format_number(hi_adj)} 分（区间参考）"
                )
            else:
                display_score_text = (
                    f"{lo_str}–{hi_str} 分"
                    if is_parent
                    else f"{lo_str}–{hi_str} 分（区间参考）"
                )
        # Strict C-grade rule: interval ONLY for both score and rank (never expose single-point exact rank).
        if rank_pair is not None and rank_pair[0] < rank_pair[1]:
            display_rank_range = rank_pair
            display_rank_text = _format_rank_range_text(rank_pair[0], rank_pair[1])
        else:
            display_rank_range = None
            display_rank_text = None
        if is_parent:
            disclosure_summary = (
                f"{caliber.year_label}{caliber.admission_type} · {caliber.full_mark_label} · "
                "数据来自多方整理，存在一定波动，建议以学校招办公布为准。"
            )
        else:
            neff = round(float(fact.effective_independent_samples or 0.0), 1)
            platforms = int(fact.independent_platform_count or 0)
            disclosure_summary = (
                f"参考区间（存在波动）（{platforms} 个独立平台，有效独立样本量 N_eff={_format_number(neff)}）："
                "仅展示参考区间、不提供单点精确线，存在波动风险，请以学校招办核实为准。"
            )
    else:
        # Strict D-grade rule: hide definite line, forbid entering recommendation ranking.
        display_point = None
        display_interval = None
        display_score_text = None
        display_rank_range = None
        display_rank_text = None
        disclosure_summary = (
            f"{PARENT_D_GRADE_NOTICE}，建议以学校招办当年公布为准。"
            if is_parent
            else f"{D_GRADE_EXCLUSION_NOTICE}。"
        )

    warning = build_safety_warning(
        school_name=school_name,
        confidence_grade=grade,
        safety_anchor_eligible=safety_eligible,
        context=context,
        audience=audience,
    )
    disclosure = EvidenceDisclosure(
        grade=grade,
        label=label,
        publisher=publisher if grade == ConfidenceGrade.A_OFFICIAL.value else None,
        reference_year=fact.reference_year,
        admission_type=caliber.admission_type,
        score_full_mark=score_full_mark,
        independent_platform_count=int(fact.independent_platform_count or 0),
        effective_independent_samples=round(float(fact.effective_independent_samples or 0.0), 2),
        raw_post_count=int(fact.raw_post_count or 0),
        conflict_status=fact.conflict_status,
        summary=disclosure_summary,
    )
    resolved_ref_rank: int | None = None
    if not ranking_excluded:
        if meta_ref_rank is not None:
            resolved_ref_rank = meta_ref_rank
        elif display_rank_range is not None:
            resolved_ref_rank = round((display_rank_range[0] + display_rank_range[1]) / 2)
        elif rank_pair is not None and grade != ConfidenceGrade.C_MEDIUM.value:
            resolved_ref_rank = round((rank_pair[0] + rank_pair[1]) / 2)

    return SchoolGuardrailView(
        school_name=school_name,
        school_code=fact.school_code or school_code,
        campus=fact.campus or campus,
        district=meta_district,
        commuter_zone=meta_commuter_zone,
        school_nature=meta_nature,
        reference_rank=resolved_ref_rank,
        calibrated=True,
        fact_id=fact.id,
        calibrated_at=fact.calibrated_at.isoformat() if fact.calibrated_at else None,
        effective_status=effective_status,
        batch=fact.batch,
        reference_year=fact.reference_year,
        admission_type=caliber.admission_type,
        score_full_mark=score_full_mark,
        confidence_grade=grade,
        confidence_label=label,
        display_value_mode=mode,
        display_score_text=display_score_text,
        display_rank_text=display_rank_text,
        display_point_estimate=display_point,
        display_interval=display_interval,
        display_rank_range=display_rank_range,
        caliber_tags=caliber,
        can_enter_prediction_model=can_enter,
        ranking_excluded=ranking_excluded,
        safety_anchor_eligible=safety_eligible,
        safety_guardrail_warning=warning,
        evidence_disclosure=disclosure,
    )


def _rank_calibrated_row(row: CalibratedAdmissionFact) -> tuple:
    return (
        _STATUS_PRIORITY.get(row.effective_status, 9),
        -(row.reference_year or 0),
        _ADMISSION_TYPE_PRIORITY.get(row.admission_type, 9),
        _METRIC_TYPE_PRIORITY.get(row.metric_type, 9),
        -(row.calibrated_at.timestamp() if row.calibrated_at else 0.0),
    )


class CalibratedFactGuardrailResolver:
    """Async query helper resolving latest effective `calibrated_admission_fact` rows."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def load_for_schools(
        self,
        *,
        school_names: Iterable[str] = (),
        school_codes: Iterable[str] = (),
        region: str | None = None,
        max_reference_year: int | None = None,
    ) -> dict[str, CalibratedAdmissionFact]:
        """Return the latest effective calibrated fact keyed by school_name (and school_code)."""
        names = sorted({name.strip() for name in school_names if name and name.strip()})
        codes = sorted({code.strip() for code in school_codes if code and code.strip()})
        if not names and not codes:
            return {}

        stmt = select(CalibratedAdmissionFact).where(
            CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value
        )
        if region:
            if region in ("西安", "西安城六区"):
                stmt = stmt.where(
                    (CalibratedAdmissionFact.city == "西安")
                    | (CalibratedAdmissionFact.admission_unit.in_(("西安", "西安城六区")))
                )
            else:
                stmt = stmt.where(
                    (CalibratedAdmissionFact.admission_unit == region)
                    | (CalibratedAdmissionFact.city == region)
                )
        if max_reference_year is not None:
            stmt = stmt.where(CalibratedAdmissionFact.reference_year <= max_reference_year)

        if names and codes:
            stmt = stmt.where(
                CalibratedAdmissionFact.school_name.in_(names)
                | CalibratedAdmissionFact.school_code.in_(codes)
            )
        elif names:
            stmt = stmt.where(CalibratedAdmissionFact.school_name.in_(names))
        else:
            stmt = stmt.where(CalibratedAdmissionFact.school_code.in_(codes))

        rows = list((await self.session.execute(stmt)).scalars().all())
        rows.sort(key=_rank_calibrated_row)

        resolved: dict[str, CalibratedAdmissionFact] = {}
        for row in rows:
            if row.school_name and row.school_name not in resolved:
                resolved[row.school_name] = row
            if row.school_code and row.school_code not in resolved:
                resolved[row.school_code] = row
        return resolved

    async def list_for_school(
        self,
        *,
        school_name: str,
        school_code: str | None = None,
        campus: str | None = None,
        region: str | None = None,
        max_reference_year: int | None = None,
    ) -> list[CalibratedAdmissionFact]:
        """Return all non-superseded calibrated facts for a school, ordered latest/best first."""
        stmt = select(CalibratedAdmissionFact).where(
            CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value
        )
        if region:
            if region in ("西安", "西安城六区"):
                stmt = stmt.where(
                    (CalibratedAdmissionFact.city == "西安")
                    | (CalibratedAdmissionFact.admission_unit.in_(("西安", "西安城六区")))
                )
            else:
                stmt = stmt.where(
                    (CalibratedAdmissionFact.admission_unit == region)
                    | (CalibratedAdmissionFact.city == region)
                )
        if max_reference_year is not None:
            stmt = stmt.where(CalibratedAdmissionFact.reference_year <= max_reference_year)

        if school_code:
            stmt = stmt.where(
                (CalibratedAdmissionFact.school_code == school_code.strip())
                | (CalibratedAdmissionFact.school_name == school_name)
            )
        else:
            stmt = stmt.where(CalibratedAdmissionFact.school_name == school_name)

        rows = list((await self.session.execute(stmt)).scalars().all())
        if campus:
            norm_campus = campus.strip()
            filtered = [r for r in rows if not r.campus or r.campus == norm_campus]
            rows = filtered
        rows.sort(key=_rank_calibrated_row)
        return rows


def _lookup_fact(
    calibrated_by_school: Mapping[str, CalibratedAdmissionFact],
    school_name: str,
    school_code: str | None = None,
) -> CalibratedAdmissionFact | None:
    if school_code and school_code in calibrated_by_school:
        return calibrated_by_school[school_code]
    return calibrated_by_school.get(school_name)


def _apply_scenario_guardrails(
    scenario,
    calibrated_by_school: Mapping[str, CalibratedAdmissionFact],
    *,
    region: str | None = None,
    fallback_year: int | None,
    fallback_full_mark: float | None,
    display_limit: int = 5,
    is_outcome: bool = False,
    school_meta_map: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Apply D-grade ranking exclusion and safe-tier anchor interception to a ForecastScenario."""
    raw_candidates = scenario.school_candidates or scenario.school_tiers or {"reach": [], "match": [], "safe": []}
    all_names: list[str] = []
    for bucket in ("reach", "match", "safe"):
        for name in raw_candidates.get(bucket, []) or []:
            if name not in all_names:
                all_names.append(name)
    for name in scenario.representative_schools or []:
        if name not in all_names:
            all_names.append(name)

    # Preserve exact ExamOutcomeScenario equality for shadow-replay when no calibrated facts exist.
    if is_outcome and not any(_lookup_fact(calibrated_by_school, name) is not None for name in all_names):
        return {
            "grade_counts": {},
            "safety_anchor_count": len(raw_candidates.get("safe", []) or []),
            "provisional_safe_count": 0,
            "intercepted_safe_count": 0,
            "excluded_d_count": 0,
            "warning": None,
        }

    new_candidates: dict[str, list[str]] = {"reach": [], "match": [], "safe": []}
    excluded_unverified: list[dict[str, Any]] = []
    intercepted_safe: list[dict[str, Any]] = []
    provisional_c_candidates: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    school_guardrails: dict[str, dict[str, Any]] = {}
    grade_counts: dict[str, int] = {}

    def _guardrail_for(name: str, context: Literal["safe_tier", "target", "school_detail"]) -> SchoolGuardrailView:
        fact = _lookup_fact(calibrated_by_school, name)
        meta = dict((school_meta_map or {}).get(name) or {})
        if not meta.get("reference_rank"):
            fit_range = (scenario.school_fit.get(name) or {}).get("rank_range")
            if isinstance(fit_range, (list, tuple)) and len(fit_range) == 2 and fit_range[0] > 0:
                meta["reference_rank"] = round((fit_range[0] + fit_range[1]) / 2)
        return build_school_guardrail(
            fact,
            school_name=name,
            region=region,
            fallback_year=fallback_year,
            fallback_admission_type=AdmissionType.GENERAL.value,
            fallback_full_mark=fallback_full_mark,
            school_meta=meta,
            context=context,
            audience="parent",
        )

    for bucket in ("reach", "match", "safe"):
        for name in raw_candidates.get(bucket, []) or []:
            view = _guardrail_for(name, "safe_tier" if bucket == "safe" else "school_detail")
            grade_key = view.confidence_grade or "uncalibrated"
            grade_counts[grade_key] = grade_counts.get(grade_key, 0) + 1
            dumped = view.model_dump(mode="json")

            if view.ranking_excluded:
                excluded_unverified.append(
                    {
                        "school": name,
                        "original_tier": bucket,
                        "confidence_grade": view.confidence_grade,
                        "confidence_label": view.confidence_label,
                        "display_value_mode": view.display_value_mode,
                        "caliber_tags": dumped["caliber_tags"],
                        "safety_anchor_eligible": False,
                        "safety_guardrail_warning": view.safety_guardrail_warning,
                        "evidence_disclosure": dumped["evidence_disclosure"],
                        "reason": PARENT_D_GRADE_NOTICE,
                    }
                )
                if name in scenario.school_fit:
                    scenario.school_fit.pop(name, None)
                continue

            if bucket == "safe" and not view.safety_anchor_eligible:
                fit_entry = dict(scenario.school_fit.get(name) or {})
                intercepted_entry = {
                    "school": name,
                    "original_tier": "safe",
                    "rank_range": fit_entry.get("rank_range"),
                    "confidence_grade": view.confidence_grade,
                    "confidence_label": view.confidence_label,
                    "display_value_mode": view.display_value_mode,
                    "display_score_text": view.display_score_text,
                    "caliber_tags": dumped["caliber_tags"],
                    "safety_anchor_eligible": False,
                    "safety_guardrail_warning": view.safety_guardrail_warning,
                    "evidence_disclosure": dumped["evidence_disclosure"],
                }
                intercepted_safe.append(intercepted_entry)
                school_guardrails[name] = dumped
                if name in scenario.school_fit:
                    scenario.school_fit[name] = {
                        **fit_entry,
                        "label": "备选参考（建议多备保底校）",
                        "confidence_grade": view.confidence_grade,
                        "confidence_label": view.confidence_label,
                        "display_value_mode": view.display_value_mode,
                        "display_score_text": view.display_score_text,
                        "caliber_tags": dumped["caliber_tags"],
                        "safety_anchor_eligible": False,
                        "safety_guardrail_warning": view.safety_guardrail_warning,
                        "evidence_disclosure": dumped["evidence_disclosure"],
                    }
                fact = _lookup_fact(calibrated_by_school, name)
                conflict_val = (fact.conflict_status or "").strip() if fact is not None else ""
                is_active_c_fallback = (
                    fact is not None
                    and view.confidence_grade == ConfidenceGrade.C_MEDIUM.value
                    and (fact.effective_status or "").strip() == EffectiveStatus.ACTIVE.value
                    and conflict_val in ALLOWED_ACTIVE_C_MEDIUM_CONFLICTS
                    and bool(fact.can_enter_prediction_model)
                    and not view.ranking_excluded
                )
                if is_active_c_fallback:
                    provisional_c_candidates.append((name, intercepted_entry, dumped))
                continue

            new_candidates[bucket].append(name)
            school_guardrails[name] = dumped
            if name in scenario.school_fit or not is_outcome:
                fit_entry = dict(scenario.school_fit.get(name) or {})
                scenario.school_fit[name] = {
                    **fit_entry,
                    "confidence_grade": view.confidence_grade,
                    "confidence_label": view.confidence_label,
                    "display_value_mode": view.display_value_mode,
                    "display_score_text": view.display_score_text,
                    "caliber_tags": dumped["caliber_tags"],
                    "safety_anchor_eligible": view.safety_anchor_eligible,
                    "safety_guardrail_warning": view.safety_guardrail_warning,
                    "evidence_disclosure": dumped["evidence_disclosure"],
                }

    # Filter D-grade schools out of representative_schools too.
    filtered_reps: list[str] = []
    excluded_names = {item["school"] for item in excluded_unverified}
    for name in scenario.representative_schools or []:
        if name in excluded_names:
            continue
        view = _guardrail_for(name, "school_detail")
        if view.ranking_excluded:
            excluded_names.add(name)
            dumped = view.model_dump(mode="json")
            excluded_unverified.append(
                {
                    "school": name,
                    "original_tier": "representative",
                    "confidence_grade": view.confidence_grade,
                    "confidence_label": view.confidence_label,
                    "display_value_mode": view.display_value_mode,
                    "caliber_tags": dumped["caliber_tags"],
                    "safety_anchor_eligible": False,
                    "safety_guardrail_warning": view.safety_guardrail_warning,
                    "evidence_disclosure": dumped["evidence_disclosure"],
                    "reason": PARENT_D_GRADE_NOTICE,
                }
            )
            continue
        filtered_reps.append(name)
        if name not in school_guardrails:
            school_guardrails[name] = view.model_dump(mode="json")

    safe_anchor_count = len(new_candidates["safe"])
    fallback_safe_schools: list[dict[str, Any]] = []

    # Gentle provisional degradation: only when formal A/B safe anchor count is 0
    # and active non-bimodal C_medium safe candidates exist, expose Top-N exclusively
    # in `fallback_safe_schools` (keeping `school_tiers["safe"]` / `school_candidates["safe"]`
    # strictly empty so formal safe count remains 0 and never misleads parents).
    if safe_anchor_count == 0 and provisional_c_candidates:
        for name, intercepted_entry, dumped in provisional_c_candidates[:display_limit]:
            provisional_guardrail = {
                **dumped,
                "safety_anchor_eligible": False,
                "is_provisional_safety": True,
                "provisional_safety_label": PROVISIONAL_SAFETY_LABEL,
            }
            school_guardrails[name] = provisional_guardrail
            fit_entry = dict(scenario.school_fit.get(name) or {})
            scenario.school_fit[name] = {
                **fit_entry,
                "label": PROVISIONAL_SAFETY_LABEL,
                "confidence_grade": dumped.get("confidence_grade"),
                "confidence_label": dumped.get("confidence_label"),
                "display_value_mode": dumped.get("display_value_mode"),
                "display_score_text": dumped.get("display_score_text"),
                "caliber_tags": dumped.get("caliber_tags"),
                "safety_anchor_eligible": False,
                "is_provisional_safety": True,
                "provisional_safety_label": PROVISIONAL_SAFETY_LABEL,
                "safety_guardrail_warning": dumped.get("safety_guardrail_warning"),
                "evidence_disclosure": dumped.get("evidence_disclosure"),
            }
            fallback_safe_schools.append(
                {
                    **intercepted_entry,
                    "safety_anchor_eligible": False,
                    "is_provisional_safety": True,
                    "provisional_safety_label": PROVISIONAL_SAFETY_LABEL,
                }
            )

    scenario.representative_schools = filtered_reps
    if scenario.school_candidates is not None:
        scenario.school_candidates = new_candidates
    scenario.school_tiers = {
        bucket: names[:display_limit] for bucket, names in new_candidates.items()
    }

    existing_warning = getattr(scenario, "safety_guardrail_warning", None)
    scenario_warning: str | None = None
    if existing_warning and "普高控制线" in existing_warning:
        scenario_warning = existing_warning
    elif fallback_safe_schools:
        fallback_names = "、".join(item["school"] for item in fallback_safe_schools[:3])
        scenario_warning = (
            f"{fallback_names}近年分数参考存在一定波动，当前作为参考备选单独列出，"
            "建议核实当年招生要求并再多备一所历史位次更稳的学校。"
        )
    elif intercepted_safe or (
        scenario.position_available
        and safe_anchor_count == 0
        and any(item["original_tier"] == "safe" for item in excluded_unverified)
    ):
        intercepted_names = "、".join(
            [item["school"] for item in intercepted_safe[:3]]
            + [
                item["school"]
                for item in excluded_unverified
                if item["original_tier"] == "safe"
            ][:2]
        )
        if safe_anchor_count == 0:
            scenario_warning = (
                f"{intercepted_names}近年公开分数参考偏少或波动较大，暂未列入保底位；"
                "正式填报建议再多备一所历史位次更稳的学校。"
            )
        else:
            scenario_warning = (
                f"{intercepted_names}近年公开分数参考偏少或波动较大，暂未列入保底位，"
                "保底志愿建议优先关注历史位次更稳的学校。"
            )
    elif scenario.position_available and safe_anchor_count == 0 and any(new_candidates.values()):
        scenario_warning = (
            "当前条件下保底选择偏少，正式填报建议扩大了解范围，再多备一所历史位次更稳的学校。"
        )

    scenario.safety_anchor_eligible = safe_anchor_count > 0
    scenario.safety_guardrail_warning = scenario_warning
    scenario.school_guardrails = school_guardrails
    scenario.safety_intercepted_schools = intercepted_safe
    scenario.fallback_safe_schools = fallback_safe_schools
    scenario.excluded_unverified_schools = excluded_unverified

    return {
        "grade_counts": grade_counts,
        "safety_anchor_count": safe_anchor_count,
        "provisional_safe_count": len(fallback_safe_schools),
        "intercepted_safe_count": len(intercepted_safe),
        "excluded_d_count": len(excluded_unverified),
        "warning": scenario_warning,
    }


def apply_forecast_guardrails(
    forecast,
    calibrated_by_school: Mapping[str, CalibratedAdmissionFact],
    *,
    region: str | None = None,
    fallback_year: int | None = None,
    fallback_full_mark: float | None = None,
    display_limit: int = 5,
    school_meta_map: Mapping[str, Mapping[str, Any]] | None = None,
):
    """Apply P1-3 confidence grading, D-grade exclusion, and safety guardrails onto a Forecast."""
    year = fallback_year or (forecast.reference_year if getattr(forecast, "reference_year", 0) else None)
    full_mark = resolve_full_mark_for_year(
        year,
        region,
        explicit_full_mark=fallback_full_mark,
    )
    if full_mark is None:
        if forecast.reasonable_projection and forecast.reasonable_projection.total_full_mark:
            full_mark = forecast.reasonable_projection.total_full_mark
        elif forecast.current_snapshot and forecast.current_snapshot.total_full_mark:
            full_mark = forecast.current_snapshot.total_full_mark

    total_grade_counts: dict[str, int] = {}
    total_intercepted = 0
    total_provisional_safe = 0
    total_excluded = 0
    warnings: list[str] = []
    reasonable_safe_anchor_count: int | None = None

    for scenario in (forecast.current_snapshot, forecast.reasonable_projection):
        if scenario is None:
            continue
        stats = _apply_scenario_guardrails(
            scenario,
            calibrated_by_school,
            region=region,
            fallback_year=year,
            fallback_full_mark=full_mark,
            display_limit=display_limit,
            is_outcome=False,
            school_meta_map=school_meta_map,
        )
        if scenario is forecast.reasonable_projection:
            reasonable_safe_anchor_count = stats["safety_anchor_count"]
        for k, v in stats["grade_counts"].items():
            total_grade_counts[k] = total_grade_counts.get(k, 0) + v
        total_intercepted += stats["intercepted_safe_count"]
        total_provisional_safe += stats.get("provisional_safe_count", 0)
        total_excluded += stats["excluded_d_count"]
        if stats["warning"] and stats["warning"] not in warnings:
            warnings.append(stats["warning"])

    for outcome in forecast.exam_outcomes or []:
        _apply_scenario_guardrails(
            outcome,
            calibrated_by_school,
            region=region,
            fallback_year=year,
            fallback_full_mark=full_mark,
            display_limit=display_limit,
            is_outcome=True,
            school_meta_map=school_meta_map,
        )

    if forecast.reasonable_projection is not None:
        forecast.school_tiers = dict(forecast.reasonable_projection.school_tiers)

    target = forecast.target_comparison
    target_warning: str | None = None
    if target is not None and target.school:
        target_fact = _lookup_fact(calibrated_by_school, target.school)
        target_meta = dict((school_meta_map or {}).get(target.school) or {})
        if not target_meta.get("reference_rank") and target.reference_rank is not None:
            target_meta["reference_rank"] = target.reference_rank
        target_view = build_school_guardrail(
            target_fact,
            school_name=target.school,
            region=region,
            fallback_year=year,
            fallback_admission_type=AdmissionType.GENERAL.value,
            fallback_full_mark=full_mark,
            school_meta=target_meta,
            context="target",
            audience="parent",
        )
        dumped_target = target_view.model_dump(mode="json")
        target.confidence_grade = target_view.confidence_grade
        target.confidence_label = target_view.confidence_label
        target.display_value_mode = target_view.display_value_mode
        target.caliber_tags = dumped_target["caliber_tags"]
        target.safety_anchor_eligible = target_view.safety_anchor_eligible
        target.safety_guardrail_warning = target_view.safety_guardrail_warning
        target.evidence_disclosure = dumped_target["evidence_disclosure"]
        target.school_district = target_view.commuter_zone or target.school_district or target_view.district
        target.school_nature = target.school_nature or target_view.school_nature

        if target_view.ranking_excluded:
            # Strict D-grade guardrail on target school: do not show definite line or claim safe/match.
            target.school_rank_range = None
            target.current_gap_rank_range = None
            target.projected_gap_rank_range = None
            target.display_score_text = None
            target.display_interval = None
            target.display_point_estimate = None
            target.reference_year = None
            target.reference_score = None
            target.reference_rank = None
            target.current_score_gap = None
            target.current_rank_gap = None
            target.projected_score_gap = None
            target.projected_rank_gap = None
            target.risk = "数据不足"
            target.current_relation = f"{PARENT_D_GRADE_NOTICE}，暂无法直接对比差距。"
            target.projected_relation = f"{PARENT_D_GRADE_NOTICE}，建议以学校招办公布为准。"
        else:
            target.display_score_text = target_view.display_score_text
            target.display_interval = (
                [float(target_view.display_interval[0]), float(target_view.display_interval[1])]
                if target_view.display_interval is not None
                else None
            )
            target.display_point_estimate = target_view.display_point_estimate
            if target.reference_year is None and target_view.reference_year is not None:
                target.reference_year = target_view.reference_year
            if target.reference_score is None:
                if target_view.display_point_estimate is not None:
                    target.reference_score = round(float(target_view.display_point_estimate), 1)
                elif target_view.display_interval is not None:
                    target.reference_score = round(
                        (float(target_view.display_interval[0]) + float(target_view.display_interval[1])) / 2.0,
                        1,
                    )
            if target.reference_rank is None:
                if target_view.reference_rank is not None:
                    target.reference_rank = target_view.reference_rank
                elif target.school_rank_range is not None:
                    target.reference_rank = round((target.school_rank_range[0] + target.school_rank_range[1]) / 2)
            # Backfill score gaps when calibrated fact supplied reference_score on a matching full-mark scale.
            target_fm = target_view.score_full_mark or resolve_full_mark_for_year(target.reference_year, region)
            if target.reference_score is not None and target_fm is not None:
                cur_snap = forecast.current_snapshot
                proj_snap = forecast.reasonable_projection
                if (
                    target.current_score_gap is None
                    and cur_snap
                    and cur_snap.total_range
                    and cur_snap.total_full_mark
                    and abs(float(target_fm) - float(cur_snap.total_full_mark)) <= 1.0
                ):
                    cur_mid = (float(cur_snap.total_range[0]) + float(cur_snap.total_range[1])) / 2.0
                    target.current_score_gap = round(float(target.reference_score) - cur_mid, 1)
                if (
                    target.projected_score_gap is None
                    and proj_snap
                    and proj_snap.total_range
                    and proj_snap.total_full_mark
                    and abs(float(target_fm) - float(proj_snap.total_full_mark)) <= 1.0
                ):
                    proj_mid = (float(proj_snap.total_range[0]) + float(proj_snap.total_range[1])) / 2.0
                    target.projected_score_gap = round(float(target.reference_score) - proj_mid, 1)
            if not target_view.safety_anchor_eligible and target.risk == "稳妥":
                # Never package C_medium or uncalibrated school as "稳妥" safe anchor.
                target.risk = "匹配"

        if target_view.safety_guardrail_warning:
            target_warning = target_view.safety_guardrail_warning
            if target_warning not in warnings:
                warnings.append(target_warning)

    safe_anchor_count = (
        reasonable_safe_anchor_count
        if reasonable_safe_anchor_count is not None
        else (
            len((forecast.reasonable_projection.school_candidates or forecast.reasonable_projection.school_tiers).get("safe", []))
            if forecast.reasonable_projection
            else 0
        )
    )
    forecast.safety_guardrail_warning = warnings[0] if warnings else None
    forecast.confidence_guardrail_summary = {
        "grade_counts": total_grade_counts,
        "safety_anchor_count": safe_anchor_count,
        "provisional_safe_count": total_provisional_safe,
        "intercepted_safe_count": total_intercepted,
        "excluded_d_count": total_excluded,
        "has_safety_warning": bool(warnings),
        "warnings": warnings,
        "target_safety_warning": target_warning,
    }
    return forecast


def find_prohibited_promise_terms(text: str) -> list[str]:
    """Return any prohibited absolute-promise terms found in text."""
    if not text:
        return []
    return [term for term in PROHIBITED_PROMISE_TERMS if term in text]


def find_parent_jargon_terms(text: str) -> list[str]:
    """Return any internal engineering/governance jargon terms found in parent-visible text."""
    if not text:
        return []
    return [term for term in PARENT_PROHIBITED_JARGON_TERMS if term in text]


_INTERNAL_ENUM_KEYS = frozenset({
    "confidence_grade",
    "grade",
    "grade_counts",
    "display_value_mode",
    "effective_status",
    "conflict_status",
})


def scan_parent_visible_payload_for_jargon(payload: Any, *, path: str = "$") -> list[dict[str, str]]:
    """Recursively scan parent-visible string fields of a payload for internal jargon.

    Skips machine-readable enum fields (`confidence_grade`, `grade`, `grade_counts`, etc.)
    which remain backward-compatible API contract keys and are not rendered to parents.
    """
    findings: list[dict[str, str]] = []
    if isinstance(payload, str):
        for term in find_parent_jargon_terms(payload):
            findings.append({"path": path, "term": term, "excerpt": payload[:120]})
    elif isinstance(payload, Mapping):
        for key, value in payload.items():
            if key in _INTERNAL_ENUM_KEYS:
                continue
            findings.extend(scan_parent_visible_payload_for_jargon(value, path=f"{path}.{key}"))
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            findings.extend(scan_parent_visible_payload_for_jargon(item, path=f"{path}[{idx}]"))
    return findings


def scan_payload_for_prohibited_terms(payload: Any, *, path: str = "$") -> list[dict[str, str]]:
    """Recursively scan a nested JSON-like payload for prohibited absolute-promise wording."""
    findings: list[dict[str, str]] = []
    if isinstance(payload, str):
        for term in find_prohibited_promise_terms(payload):
            findings.append({"path": path, "term": term, "excerpt": payload[:120]})
    elif isinstance(payload, Mapping):
        for key, value in payload.items():
            findings.extend(scan_payload_for_prohibited_terms(value, path=f"{path}.{key}"))
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            findings.extend(scan_payload_for_prohibited_terms(item, path=f"{path}[{idx}]"))
    return findings
