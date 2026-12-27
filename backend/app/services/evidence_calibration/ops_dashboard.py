"""Read-only operations dashboard query service for P1 evidence & calibration."""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.services.evidence_calibration.cross_validation_engine import CalibrationConfig
from app.services.evidence_calibration.guardrails import (
    CONFIDENCE_GRADE_LABELS,
    build_school_guardrail,
)
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    ConfidenceGrade,
    ConflictStatus,
    EffectiveStatus,
    EvidenceTier,
    MetricType,
)

CONFLICT_STATUS_LABELS: dict[str, str] = {
    ConflictStatus.CONSISTENT.value: "多源一致",
    ConflictStatus.MINOR_SPREAD.value: "轻度离散",
    ConflictStatus.BIMODAL_SPLIT.value: "双峰分歧",
    ConflictStatus.MAJOR_CONFLICT.value: "严重冲突",
    ConflictStatus.FROZEN_ANOMALY.value: "异常冻结",
    ConflictStatus.INSUFFICIENT.value: "样本不足",
}

EFFECTIVE_STATUS_LABELS: dict[str, str] = {
    EffectiveStatus.ACTIVE.value: "有效",
    EffectiveStatus.DOWNGRADED.value: "已降级",
    EffectiveStatus.FROZEN_ANOMALY.value: "异常冻结",
    EffectiveStatus.SUPERSEDED.value: "已替代",
}

PLATFORM_LABELS: dict[str, str] = {
    "xian_edu_official": "西安教育局官方",
    "xiaohongshu": "小红书",
    "wechat_mp": "微信公众号",
    "baijiahao": "百家号",
    "admission_image_archive": "录取原图归档",
    "organic_search_snippet": "公开检索摘录",
    "legacy_volunteer_directory": "历史志愿库",
    "handbook_2025_tier_table": "2025高中梯队手册",
    "douyin": "抖音",
    "weibo": "微博",
    "zhihu": "知乎",
    "toutiao": "今日头条",
    "platform_ai_assistant": "平台AI助手",
}

AUTHOR_TYPE_LABELS: dict[str, str] = {
    "official": "官方发布",
    "parent_student": "家长/考生",
    "media_vertical": "升学垂直媒体",
    "agency_suspected": "疑似教培/营销号",
    "unknown": "未知来源",
}

CHECK_NAME_LABELS: dict[str, str] = {
    "score_rank_curve_consistency": "分数-位次曲线一致性",
    "peer_school_hierarchy": "同梯队校际相对位次",
    "historical_percentile_stability": "跨年度历史位次稳定性",
    "quota_capacity_plausibility": "招生计划容量合理性",
}

CHECK_STATUS_LABELS: dict[str, str] = {
    "passed": "通过",
    "warning": "预警",
    "failed": "未通过",
    "skipped_no_baseline": "无基线跳过",
}

VALIDATION_FLAG_LABELS: dict[str, str] = {
    "outlier_excluded_mad": "MAD离群值自动剔除",
    "outlier_excluded_iqr": "IQR离群值自动剔除",
    "outlier_excluded_residual": "大残差离群值自动剔除",
    "ai_summary_without_source_forced_l4": "无溯源AI摘要强制L4隔离",
    "ai_retrieval_without_verified_original_post": "AI检索缺少原帖链接",
    "unverified_search_snippet_body_unreadable": "未核实检索摘要（正文不可读）",
    "stale_repost_old_scale": "旧分制搬运降权",
    "stale_repost_pre_exam": "考前旧帖换壳降权",
    "agency_l1_spoof_downgraded": "营销号伪造官方降权",
    "high_marketing_risk_penalized": "高营销风险降权",
    "marketing_signal_detected": "识别到营销引流信号",
    "recalled_via_platform_ai_verified_original_post": "平台AI召回已核验原帖",
    "repost_cluster_deduplicated": "同源转发簇去重",
}

_GRADE_ORDER = {
    ConfidenceGrade.A_OFFICIAL.value: 0,
    ConfidenceGrade.B_HIGH.value: 1,
    ConfidenceGrade.C_MEDIUM.value: 2,
    ConfidenceGrade.D_LOW_LEAD.value: 3,
}

_CONFLICT_ORDER = (
    ConflictStatus.CONSISTENT.value,
    ConflictStatus.MINOR_SPREAD.value,
    ConflictStatus.BIMODAL_SPLIT.value,
    ConflictStatus.MAJOR_CONFLICT.value,
    ConflictStatus.FROZEN_ANOMALY.value,
    ConflictStatus.INSUFFICIENT.value,
)

_GRADE_KEYS = (
    ConfidenceGrade.A_OFFICIAL.value,
    ConfidenceGrade.B_HIGH.value,
    ConfidenceGrade.C_MEDIUM.value,
    ConfidenceGrade.D_LOW_LEAD.value,
)

GAP_TYPE_ORDER = (
    "no_2026_evidence",
    "conflict_or_outlier",
    "single_source",
    "below_b_threshold",
    "healthy",
)

GAP_TYPE_LABELS: dict[str, str] = {
    "no_2026_evidence": "无2026证据",
    "conflict_or_outlier": "多源冲突/离群",
    "single_source": "仅单一来源",
    "below_b_threshold": "未达B级样本门槛",
    "healthy": "已达高置信",
}

PRIORITY_ORDER = ("P0", "P1", "P2", "OK")

PRIORITY_LABELS: dict[str, str] = {
    "P0": "P0 · 紧急补采/核实",
    "P1": "P1 · 高优补采/核实",
    "P2": "P2 · 常规补采冲B",
    "OK": "OK · 已达高置信",
}

CITYWIDE_ROSTER_TOTAL = 116


def _school_identity_key(
    school_code: str | None,
    school_name: str,
    campus: str | None,
) -> str:
    code = (school_code or "").strip()
    norm_campus = (campus or "本部").strip() or "本部"
    if code:
        return f"{code}|{norm_campus}"
    return f"{school_name.strip()}|{norm_campus}"


