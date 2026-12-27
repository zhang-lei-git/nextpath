"""Read-only operations dashboard query service for P1 evidence & calibration."""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.services.evidence_calibration.guardrails import (
    CONFIDENCE_GRADE_LABELS,
    build_school_guardrail,
)
from app.services.evidence_calibration.schemas import (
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


def _school_identity_key(
    school_code: str | None,
    school_name: str,
    campus: str | None,
) -> str:
    code = (school_code or "").strip()
    if code:
        return code
    return f"{school_name.strip()}|{(campus or '').strip()}"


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

        # Load other non-superseded facts for the same school (e.g. 统招 vs 定转统).
        related_stmt = select(CalibratedAdmissionFact).where(
            CalibratedAdmissionFact.effective_status != EffectiveStatus.SUPERSEDED.value,
            CalibratedAdmissionFact.id != fact.id,
        )
        if fact.school_code:
            related_stmt = related_stmt.where(
                (CalibratedAdmissionFact.school_code == fact.school_code)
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