def _format_iso(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _serialize_fact_summary(
    fact: CalibratedAdmissionFact,
    *,
    outlier_preview: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    view = build_school_guardrail(
        fact,
        school_name=fact.school_name,
        school_code=fact.school_code or None,
        campus=fact.campus or None,
        region=fact.admission_unit or fact.city,
        fallback_year=fact.reference_year,
        fallback_admission_type=fact.admission_type,
        fallback_full_mark=fact.score_full_mark,
        context="school_detail",
    )
    dumped = view.model_dump(mode="json")
    supporting_ids = list(fact.supporting_evidence_ids_json or [])
    outlier_ids = list(fact.outlier_evidence_ids_json or [])
    conflict_status = fact.conflict_status or ConflictStatus.INSUFFICIENT.value
    effective_status = fact.effective_status or EffectiveStatus.ACTIVE.value

    return {
        "id": fact.id,
        "fact_version": fact.fact_version,
        "engine_version": fact.engine_version,
        "effective_status": effective_status,
        "effective_status_label": EFFECTIVE_STATUS_LABELS.get(effective_status, effective_status),
        "city": fact.city,
        "admission_unit": fact.admission_unit,
        "district": fact.district or "",
        "plan_district": fact.plan_district or "",
        "school_id": fact.school_id,
        "school_name": fact.school_name,
        "school_code": fact.school_code or "",
        "campus": fact.campus or "",
        "reference_year": fact.reference_year,
        "batch": fact.batch,
        "admission_type": fact.admission_type,
        "metric_type": fact.metric_type,
        "score_full_mark": view.score_full_mark,
        "full_mark_label": dumped["caliber_tags"]["full_mark_label"],
        "caliber_tags": dumped["caliber_tags"],
        "highest_evidence_tier": fact.highest_evidence_tier,
        "confidence_grade": view.confidence_grade,
        "confidence_label": view.confidence_label,
        "confidence_score": round(float(fact.confidence_score or 0.0), 4),
        "display_value_mode": view.display_value_mode,
        "display_score_text": view.display_score_text,
        "display_rank_text": view.display_rank_text,
        "display_point_estimate": view.display_point_estimate,
        "display_interval": list(view.display_interval) if view.display_interval else None,
        "display_rank_range": list(view.display_rank_range) if view.display_rank_range else None,
        "raw_post_count": int(fact.raw_post_count or 0),
        "effective_independent_samples": round(float(fact.effective_independent_samples or 0.0), 2),
        "independent_platform_count": int(fact.independent_platform_count or 0),
        "independent_cluster_count": int(fact.independent_cluster_count or 0),
        "dispersion_metric": round(float(fact.dispersion_metric), 2) if fact.dispersion_metric is not None else None,
        "can_enter_prediction_model": view.can_enter_prediction_model,
        "ranking_excluded": view.ranking_excluded,
        "can_serve_as_safety_anchor": bool(fact.can_serve_as_safety_anchor),
        "safety_anchor_eligible": view.safety_anchor_eligible,
        "safety_guardrail_warning": view.safety_guardrail_warning,
        "conflict_status": conflict_status,
        "conflict_status_label": CONFLICT_STATUS_LABELS.get(conflict_status, conflict_status),
        "conflict_resolution_note": fact.conflict_resolution_note,
        "supporting_evidence_count": len(supporting_ids),
        "outlier_evidence_count": len(outlier_ids),
        "outlier_preview": outlier_preview or [],
        "evidence_disclosure": dumped["evidence_disclosure"],
        "calibrated_at": _format_iso(fact.calibrated_at),
        "updated_at": _format_iso(fact.updated_at),
    }


def _serialize_raw_evidence_row(
    row: RawAdmissionEvidence,
    *,
    supporting_ids: set[str],
    outlier_ids: set[str],
) -> dict[str, Any]:
    is_outlier = row.id in outlier_ids
    is_supporting = row.id in supporting_ids
    effective_tier = row.effective_tier or row.source_tier
    if is_outlier:
        role = "outlier"
        role_label = "自动剔除离群值"
    elif is_supporting:
        role = "supporting"
        role_label = "有效支持证据"
    elif effective_tier == EvidenceTier.L4.value or row.is_ai_summary_without_source:
        role = "isolated_l4"
        role_label = "L4 线索隔离（0权重）"
    else:
        role = "excluded"
        role_label = "未计入/降权"

    payload = dict(row.raw_payload_json or {})
    publisher = payload.get("publisher") or payload.get("channel") or payload.get("source")
    flags = list(row.validation_flags_json or [])

    return {
        "id": row.id,
        "source_platform": row.source_platform,
        "source_platform_label": PLATFORM_LABELS.get(row.source_platform, row.source_platform),
        "publisher": str(publisher) if publisher else None,
        "source_url": row.source_url,
        "source_post_id": row.source_post_id,
        "author_type": row.author_type,
        "author_type_label": AUTHOR_TYPE_LABELS.get(row.author_type, row.author_type),
        "source_tier": row.source_tier,
        "effective_tier": effective_tier,
        "has_primary_artifact": bool(row.has_primary_artifact),
        "is_ai_summary_without_source": bool(row.is_ai_summary_without_source),
        "reference_year": row.reference_year,
        "batch": row.batch,
        "admission_type": row.admission_type,
        "metric_type": row.metric_type,
        "raw_value": row.raw_value,
        "numeric_min": row.numeric_min,
        "numeric_max": row.numeric_max,
        "score_full_mark": row.score_full_mark,
        "score_basis": row.score_basis,
        "reported_rank": row.reported_rank,
        "normalized_rank": row.normalized_rank,
        "normalized_percentile": round(float(row.normalized_percentile), 6)
        if row.normalized_percentile is not None
        else None,
        "origin_cluster_key": row.origin_cluster_key,
        "marketing_risk_score": round(float(row.marketing_risk_score or 0.0), 3),
        "stale_repost_flag": bool(row.stale_repost_flag),
        "is_supporting": is_supporting,
        "is_outlier": is_outlier,
        "evidence_role": role,
        "evidence_role_label": role_label,
        "validation_flags": flags,
        "validation_flag_labels": [VALIDATION_FLAG_LABELS.get(f, f) for f in flags],
        "conditions": dict(row.conditions_json or {}),
        "publish_time": _format_iso(row.publish_time),
        "capture_time": _format_iso(row.capture_time),
    }


class EvidenceCalibrationOpsService:
    """Read-only queries powering the `/ops/` Evidence & Calibration dashboard."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def overview(
        self,
        *,
        district: str | None = None,
        confidence_grade: str | None = None,
        conflict_status: str | None = None,
        admission_type: str | None = None,
        reference_year: int | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        try:
            raw_evidence_total = int(
                (await self.session.scalar(select(func.count(RawAdmissionEvidence.id)))) or 0
            )

            # Load all non-superseded calibrated facts for global KPIs and filter options.
            active_stmt = select(CalibratedAdmissionFact).where(
                CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value
            )
            all_active_facts = list((await self.session.execute(active_stmt)).scalars().all())
        except OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return {
                "kpis": {
                    "raw_evidence_total": 0,
                    "covered_school_count": 0,
                    "raw_covered_school_count": 0,
                    "active_calibrated_fact_count": 0,
                    "confidence_grade_distribution": {k: 0 for k in _GRADE_KEYS},
                    "conflict_status_distribution": {k: 0 for k in _CONFLICT_ORDER},
                    "outlier_evidence_total": 0,
                    "safety_anchor_eligible_count": 0,
                    "safety_anchor_intercepted_count": 0,
                    "ranking_excluded_count": 0,
                    "district_coverage": [],
                },
                "filters": {
                    "districts": [],
                    "admission_types": [],
                    "reference_years": [],
                    "confidence_grades": [
                        {"value": key, "label": CONFIDENCE_GRADE_LABELS[key]} for key in _GRADE_KEYS
                    ],
                    "conflict_statuses": [
                        {"value": key, "label": CONFLICT_STATUS_LABELS[key]} for key in _CONFLICT_ORDER
                    ],
                },
                "total": 0,
                "page": page,
                "page_size": page_size,
                "items": [],
            }

        # Compute global KPIs across all non-superseded calibrated facts.
        covered_school_keys: set[str] = set()
        district_schools: dict[str, set[str]] = {}
        district_fact_counts: Counter[str] = Counter()
        grade_dist: dict[str, int] = {k: 0 for k in _GRADE_KEYS}
        conflict_dist: dict[str, int] = {k: 0 for k in _CONFLICT_ORDER}
        all_outlier_ids: set[str] = set()
        safety_anchor_eligible_count = 0
        safety_anchor_intercepted_count = 0
        ranking_excluded_count = 0

        for fact in all_active_facts:
            school_key = _school_identity_key(fact.school_code, fact.school_name, fact.campus)
            covered_school_keys.add(school_key)
            dist = (fact.district or "未分区").strip() or "未分区"
            district_schools.setdefault(dist, set()).add(school_key)
            district_fact_counts[dist] += 1

            effective_status = fact.effective_status or EffectiveStatus.ACTIVE.value
            grade = fact.confidence_grade or ConfidenceGrade.D_LOW_LEAD.value
            if effective_status == EffectiveStatus.FROZEN_ANOMALY.value:
                grade = ConfidenceGrade.D_LOW_LEAD.value
            grade_dist[grade] = grade_dist.get(grade, 0) + 1

            c_status = fact.conflict_status or ConflictStatus.INSUFFICIENT.value
            conflict_dist[c_status] = conflict_dist.get(c_status, 0) + 1

            for oid in fact.outlier_evidence_ids_json or []:
                if isinstance(oid, str) and oid:
                    all_outlier_ids.add(oid)

            can_enter = bool(
                fact.can_enter_prediction_model
                and grade != ConfidenceGrade.D_LOW_LEAD.value
                and effective_status != EffectiveStatus.FROZEN_ANOMALY.value
            )
            if not can_enter:
                ranking_excluded_count += 1
            safety_ok = bool(
                fact.can_serve_as_safety_anchor
                and can_enter
                and grade in (ConfidenceGrade.A_OFFICIAL.value, ConfidenceGrade.B_HIGH.value)
            )
            if safety_ok:
                safety_anchor_eligible_count += 1
            else:
                safety_anchor_intercepted_count += 1

        # Distinct schools in raw_admission_evidence (useful when facts haven't been calibrated yet).
        raw_school_rows = (
            await self.session.execute(
                select(
                    RawAdmissionEvidence.school_code,
                    RawAdmissionEvidence.school_name,
                    RawAdmissionEvidence.campus,
                ).distinct()
            )
        ).all()
        raw_covered_school_count = len(
            {_school_identity_key(code, name, campus) for code, name, campus in raw_school_rows}
        )

        # Build filter option lists from all non-superseded facts.
        districts = sorted({(f.district or "").strip() for f in all_active_facts if (f.district or "").strip()})
        admission_types = sorted(
            {(f.admission_type or "").strip() for f in all_active_facts if (f.admission_type or "").strip()}
        )
        reference_years = sorted({f.reference_year for f in all_active_facts}, reverse=True)

        # Apply query filters.
        q_norm = (q or "").strip().lower()
        dist_norm = (district or "").strip()
        grade_norm = (confidence_grade or "").strip()
        conflict_norm = (conflict_status or "").strip()
        adm_norm = (admission_type or "").strip()

        filtered: list[CalibratedAdmissionFact] = []
        for fact in all_active_facts:
            effective_grade = (
                ConfidenceGrade.D_LOW_LEAD.value
                if fact.effective_status == EffectiveStatus.FROZEN_ANOMALY.value
                else fact.confidence_grade
            )
            if dist_norm and (fact.district or "").strip() != dist_norm:
                continue
            if grade_norm and effective_grade != grade_norm:
                continue
            if conflict_norm and (fact.conflict_status or "") != conflict_norm:
                continue
            if adm_norm and (fact.admission_type or "") != adm_norm:
                continue
            if reference_year is not None and fact.reference_year != reference_year:
                continue
            if q_norm:
                haystack = f"{fact.school_name} {fact.school_code or ''} {fact.campus or ''} {fact.district or ''}".lower()
                if q_norm not in haystack:
                    continue
            filtered.append(fact)

        def _effective_grade(f: CalibratedAdmissionFact) -> str:
            if f.effective_status == EffectiveStatus.FROZEN_ANOMALY.value:
                return ConfidenceGrade.D_LOW_LEAD.value
            return f.confidence_grade or ConfidenceGrade.D_LOW_LEAD.value

        filtered.sort(
            key=lambda f: (
                -(f.reference_year or 0),
                0 if f.admission_type == "统招" else 1,
                (f.district or "zzz"),
                _GRADE_ORDER.get(_effective_grade(f), 9),
                (f.school_code or "zzz"),
                f.school_name,
            )
        )

        total = len(filtered)
        start = (page - 1) * page_size
        page_facts = filtered[start : start + page_size]

        # Batch-load outlier raw evidence previews for the current page.
        page_outlier_ids: set[str] = set()
        for fact in page_facts:
            for oid in fact.outlier_evidence_ids_json or []:
                if isinstance(oid, str) and oid:
                    page_outlier_ids.add(oid)

        outlier_map: dict[str, RawAdmissionEvidence] = {}
        if page_outlier_ids:
            out_rows = (
                await self.session.execute(
                    select(RawAdmissionEvidence).where(RawAdmissionEvidence.id.in_(sorted(page_outlier_ids)))
                )
            ).scalars().all()
            outlier_map = {r.id: r for r in out_rows}

        items: list[dict[str, Any]] = []
        for fact in page_facts:
            previews = []
            for oid in fact.outlier_evidence_ids_json or []:
                orow = outlier_map.get(oid)
                if orow is not None:
                    previews.append(
                        {
                            "evidence_id": orow.id,
                            "score": orow.numeric_min,
                            "raw_value": orow.raw_value,
                            "platform": orow.source_platform,
                            "platform_label": PLATFORM_LABELS.get(orow.source_platform, orow.source_platform),
                            "publisher": (orow.raw_payload_json or {}).get("publisher"),
                        }
                    )
            items.append(_serialize_fact_summary(fact, outlier_preview=previews))

        district_coverage = [
            {
                "district": dist,
                "school_count": len(school_set),
                "fact_count": district_fact_counts[dist],
            }
            for dist, school_set in sorted(district_schools.items())
        ]

        return {
            "kpis": {
                "raw_evidence_total": raw_evidence_total,
                "covered_school_count": len(covered_school_keys),
                "raw_covered_school_count": raw_covered_school_count,
                "active_calibrated_fact_count": len(all_active_facts),
                "confidence_grade_distribution": grade_dist,
                "conflict_status_distribution": conflict_dist,
                "outlier_evidence_total": len(all_outlier_ids),
                "safety_anchor_eligible_count": safety_anchor_eligible_count,
                "safety_anchor_intercepted_count": safety_anchor_intercepted_count,
                "ranking_excluded_count": ranking_excluded_count,
                "district_coverage": district_coverage,
            },
            "filters": {
                "districts": districts,
                "admission_types": admission_types,
                "reference_years": reference_years,
                "confidence_grades": [
                    {"value": key, "label": CONFIDENCE_GRADE_LABELS[key]} for key in _GRADE_KEYS
                ],
                "conflict_statuses": [
                    {"value": key, "label": CONFLICT_STATUS_LABELS[key]} for key in _CONFLICT_ORDER
                ],
            },
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": items,
        }

    async def fact_detail(self, fact_id: str) -> dict[str, Any] | None:
        try:
            fact = await self.session.get(CalibratedAdmissionFact, fact_id)
        except OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return None
        if fact is None:
            return None

        supporting_ids = {eid for eid in (fact.supporting_evidence_ids_json or []) if isinstance(eid, str)}
        outlier_ids = {eid for eid in (fact.outlier_evidence_ids_json or []) if isinstance(eid, str)}
        referenced_ids = supporting_ids | outlier_ids

        # Load both explicitly referenced raw rows and all scope-matching raw rows (incl. L4 isolated clues).
        scope_stmt = select(RawAdmissionEvidence).where(
            RawAdmissionEvidence.admission_unit == fact.admission_unit,
            RawAdmissionEvidence.school_name == fact.school_name,
            RawAdmissionEvidence.reference_year == fact.reference_year,
            RawAdmissionEvidence.batch == fact.batch,
            RawAdmissionEvidence.admission_type == fact.admission_type,
        )
        if fact.school_code:
            scope_stmt = scope_stmt.where(RawAdmissionEvidence.school_code == fact.school_code)
        if fact.campus:
            scope_stmt = scope_stmt.where(RawAdmissionEvidence.campus == fact.campus)
        if fact.metric_type == MetricType.CUTOFF_SCORE.value:
            scope_stmt = scope_stmt.where(
                RawAdmissionEvidence.metric_type.in_(
                    [
                        MetricType.CUTOFF_SCORE.value,
                        MetricType.INDIVIDUAL_ADMITTED.value,
                        MetricType.INDIVIDUAL_REJECTED.value,
                    ]
                )
            )
        else:
            scope_stmt = scope_stmt.where(RawAdmissionEvidence.metric_type == fact.metric_type)

        scope_rows = list((await self.session.execute(scope_stmt)).scalars().all())
        raw_by_id: dict[str, RawAdmissionEvidence] = {row.id: row for row in scope_rows}

        missing_ids = sorted(referenced_ids - set(raw_by_id.keys()))
        if missing_ids:
            extra_rows = (
                await self.session.execute(
                    select(RawAdmissionEvidence).where(RawAdmissionEvidence.id.in_(missing_ids))
                )
            ).scalars().all()
            for row in extra_rows:
                raw_by_id[row.id] = row

        role_priority = {"outlier": 0, "supporting": 1, "isolated_l4": 2, "excluded": 3}
        serialized_raw = [
            _serialize_raw_evidence_row(row, supporting_ids=supporting_ids, outlier_ids=outlier_ids)
            for row in raw_by_id.values()
        ]
        serialized_raw.sort(
            key=lambda item: (
                role_priority.get(item["evidence_role"], 9),
                item["effective_tier"] or "L9",
                item["source_platform"],
                item["id"],
            )
        )

        # Build origin-cluster breakdown for visibility into same-origin deduplication.
        cluster_groups: dict[str, dict[str, Any]] = {}
        for item in serialized_raw:
            ckey = item["origin_cluster_key"] or f"(unclustered:{item['id'][:8]})"
            entry = cluster_groups.setdefault(
                ckey,
                {
                    "origin_cluster_key": ckey,
                    "count": 0,
                    "platforms": set(),
                    "has_outlier": False,
                    "supporting_count": 0,
                },
            )
            entry["count"] += 1
            entry["platforms"].add(item["source_platform_label"])
            if item["is_outlier"]:
                entry["has_outlier"] = True
            if item["is_supporting"]:
                entry["supporting_count"] += 1

        clusters = [
            {
                "origin_cluster_key": c["origin_cluster_key"],
                "count": c["count"],
                "platforms": sorted(c["platforms"]),
                "has_outlier": c["has_outlier"],
                "supporting_count": c["supporting_count"],
            }
            for c in sorted(cluster_groups.values(), key=lambda x: (-x["count"], x["origin_cluster_key"]))
        ]

        # Build human-readable cross-validation checks list alongside raw dict.
        raw_checks = dict(fact.cross_validation_checks_json or {})
        formatted_checks = []
        for check_key, check_val in raw_checks.items():
            if isinstance(check_val, dict):
                status_code = str(check_val.get("status") or "")
                formatted_checks.append(
                    {
                        "check_name": check_key,
                        "check_label": CHECK_NAME_LABELS.get(check_key, check_key),
                        "status": status_code,
                        "status_label": CHECK_STATUS_LABELS.get(status_code, status_code),
                        "detail": str(check_val.get("detail") or ""),
                        "metrics": dict(check_val.get("metrics") or {}),
                    }
                )

        # Load other non-superseded facts for the same school (e.g. 统招 vs 定转统), scoped to same campus.
        related_stmt = select(CalibratedAdmissionFact).where(
            CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value,
            CalibratedAdmissionFact.id != fact.id,
        )
        if fact.school_code:
            related_stmt = related_stmt.where(
                (
                    (CalibratedAdmissionFact.school_code == fact.school_code)
                    & (CalibratedAdmissionFact.campus == (fact.campus or ""))
                )
                | (CalibratedAdmissionFact.school_name == fact.school_name)
            )
        else:
            related_stmt = related_stmt.where(CalibratedAdmissionFact.school_name == fact.school_name)
        related_rows = list((await self.session.execute(related_stmt)).scalars().all())
        related_rows.sort(key=lambda r: (-r.reference_year, 0 if r.admission_type == "统招" else 1, r.id))

        outlier_preview = [
            {
                "evidence_id": item["id"],
                "score": item["numeric_min"],
                "raw_value": item["raw_value"],
                "platform": item["source_platform"],
                "platform_label": item["source_platform_label"],
                "publisher": item["publisher"],
            }
            for item in serialized_raw
            if item["is_outlier"]
        ]
        fact_summary = _serialize_fact_summary(fact, outlier_preview=outlier_preview)
        fact_summary.update(
            {
                "applicability_conditions": dict(fact.applicability_conditions_json or {}),
                "supporting_evidence_ids": list(fact.supporting_evidence_ids_json or []),
                "outlier_evidence_ids": list(fact.outlier_evidence_ids_json or []),
                "published_fact_id": fact.published_fact_id,
                "created_at": _format_iso(fact.created_at),
            }
        )

        return {
            "fact": fact_summary,
            "raw_evidence": serialized_raw,
            "clusters": clusters,
            "audit": {
                "step_audit_log": list(fact.step_audit_log_json or []),
                "cross_validation_checks": raw_checks,
                "cross_validation_checks_list": formatted_checks,
                "conflict_resolution_note": fact.conflict_resolution_note,
            },
            "related_facts": [
                {
                    "id": r.id,
                    "reference_year": r.reference_year,
                    "batch": r.batch,
                    "admission_type": r.admission_type,
                    "metric_type": r.metric_type,
                    "confidence_grade": r.confidence_grade,
                    "confidence_label": CONFIDENCE_GRADE_LABELS.get(r.confidence_grade, r.confidence_grade),
                    "conflict_status": r.conflict_status,
                    "conflict_status_label": CONFLICT_STATUS_LABELS.get(r.conflict_status, r.conflict_status),
                }
                for r in related_rows
            ],
        }

    async def gap_radar(
        self,
        *,
        district: str | None = None,
        gap_type: str | None = None,
        priority: str | None = None,
        admission_type: str = AdmissionType.GENERAL.value,
        reference_year: int = 2026,
        q: str | None = None,
    ) -> dict[str, Any]:
        """Compute district-level summary and per-school prioritized gap queue for targeted collection."""
        cfg = CalibrationConfig()
        adm_filter = (admission_type or AdmissionType.GENERAL.value).strip() or AdmissionType.GENERAL.value
        dist_filter = (district or "").strip()
        gap_filter = (gap_type or "").strip()
        prio_filter = (priority or "").strip().upper()
        q_norm = (q or "").strip().lower()

        empty_filters = {
            "districts": [],
            "admission_types": [adm_filter],
            "reference_years": [reference_year],
            "gap_types": [{"value": key, "label": GAP_TYPE_LABELS[key]} for key in GAP_TYPE_ORDER],
            "priorities": [{"value": key, "label": PRIORITY_LABELS[key]} for key in PRIORITY_ORDER],
        }

        try:
            all_active_stmt = select(CalibratedAdmissionFact).where(
                CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value
            )
            all_active_facts = list((await self.session.execute(all_active_stmt)).scalars().all())

            scope_raw_stmt = select(RawAdmissionEvidence).where(
                RawAdmissionEvidence.reference_year == reference_year,
                RawAdmissionEvidence.admission_type == adm_filter,
                RawAdmissionEvidence.metric_type.in_(
                    [
                        MetricType.CUTOFF_SCORE.value,
                        MetricType.INDIVIDUAL_ADMITTED.value,
                        MetricType.INDIVIDUAL_REJECTED.value,
                    ]
                ),
            )
            scope_raw_rows = list((await self.session.execute(scope_raw_stmt)).scalars().all())
        except OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            return {
                "summary": {
                    "reference_year": reference_year,
                    "admission_type": adm_filter,
                    "citywide_roster_total": CITYWIDE_ROSTER_TOTAL,
                    "total_schools": 0,
                    "calibrated_schools": 0,
                    "grade_distribution": {k: 0 for k in _GRADE_KEYS},
                    "gap_school_count": 0,
                    "no_2026_evidence_count": 0,
                    "single_source_count": 0,
                    "below_b_count": 0,
                    "conflict_or_anomaly_count": 0,
                    "severe_conflict_count": 0,
                    "outlier_school_count": 0,
                    "outlier_evidence_total": 0,
                    "healthy_school_count": 0,
                    "priority_distribution": {k: 0 for k in PRIORITY_ORDER},
                },
                "districts": [],
                "filters": empty_filters,
                "total": 0,
                "items": [],
            }

        available_admission_types = sorted(
            {(f.admission_type or "").strip() for f in all_active_facts if (f.admission_type or "").strip()}
        ) or [adm_filter]
        available_years = sorted({f.reference_year for f in all_active_facts}, reverse=True) or [reference_year]

        target_facts = [
            f
            for f in all_active_facts
            if f.reference_year == reference_year and (f.admission_type or "") == adm_filter
        ]

        # Group raw 2026 cutoff evidence by canonical school identity key.
        raw_by_school_key: dict[str, list[RawAdmissionEvidence]] = {}
        raw_by_id: dict[str, RawAdmissionEvidence] = {}
        for row in scope_raw_rows:
            skey = _school_identity_key(row.school_code, row.school_name, row.campus)
            raw_by_school_key.setdefault(skey, []).append(row)
            raw_by_id[row.id] = row

        # B_high thresholds from CalibrationConfig (exact parity with Step 5 engine).
        is_general = adm_filter == AdmissionType.GENERAL.value
        b_l2_target = cfg.general_b_high_l2_min if is_general else cfg.other_b_high_l2_min
        b_mixed_l2_target = cfg.general_b_high_mixed_l2_min if is_general else cfg.other_b_high_mixed_l2_min
        b_mixed_n_eff_target = (
            cfg.general_b_high_mixed_n_eff_min if is_general else cfg.other_b_high_mixed_n_eff_min
        )
        b_platforms_target = cfg.b_high_min_platforms

        all_items: list[dict[str, Any]] = []
        district_buckets: dict[str, dict[str, Any]] = {}
        global_grade_dist: dict[str, int] = {k: 0 for k in _GRADE_KEYS}
        global_prio_dist: dict[str, int] = {k: 0 for k in PRIORITY_ORDER}
        global_outlier_ids: set[str] = set()

        for fact in target_facts:
            skey = _school_identity_key(fact.school_code, fact.school_name, fact.campus)
            school_raws = raw_by_school_key.get(skey, [])
            dist_name = (fact.district or "未分区").strip() or "未分区"
            effective_status = fact.effective_status or EffectiveStatus.ACTIVE.value
            conflict_status = fact.conflict_status or ConflictStatus.INSUFFICIENT.value
            effective_grade = (
                ConfidenceGrade.D_LOW_LEAD.value
                if effective_status == EffectiveStatus.FROZEN_ANOMALY.value
                else (fact.confidence_grade or ConfidenceGrade.D_LOW_LEAD.value)
            )

            # Extract Step 5 exact cluster/tier details when present in audit log.
            step5_details: dict[str, Any] = {}
            for st in fact.step_audit_log_json or []:
                if isinstance(st, dict) and st.get("step") == 5 and isinstance(st.get("details"), dict):
                    step5_details = st["details"]
                    break

            supporting_ids = {eid for eid in (fact.supporting_evidence_ids_json or []) if isinstance(eid, str)}
            outlier_ids = [eid for eid in (fact.outlier_evidence_ids_json or []) if isinstance(eid, str)]
            for oid in outlier_ids:
                global_outlier_ids.add(oid)

            # Compute tier counts over raw rows.
            l1_raw_cnt = 0
            l2_raw_cnt = 0
            l3_raw_cnt = 0
            l4_raw_cnt = 0
            existing_platforms_set: set[str] = set()
            for r in school_raws:
                eff_tier = r.effective_tier or r.source_tier
                if eff_tier == EvidenceTier.L1.value:
                    l1_raw_cnt += 1
                elif eff_tier == EvidenceTier.L2.value:
                    l2_raw_cnt += 1
                elif eff_tier == EvidenceTier.L3.value:
                    l3_raw_cnt += 1
                else:
                    l4_raw_cnt += 1
                if eff_tier != EvidenceTier.L4.value and not r.is_ai_summary_without_source:
                    existing_platforms_set.add(r.source_platform)

            if "inlier_l2_clusters" in step5_details:
                inlier_l2_clusters = int(step5_details.get("inlier_l2_clusters") or 0)
            elif school_raws:
                inlier_l2_clusters = sum(
                    1
                    for r in school_raws
                    if (r.effective_tier or r.source_tier) == EvidenceTier.L2.value
                    and (not supporting_ids or r.id in supporting_ids)
                )
            else:
                inlier_l2_clusters = (
                    int(fact.independent_cluster_count or 0)
                    if fact.highest_evidence_tier == EvidenceTier.L2.value
                    else 0
                )

            n_eff = round(
                float(
                    step5_details.get("inlier_non_marketing_n_eff")
                    if "inlier_non_marketing_n_eff" in step5_details
                    else (fact.effective_independent_samples or 0.0)
                ),
                2,
            )
            platform_count = int(
                step5_details.get("inlier_non_marketing_platforms")
                if "inlier_non_marketing_platforms" in step5_details
                else (fact.independent_platform_count or 0)
            )
            cluster_count = int(fact.independent_cluster_count or 0)
            raw_post_count = int(fact.raw_post_count or 0)
            outlier_count = len(outlier_ids)

            raw_checks = dict(fact.cross_validation_checks_json or {})
            failed_checks = [
                k for k, v in raw_checks.items() if isinstance(v, dict) and v.get("status") == "failed"
            ]

            usable_non_l4 = l1_raw_cnt + l2_raw_cnt + l3_raw_cnt
            if school_raws:
                has_usable_2026 = usable_non_l4 > 0
            else:
                has_usable_2026 = raw_post_count > 0 and (
                    n_eff > 0 or effective_grade in (ConfidenceGrade.A_OFFICIAL.value, ConfidenceGrade.B_HIGH.value)
                )

            is_no_2026 = not has_usable_2026
            is_healthy_grade = effective_grade in (
                ConfidenceGrade.A_OFFICIAL.value,
                ConfidenceGrade.B_HIGH.value,
            )
            is_severe_conflict = (
                conflict_status
                in (
                    ConflictStatus.BIMODAL_SPLIT.value,
                    ConflictStatus.MAJOR_CONFLICT.value,
                    ConflictStatus.FROZEN_ANOMALY.value,
                )
                or effective_status == EffectiveStatus.FROZEN_ANOMALY.value
                or len(failed_checks) > 0
            )
            is_conflict_or_outlier = is_severe_conflict or outlier_count > 0
            is_single_source = (
                (not is_no_2026)
                and (not is_healthy_grade)
                and (cluster_count <= 1 or platform_count <= 1)
            )
            is_below_b = not is_healthy_grade

            gap_types: list[str] = []
            if is_no_2026:
                gap_types.append("no_2026_evidence")
            if is_conflict_or_outlier:
                gap_types.append("conflict_or_outlier")
            if is_single_source:
                gap_types.append("single_source")
            if is_below_b:
                gap_types.append("below_b_threshold")
            if not gap_types:
                gap_types.append("healthy")

            # Exact sample gap to reach B_high.
            if is_healthy_grade:
                l2_needed_direct = 0
                l2_needed_mixed = 0
                n_eff_needed_mixed = 0.0
                platforms_needed = 0
            else:
                l2_needed_direct = max(0, b_l2_target - inlier_l2_clusters)
                l2_needed_mixed = max(0, b_mixed_l2_target - inlier_l2_clusters)
                n_eff_needed_mixed = round(max(0.0, b_mixed_n_eff_target - n_eff), 2)
                platforms_needed = max(0, b_platforms_target - platform_count)

            is_first_batch = fact.batch == "第一批次"
            if is_no_2026:
                primary_gap = "no_2026_evidence"
                priority_level = "P0"
                priority_score = 100 if is_first_batch else 95
            elif (
                conflict_status in (ConflictStatus.FROZEN_ANOMALY.value, ConflictStatus.MAJOR_CONFLICT.value)
                or effective_status == EffectiveStatus.FROZEN_ANOMALY.value
            ):
                primary_gap = "conflict_or_outlier"
                priority_level = "P0"
                priority_score = 92 if is_first_batch else 90
            elif conflict_status == ConflictStatus.BIMODAL_SPLIT.value or len(failed_checks) > 0:
                primary_gap = "conflict_or_outlier"
                priority_level = "P1"
                priority_score = 84 if is_first_batch else 80
            elif is_single_source:
                primary_gap = "single_source"
                priority_level = "P1"
                priority_score = 78 if is_first_batch else 74
            elif outlier_count > 0:
                primary_gap = "conflict_or_outlier"
                priority_level = "P1"
                priority_score = 72 if is_first_batch else 68
            elif is_below_b:
                primary_gap = "below_b_threshold"
                priority_level = "P2"
                priority_score = (
                    50
                    + (6 if is_first_batch else 0)
                    + (6 if conflict_status == ConflictStatus.MINOR_SPREAD.value else 0)
                    + min(6, l2_needed_direct)
                )
            else:
                primary_gap = "healthy"
                priority_level = "OK"
                priority_score = 0

            # Identify missing target collection channels & build concrete next-step actions.
            missing_channels: list[str] = []
            if inlier_l2_clusters < b_l2_target and not is_healthy_grade:
                missing_channels.append("一手L2家长录取截图")
            if "xiaohongshu" not in existing_platforms_set and not is_healthy_grade:
                missing_channels.append("小红书")
            if "douyin" not in existing_platforms_set and not is_healthy_grade:
                missing_channels.append("抖音评论区")
            if "wechat_mp" not in existing_platforms_set and not is_healthy_grade:
                missing_channels.append("本地升学公众号")

            actions: list[str] = []
            if is_no_2026:
                msg = f"紧急补采 {reference_year} 年{adm_filter}线：优先检索小红书/本地公众号/抖音评论区一手家长录取截图（L2）"
                if l4_raw_cnt > 0:
                    msg += f"（当前仅有 {l4_raw_cnt} 条未核实 L4 线索待追溯原帖）"
                actions.append(msg)
            if is_severe_conflict:
                actions.append(
                    "存在多源严重分歧/异常冻结待核实：核查统招/定转统/分校口径混用，并补采≥2条一手 L2 家长录取截图交叉仲裁"
                )
            elif outlier_count > 0:
                actions.append(
                    f"已自动剔除 {outlier_count} 条异常离群报价，建议补采小红书/抖音评论区一手 L2 家长样本复核区间"
                )
            if is_single_source:
                actions.append(
                    f"当前仅 {platform_count} 个平台 / {cluster_count} 个独立簇，需至少补采 1 个独立平台（如小红书或抖音评论区）交叉印证"
                )
            if is_below_b and not is_no_2026:
                if l2_needed_direct > 0:
                    actions.append(
                        f"缺一手 L2 家长样本：距 B 级直通还差 {l2_needed_direct} 条独立 L2"
                        + (f"（或混合路径差 {l2_needed_mixed} 条 L2 + {n_eff_needed_mixed:.1f} N_eff）" if l2_needed_mixed > 0 or n_eff_needed_mixed > 0 else "")
                    )
                if platforms_needed > 0 and not is_single_source:
                    actions.append(f"还差 {platforms_needed} 个独立平台以满足跨平台门槛")
            if not actions:
                actions.append("已达高置信标准，保持常规监控即可")

            outlier_preview = []
            for oid in outlier_ids:
                orow = raw_by_id.get(oid)
                if orow is not None:
                    outlier_preview.append(
                        {
                            "evidence_id": orow.id,
                            "score": orow.numeric_min,
                            "platform": orow.source_platform,
                            "platform_label": PLATFORM_LABELS.get(orow.source_platform, orow.source_platform),
                        }
                    )

            view = build_school_guardrail(
                fact,
                school_name=fact.school_name,
                school_code=fact.school_code or None,
                campus=fact.campus or None,
                region=fact.admission_unit or fact.city,
                fallback_year=fact.reference_year,
                fallback_admission_type=fact.admission_type,
                fallback_full_mark=fact.score_full_mark,
                context="school_detail",
            )

            item = {
                "fact_id": fact.id,
                "school_id": fact.school_id,
                "school_code": fact.school_code or "",
                "school_name": fact.school_name,
                "campus": fact.campus or "本部",
                "district": dist_name,
                "plan_district": fact.plan_district or dist_name,
                "batch": fact.batch,
                "reference_year": fact.reference_year,
                "admission_type": fact.admission_type,
                "confidence_grade": effective_grade,
                "confidence_label": CONFIDENCE_GRADE_LABELS.get(effective_grade, effective_grade),
                "effective_status": effective_status,
                "effective_status_label": EFFECTIVE_STATUS_LABELS.get(effective_status, effective_status),
                "conflict_status": conflict_status,
                "conflict_status_label": CONFLICT_STATUS_LABELS.get(conflict_status, conflict_status),
                "display_score_text": view.display_score_text,
                "display_value_mode": view.display_value_mode,
                "dispersion_metric": round(float(fact.dispersion_metric), 2)
                if fact.dispersion_metric is not None
                else None,
                "raw_post_count": raw_post_count,
                "effective_independent_samples": n_eff,
                "independent_platform_count": platform_count,
                "independent_cluster_count": cluster_count,
                "inlier_l2_clusters": inlier_l2_clusters,
                "tier_counts": {
                    "L1": l1_raw_cnt,
                    "L2": l2_raw_cnt,
                    "L3": l3_raw_cnt,
                    "L4": l4_raw_cnt,
                },
                "existing_platforms": sorted(existing_platforms_set),
                "existing_platform_labels": [
                    PLATFORM_LABELS.get(p, p) for p in sorted(existing_platforms_set)
                ],
                "missing_channels": missing_channels,
                "outlier_evidence_count": outlier_count,
                "outlier_preview": outlier_preview,
                "failed_checks": failed_checks,
                "l2_needed_for_b_high": l2_needed_direct,
                "l2_needed_for_b_mixed": l2_needed_mixed,
                "n_eff_needed_for_b_mixed": n_eff_needed_mixed,
                "platforms_needed_for_b_high": platforms_needed,
                "gap_types": gap_types,
                "gap_type_labels": [GAP_TYPE_LABELS.get(g, g) for g in gap_types],
                "primary_gap_type": primary_gap,
                "primary_gap_label": GAP_TYPE_LABELS.get(primary_gap, primary_gap),
                "priority_level": priority_level,
                "priority_label": PRIORITY_LABELS.get(priority_level, priority_level),
                "priority_score": priority_score,
                "recommended_actions": actions,
                "recommended_action_summary": "；".join(actions),
            }
            all_items.append(item)

            # Accumulate global & district stats (unfiltered so district radar stays complete).
            global_grade_dist[effective_grade] = global_grade_dist.get(effective_grade, 0) + 1
            global_prio_dist[priority_level] = global_prio_dist.get(priority_level, 0) + 1

            bucket = district_buckets.setdefault(
                dist_name,
                {
                    "district": dist_name,
                    "total_schools": 0,
                    "calibrated_schools": 0,
                    "grade_distribution": {k: 0 for k in _GRADE_KEYS},
                    "gap_school_count": 0,
                    "no_2026_evidence_count": 0,
                    "single_source_count": 0,
                    "below_b_count": 0,
                    "conflict_or_anomaly_count": 0,
                    "severe_conflict_count": 0,
                    "outlier_school_count": 0,
                    "outlier_evidence_count": 0,
                    "healthy_school_count": 0,
                    "p0_count": 0,
                    "p1_count": 0,
                    "p2_count": 0,
                    "_n_eff_sum": 0.0,
                },
            )
            bucket["total_schools"] += 1
            bucket["calibrated_schools"] += 1
            bucket["grade_distribution"][effective_grade] = (
                bucket["grade_distribution"].get(effective_grade, 0) + 1
            )
            if is_no_2026:
                bucket["no_2026_evidence_count"] += 1
            if is_single_source:
                bucket["single_source_count"] += 1
            if is_below_b:
                bucket["below_b_count"] += 1
            if is_conflict_or_outlier:
                bucket["conflict_or_anomaly_count"] += 1
            if is_severe_conflict:
                bucket["severe_conflict_count"] += 1
            if outlier_count > 0:
                bucket["outlier_school_count"] += 1
                bucket["outlier_evidence_count"] += outlier_count
            if primary_gap == "healthy":
                bucket["healthy_school_count"] += 1
            else:
                bucket["gap_school_count"] += 1
            if priority_level == "P0":
                bucket["p0_count"] += 1
            elif priority_level == "P1":
                bucket["p1_count"] += 1
            elif priority_level == "P2":
                bucket["p2_count"] += 1
            bucket["_n_eff_sum"] += n_eff

        # Finalize district summaries sorted by P0+P1 urgency descending, then total schools descending.
        districts_list: list[dict[str, Any]] = []
        for dist_name, b in district_buckets.items():
            total_s = b["total_schools"]
            avg_n_eff = round(b["_n_eff_sum"] / total_s, 2) if total_s else 0.0
            gap_rate = round(b["gap_school_count"] / total_s, 4) if total_s else 0.0
            entry = {k: v for k, v in b.items() if not k.startswith("_")}
            entry["avg_n_eff"] = avg_n_eff
            entry["gap_rate"] = gap_rate
            districts_list.append(entry)

        districts_list.sort(
            key=lambda d: (
                -d["p0_count"],
                -d["p1_count"],
                -d["conflict_or_anomaly_count"],
                -d["total_schools"],
                d["district"],
            )
        )

        # Apply item-level filters.
        filtered_items: list[dict[str, Any]] = []
        for item in all_items:
            if dist_filter and item["district"] != dist_filter:
                continue
            if gap_filter and gap_filter not in item["gap_types"]:
                continue
            if prio_filter and item["priority_level"] != prio_filter:
                continue
            if q_norm:
                haystack = (
                    f"{item['school_name']} {item['school_code']} {item['campus']} "
                    f"{item['district']} {item['recommended_action_summary']}"
                ).lower()
                if q_norm not in haystack:
                    continue
            filtered_items.append(item)

        filtered_items.sort(
            key=lambda item: (
                -item["priority_score"],
                0 if item["batch"] == "第一批次" else 1,
                item["effective_independent_samples"],
                item["district"],
                item["school_code"],
                item["school_name"],
            )
        )

        summary = {
            "reference_year": reference_year,
            "admission_type": adm_filter,
            "citywide_roster_total": CITYWIDE_ROSTER_TOTAL,
            "total_schools": len(all_items),
            "calibrated_schools": len(all_items),
            "grade_distribution": global_grade_dist,
            "gap_school_count": sum(1 for item in all_items if item["primary_gap_type"] != "healthy"),
            "no_2026_evidence_count": sum(1 for item in all_items if "no_2026_evidence" in item["gap_types"]),
            "single_source_count": sum(1 for item in all_items if "single_source" in item["gap_types"]),
            "below_b_count": sum(1 for item in all_items if "below_b_threshold" in item["gap_types"]),
            "conflict_or_anomaly_count": sum(
                1 for item in all_items if "conflict_or_outlier" in item["gap_types"]
            ),
            "severe_conflict_count": sum(
                1
                for item in all_items
                if item["conflict_status"]
                in (
                    ConflictStatus.BIMODAL_SPLIT.value,
                    ConflictStatus.MAJOR_CONFLICT.value,
                    ConflictStatus.FROZEN_ANOMALY.value,
                )
                or item["effective_status"] == EffectiveStatus.FROZEN_ANOMALY.value
                or bool(item["failed_checks"])
            ),
            "outlier_school_count": sum(1 for item in all_items if item["outlier_evidence_count"] > 0),
            "outlier_evidence_total": len(global_outlier_ids),
            "healthy_school_count": sum(1 for item in all_items if item["primary_gap_type"] == "healthy"),
            "priority_distribution": global_prio_dist,
        }

        return {
            "summary": summary,
            "districts": districts_list,
            "filters": {
                "districts": sorted(district_buckets.keys()),
                "admission_types": available_admission_types,
                "reference_years": available_years,
                "gap_types": [{"value": key, "label": GAP_TYPE_LABELS[key]} for key in GAP_TYPE_ORDER],
                "priorities": [{"value": key, "label": PRIORITY_LABELS[key]} for key in PRIORITY_ORDER],
            },
            "total": len(filtered_items),
            "items": filtered_items,
        }
