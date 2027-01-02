from dataclasses import dataclass, replace
from datetime import date
from math import sqrt
from typing import Protocol

from app.domain.schemas import AdmissionReport, ExamOutcomeScenario, Forecast, ForecastScenario, TargetComparison
from app.services.annual_distribution import AnnualDistributionModel, AnnualDistributionProjection
from app.services.commuter_zone import (
    commuter_rank_penalty,
    resolve_preferred_zones,
)
from app.services.junior_school_tier_prior import (
    estimate_junior_tier_prior,
    match_junior_school_tier,
)
from app.services.published_reference_data import PublishedReferenceData
from app.services.position_engine import CalibrationPoint, PositionEngine
from app.services.position_fusion import FusedPosition, PositionFusionEngine
from app.services.scoring_scheme import ScoreBridgeModel, ScoreBridgeResult, scoring_scheme_for_region
from app.services.school_boundary import SchoolAdmissionObservation, SchoolBoundary, SchoolBoundaryModel


PHYSICAL_EDUCATION_FULL_MARK = 60
DEFAULT_ACADEMIC_FULL_MARK = 580
FORECAST_CONTRACT = 'two-groups-score-rank-v11'
PUBLIC_CONTROL_LINE_WARNING = (
    "当前分数紧贴或低于往年普高控制线参考，存在滑出普高线风险，"
    "建议同步了解综合高中、民办或职普融通等多元升学路径。"
)
JUMP_PROGRESS_REMINDER = (
    "本次成绩较前几次进步明显，建议结合下一次模考确认稳定后再调高冲刺目标"
)


@dataclass(frozen=True)
class PredictionInput:
    """A snapshot of information available on the day of a mock examination."""

    total_score: float
    class_rank: int | None
    target_school: str | None
    junior_school: str | None = None
    trend_delta: float | None = None
    grade_rank: int | None = None
    grade_size: int | None = None
    assessment_stage: str | None = None
    total_full_mark: float | None = None
    physical_score: float | None = None
    score_includes_pe: bool = False
    analysis_year: int | None = None
    analysis_date: date | None = None
    subject_scores: dict[str, float] | None = None
    score_history: tuple[tuple[float, float | None, int], ...] = ()
    rank_history: tuple[tuple[int, int], ...] = ()
    stable_rank_score_anchor: float | None = None
    class_type_standard: str | None = None
    calibration_level: str | None = None
    admission_region: str = "西安城六区"
    junior_rank_range: tuple[int, int] | None = None
    junior_rank_size: int | None = None
    district_rank: int | None = None
    preferred_zones: tuple[str, ...] = ()


class PredictionEngine(Protocol):
    def predict(self, input_data: PredictionInput) -> Forecast: ...
    def build_report(self, input_data: PredictionInput) -> AdmissionReport: ...


class BaselinePredictionEngine:
    """Pre-exam forecast built only from past, published reference data.

    A mock examination is not an admission result.  The engine therefore starts with
    the student's local percentile when it is available, includes PE as a 60-point
    component unless the actual result has been entered, and maps both sides to historical
    admission percentiles.  It never reads a rank table from the analysis year.
    """

    version = "historical-preexam-2026.5"

    def __init__(
        self,
        reference_data: PublishedReferenceData | None = None,
        position_parameters: dict | None = None,
        model_version: str | None = None,
        annual_distribution_parameters: dict | None = None,
        annual_distribution_version: str | None = None,
        school_boundary_parameters: dict | None = None,
        school_boundary_version: str | None = None,
        calibration_points: tuple[CalibrationPoint, ...] = (),
    ) -> None:
        self.reference_data = reference_data
        self.position_parameters = position_parameters or {}
        self.calibration_points = calibration_points
        self.score_bridge = ScoreBridgeModel()
        self.position_fusion = PositionFusionEngine(self.position_parameters)
        self.annual_distribution = AnnualDistributionModel(
            annual_distribution_parameters, annual_distribution_version
        )
        self.school_boundary = SchoolBoundaryModel(school_boundary_parameters)
        self.school_boundary_version = school_boundary_version or self.school_boundary.version
        if model_version:
            self.version = model_version

    def predict(self, input_data: PredictionInput) -> Forecast:
        annual_curve = self._annual_curve(input_data)
        historical_base = self.reference_data.candidate_count if self.reference_data else None
        target_base = annual_curve.candidate_count if annual_curve else historical_base
        if not annual_curve and self._requires_compatible_curve:
            target_base = None
        current_total = self._projected_total_range(input_data)
        current_bridge = self._score_bridge(input_data, current_total)
        # The observed examination remains the current group's score fact.
        level_total = current_total
        level_percentiles, level_center = self._score_channel_percentiles(
            current_bridge, level_total, annual_curve, is_projection=False
        )
        level_score = self.position_fusion.score_channel(
            level_percentiles,
            junior_school=input_data.junior_school,
            assessment_stage=input_data.assessment_stage,
            apply_difficulty=False,
            center_override=level_center,
        )
        level_rank = self.position_fusion.rank_channel(grade_rank=input_data.grade_rank, grade_size=input_data.grade_size,
            candidate_count=target_base, calibration_points=self.calibration_points)
        if not (input_data.grade_rank and input_data.grade_size):
            level_rank = self._estimated_grade_channel(input_data, target_base)
        if level_rank and level_rank.method != 'junior_school_calibration':
            level_rank = None
        if getattr(self.reference_data, 'candidate_count_confidence', '') == 'rank_coordinate_only':
            level_rank = None  # local calibration needs an actual cohort denominator
        current_position = self.position_fusion.fuse(level_score, level_rank)
        # Current total is the observed score; its rank interval is estimated separately.

        matched_junior = match_junior_school_tier(input_data.junior_school)
        junior_tier_code = matched_junior.tier if matched_junior else None
        has_valid_district_rank = bool(
            input_data.district_rank is not None
            and target_base
            and 0 < input_data.district_rank <= target_base
        )

        projected_total, projection_extra_reasons = self._reasonable_total_range_details(input_data, current_total)
        raw_projected_total = projected_total
        bridge = self._score_bridge(input_data, projected_total)
        raw_score_percentile, projected_center = self._score_channel_percentiles(
            bridge, projected_total, annual_curve, is_projection=True
        )
        score_channel = self.position_fusion.score_channel(
            raw_score_percentile,
            junior_school=input_data.junior_school,
            assessment_stage=input_data.assessment_stage,
            apply_difficulty=False,
            center_override=projected_center,
        )
        projected_grade_rank, projected_grade_size = self._projected_grade_position(input_data)
        rank_channel = self.position_fusion.rank_channel(
            grade_rank=projected_grade_rank,
            grade_size=projected_grade_size,
            candidate_count=target_base,
            calibration_points=self.calibration_points,
        )
        if not (projected_grade_rank and projected_grade_size):
            rank_channel = self._estimated_grade_channel(input_data, target_base)
        if rank_channel and rank_channel.method != 'junior_school_calibration':
            rank_channel = None
        if getattr(self.reference_data, 'candidate_count_confidence', '') == 'rank_coordinate_only':
            rank_channel = None

        tier_prior = None
        safe_center_override: int | None = None
        if has_valid_district_rank:
            # Valid district_rank bypasses junior school tier prior and anchors directly as district exam.
            assert input_data.district_rank is not None and target_base is not None
            district_center_pct = round(min(99.9, max(0.1, input_data.district_rank / target_base * 100.0)), 2)
            district_band_pp = float(self.position_parameters.get("district_rank_tolerance_pp", 2.0))
            district_pct_low = round(max(0.1, district_center_pct - district_band_pp), 2)
            district_pct_high = round(min(99.9, district_center_pct + district_band_pp), 2)
            district_position = FusedPosition(
                percentile_range=(district_pct_low, district_pct_high),
                center=district_center_pct,
                method="district_rank",
                confidence="high",
            )
            current_position = district_position
            fused_position = district_position
            projection_basis = "district_rank"
            joint_total = annual_curve.score_range_for_percentiles(district_position.percentile_range) if annual_curve else None
            if joint_total:
                projected_total = joint_total
                bridge = self._score_bridge(input_data, projected_total)
        else:
            # Rank evidence may move the reasonable projection only through the
            # target-year curve, so the displayed score and rank always move together.
            fused_position = self.position_fusion.fuse(score_channel, None)
            if fused_position.percentile_range:
                joint_total = annual_curve.score_range_for_percentiles(fused_position.percentile_range) if annual_curve else None
                if joint_total:
                    projected_total = joint_total
            if rank_channel:
                fused_position = self.position_fusion.fuse(score_channel, rank_channel)
                joint_total = annual_curve.score_range_for_percentiles(fused_position.percentile_range) \
                    if annual_curve and fused_position.percentile_range else None
                if joint_total:
                    projected_total = joint_total
                    bridge = self._score_bridge(input_data, projected_total)
            if rank_channel and len(input_data.rank_history) >= 2:
                # A stable school percentile anchors regional position even if everyone's scores rise.
                fused_position = self.position_fusion.fuse(None, rank_channel)
                joint_total = annual_curve.score_range_for_percentiles(fused_position.percentile_range) if annual_curve else None
                if joint_total: projected_total = joint_total
            if self.position_parameters.get('paired_score_profile') and not annual_curve:
                projected_total = raw_projected_total

            has_mature_calibration = bool(rank_channel is not None or self.position_parameters.get('paired_score_profile'))
            if has_mature_calibration:
                projection_basis = "paired_calibration"
            else:
                if target_base and getattr(self.reference_data, 'candidate_count_confidence', '') != 'rank_coordinate_only':
                    tier_prior = estimate_junior_tier_prior(
                        junior_school=input_data.junior_school,
                        class_type_standard=input_data.class_type_standard,
                        grade_rank=input_data.grade_rank,
                        grade_size=input_data.grade_size,
                        class_rank=input_data.class_rank,
                    )
                if tier_prior is not None and target_base:
                    projection_basis = "junior_school_tier_prior"
                    fused_position = FusedPosition(
                        percentile_range=(tier_prior.pct_low, tier_prior.pct_high),
                        center=tier_prior.pct_center,
                        method="junior_school_tier_prior",
                        confidence="medium",
                    )
                    safe_center_override = round(tier_prior.pct_safe_conservative / 100.0 * target_base)
                    joint_total = annual_curve.score_range_for_percentiles(fused_position.percentile_range) if annual_curve else None
                    if joint_total:
                        projected_total = joint_total
                        bridge = self._score_bridge(input_data, projected_total)
                else:
                    projection_basis = "score_baseline"

        percentile_range, method = fused_position.percentile_range, fused_position.method
        rank_range = self._project_rank_range(percentile_range, target_base)
        current_percentile = fused_position.center
        if (self._is_score_space_v2 or projection_basis in ("junior_school_tier_prior", "district_rank")) and current_percentile is not None and target_base:
            current_rank = round(current_percentile / 100 * target_base)
        else:
            current_rank = round(sum(rank_range) / 2) if rank_range != (0, 0) else None
        target = self._find_school_reference(input_data.target_school)
        target_boundary = self._school_boundary(input_data.target_school, target_base, target_year=input_data.analysis_year)
        historical_target_rank = self._rank_for_score(target[1]) if target and not self._requires_compatible_curve else None
        target_percentile = (
            round(sum(target_boundary.percentile_range) / 2, 2)
            if target_boundary
            else self._rank_percentile(historical_target_rank) if historical_target_rank else None
        )
        target_rank = (
            round(sum(target_boundary.rank_range) / 2)
            if target_boundary
            else round(target_percentile / 100 * target_base) if target_percentile is not None and target_base else None
        )
        target_percentile_gap = (
            round(max(0, current_percentile - target_percentile), 2)
            if current_percentile is not None and target_percentile is not None else None
        )
        target_rank_gap = (
            max(0, current_rank - target_rank)
            if current_rank is not None and target_rank is not None else None
        )
        current_snapshot = self._scenario(
            title="当前现状",
            total_range=level_total,
            total_full_mark=self._total_full_mark(input_data),
            position=current_position,
            candidate_count=target_base,
            target_percentile=target_percentile,
            target_rank=target_rank,
            summary=(
                "按本次全区统考名次定位择校参考。"
                if projection_basis == "district_rank"
                else "按本次成绩与可用校内位置形成当前择校参考。"
            ),
        )
        reasonable_projection = self._scenario(
            title="合理预测",
            total_range=projected_total,
            total_full_mark=self._total_full_mark(input_data),
            position=fused_position,
            candidate_count=target_base,
            target_percentile=target_percentile,
            target_rank=target_rank,
            summary=(
                "按本次全区统考名次定位择校参考。"
                if projection_basis == "district_rank"
                else "结合所在初中的升学水平与校内位置综合预估城六区参考范围。"
                if projection_basis == "junior_school_tier_prior"
                else self._projection_summary(input_data)
            ),
        )
        if input_data.stable_rank_score_anchor is not None:
            reasonable_projection.parent_reasons.append('近期可比考试的年级排名接近，预估参考这段时间的表现，减少单场卷面分波动的影响。')
        for reason in projection_extra_reasons:
            if reason not in reasonable_projection.parent_reasons:
                reasonable_projection.parent_reasons.append(reason)

        prediction_level = self._prediction_level(input_data, annual_curve)
        if getattr(self.reference_data, 'candidate_count_confidence', '') == 'rank_coordinate_only':
            prediction_level = 'basic'
            current_snapshot.range_usable = False
            reasonable_projection.range_usable = False
        current_snapshot.clarity = self._clarity(input_data)
        reasonable_projection.clarity = self._clarity(input_data)
        lowest_school_percentile = self._lowest_public_school_percentile(target_base)
        current_snapshot.school_scope = self._school_scope(
            current_snapshot.current_percentile, current_snapshot.position_available, lowest_school_percentile
        )
        reasonable_projection.school_scope = self._school_scope(
            reasonable_projection.current_percentile, reasonable_projection.position_available, lowest_school_percentile
        )
        for scenario in (current_snapshot, reasonable_projection):
            if scenario.position_available and scenario.estimated_percentile_range:
                low_scope = self._school_scope(scenario.estimated_percentile_range[0], True, lowest_school_percentile)
                high_scope = self._school_scope(scenario.estimated_percentile_range[1], True, lowest_school_percentile)
                if low_scope != high_scope:
                    scenario.school_scope = f"{low_scope}至{high_scope}参考范围"
            if scenario.position_available:
                scenario.representative_schools = self._representative_schools(scenario.estimated_rank_range, target_base)
            scenario.school_discovery_message = self._school_discovery_message(scenario)
            if not scenario.position_available:
                coverage_note = self._outside_reference_note(scenario.total_range, annual_curve)
                if coverage_note:
                    scenario.school_discovery_message = coverage_note + "可以先按学校名称查看历年资料。"
                    scenario.parent_reasons.append(coverage_note)
            if scenario.position_available and not scenario.range_usable:
                scenario.parent_reasons.append("可以先了解这些学校，后续模考成绩和招生信息更新后，再细化匹配关系。")
        control_line_score = self._resolve_public_control_line_score(self._total_full_mark(input_data))
        control_line_buffer = float(self.position_parameters.get("public_control_line_buffer_points", 3.0))
        effective_preferred_zones, inferred_commuter_zones = (
            resolve_preferred_zones(
                input_data.preferred_zones,
                target_school=input_data.target_school,
                junior_school=input_data.junior_school,
            )
            if input_data.admission_region in ("西安", "西安城六区")
            else ([], [])
        )
        for scenario in (current_snapshot, reasonable_projection):
            if scenario.position_available:
                use_true_center = (
                    self._is_score_space_v2
                    or self._is_center_gap_v2
                    or projection_basis in ("junior_school_tier_prior", "district_rank")
                )
                true_center_rank = (
                    round(scenario.current_percentile / 100 * target_base)
                    if use_true_center and scenario.current_percentile is not None and target_base
                    else None
                )
                scenario_safe_center = (
                    safe_center_override
                    if scenario is reasonable_projection and safe_center_override is not None
                    else None
                )
                scenario_center_score = (
                    (float(scenario.total_range[0]) + float(scenario.total_range[1])) / 2.0
                    if scenario.total_range
                    else None
                )
                scenario.school_candidates, scenario.school_fit = self._school_recommendations(
                    scenario.estimated_rank_range,
                    target_base,
                    student_center=true_center_rank,
                    safe_center=scenario_safe_center,
                    target_year=input_data.analysis_year,
                    preferred_zones=effective_preferred_zones,
                    center_score=scenario_center_score,
                    total_full_mark=scenario.total_full_mark or self._total_full_mark(input_data),
                )
                if self._is_near_or_below_control_line(
                    scenario.total_range,
                    control_line_score=control_line_score,
                    buffer_points=control_line_buffer,
                ):
                    self._apply_control_line_tier_cap(scenario)
                scenario.school_tiers = self._limit_school_tiers(scenario.school_candidates)

        if current_percentile is None:
            tier = "先补全年级位置，再看升学范围"
            coverage_note = self._outside_reference_note(current_total, annual_curve)
            if coverage_note:
                tier = "区域位次暂缺参考"
            position_note = coverage_note or "本次模考成绩已计入体育分，但缺少可换算的历史数据。补全年级排名和年级人数后，系统会先估算校内位置。"
        else:
            tier = self._tier(current_percentile)
            position_note = self._position_note(percentile_range, method, input_data)

        basis = [
            self._historical_basis(),
            self._physical_basis(input_data, current_total),
            self._position_basis(method),
        ]
        missing_inputs = self._missing_inputs(input_data, annual_curve)
        comparison_current_range = current_snapshot.estimated_rank_range if current_snapshot.position_available else (0, 0)
        comparison_projected_range = reasonable_projection.estimated_rank_range if reasonable_projection.position_available else (0, 0)
        current_center_rank = (
            round(current_snapshot.current_percentile / 100 * target_base)
            if (self._is_score_space_v2 or self._is_center_gap_v2 or projection_basis == "district_rank")
            and current_snapshot.current_percentile is not None
            and target_base
            else None
        )
        projected_center_rank = (
            round(reasonable_projection.current_percentile / 100 * target_base)
            if (self._is_score_space_v2 or self._is_center_gap_v2 or projection_basis in ("junior_school_tier_prior", "district_rank"))
            and reasonable_projection.current_percentile is not None
            and target_base
            else None
        )
        has_distinct_views = False
        if (
            projection_basis != "district_rank"
            and current_snapshot.position_available
            and reasonable_projection.position_available
        ):
            cur_pct = current_snapshot.current_percentile
            proj_pct = reasonable_projection.current_percentile
            pct_diff = abs(cur_pct - proj_pct) if (cur_pct is not None and proj_pct is not None) else 0.0
            tiers_diff = current_snapshot.school_tiers != reasonable_projection.school_tiers
            if projection_basis in ("junior_school_tier_prior", "paired_calibration"):
                has_distinct_views = bool(pct_diff >= 1.5 or tiers_diff)
            else:
                has_distinct_views = bool(pct_diff >= 3.0 and tiers_diff)
        target_ref_year, target_ref_score, target_ref_rank, target_ref_full_mark = self._target_reference_metrics(
            input_data.target_school,
            target_base,
            annual_curve,
            target_rank,
            input_data.admission_region,
        )
        student_full_mark = self._total_full_mark(input_data)
        score_scale_compatible = bool(
            target_ref_score is not None
            and target_ref_full_mark is not None
            and student_full_mark is not None
            and abs(float(target_ref_full_mark) - float(student_full_mark)) <= 1.0
        )
        current_center_score = (
            round((current_snapshot.total_range[0] + current_snapshot.total_range[1]) / 2.0, 2)
            if current_snapshot.total_range
            else None
        )
        projected_center_score = (
            annual_curve.score_for_percentile(reasonable_projection.current_percentile)
            if annual_curve and reasonable_projection.current_percentile is not None
            else None
        )
        if projected_center_score is None and reasonable_projection.total_range:
            projected_center_score = round(
                (reasonable_projection.total_range[0] + reasonable_projection.total_range[1]) / 2.0, 2
            )
        target_comparison = self._target_comparison(
            target[0] if target else input_data.target_school,
            target_boundary.rank_range if target_boundary else (target_rank, target_rank) if target_rank else None,
            comparison_current_range,
            comparison_projected_range,
            target_base,
            current_center=current_center_rank,
            projected_center=projected_center_rank,
            reference_year=target_ref_year,
            reference_score=target_ref_score,
            reference_rank=target_ref_rank,
            current_center_score=current_center_score if score_scale_compatible else None,
            projected_center_score=projected_center_score if score_scale_compatible else None,
        )
        exam_outcomes = self._exam_outcomes(
            reasonable_projection, target_base, prediction_level,
            target_boundary.rank_range if target_boundary else None,
            annual_curve,
            control_line_score=control_line_score,
            control_line_buffer=control_line_buffer,
            preferred_zones=effective_preferred_zones,
        )
        school_tiers = reasonable_projection.school_tiers
        forecast_control_warning = (
            reasonable_projection.safety_guardrail_warning
            or current_snapshot.safety_guardrail_warning
        )
        return Forecast(
            tier=tier,
            estimated_rank_range=rank_range,
            target_gap=None,
            confidence=fused_position.confidence,
            basis=basis,
            model_version=self.version,
            reference_year=self._reference_year(),
            current_rank=current_rank,
            target_rank=target_rank,
            target_rank_gap=target_rank_gap,
            position_note=position_note,
            estimated_percentile_range=percentile_range,
            current_percentile=current_percentile,
            target_percentile=target_percentile,
            target_percentile_gap=target_percentile_gap,
            projected_total_range=projected_total,
            historical_equivalent_score_range=bridge.target_equivalent_range if bridge else None,
            score_bridge_method=bridge.method if bridge else None,
            score_bridge_source=bridge.source if bridge else None,
            position_method=method,
            position_channels={
                "score_forecast": {"raw_total_range":raw_projected_total,"calibration":self.position_parameters.get("paired_score_profile"),"joint_total_range":projected_total},
                **({"score": score_channel.as_dict()} if score_channel else {}),
                **({"rank": rank_channel.as_dict()} if rank_channel else {}),
                **(
                    {
                        "junior_tier_prior": {
                            "canonical_school": tier_prior.canonical_school,
                            "tier_code": tier_prior.tier_code,
                            "school_percentile": tier_prior.school_percentile,
                            "pct_range": [tier_prior.pct_low, tier_prior.pct_high],
                            "pct_center": tier_prior.pct_center,
                            "pct_safe_conservative": tier_prior.pct_safe_conservative,
                            "basis_kind": tier_prior.basis_kind,
                            "class_type_applied": tier_prior.class_type_applied,
                        }
                    }
                    if tier_prior is not None
                    else {}
                ),
                **(
                    {"district_rank": {"rank": input_data.district_rank, "candidate_count": target_base}}
                    if projection_basis == "district_rank"
                    else {}
                ),
            },
            position_conflict_pp=fused_position.conflict_pp,
            current_snapshot=current_snapshot,
            reasonable_projection=reasonable_projection,
            exam_outcomes=exam_outcomes,
            prediction_level=prediction_level,
            target_comparison=target_comparison,
            school_tiers=school_tiers,
            missing_inputs=missing_inputs,
            candidate_count_range=annual_curve.candidate_count_range if annual_curve else None,
            candidate_count_confidence=getattr(self.reference_data, 'candidate_count_confidence', None) if self.reference_data else None,
            safety_guardrail_warning=forecast_control_warning,
            projection_basis=projection_basis,
            junior_tier_code=junior_tier_code,
            has_distinct_views=has_distinct_views,
            preferred_commuter_zones=effective_preferred_zones,
            inferred_commuter_zones=inferred_commuter_zones,
        )

    def build_report(self, input_data: PredictionInput) -> AdmissionReport:
        forecast = self.predict(input_data)
        trend_summary = "成绩记录不足两次，暂不分析趋势。" if input_data.trend_delta is None else (
            f"最近两次学科总分变化 {input_data.trend_delta:+.1f} 分；不同试卷先看年级位置，再看分数变化。"
        )
        target = self._find_school_reference(input_data.target_school)
        target_source_label = self._sanitize_parent_source(target[2]) if target else ""
        if forecast.target_comparison and forecast.target_comparison.school_rank_range:
            boundary = forecast.target_comparison.school_rank_range
            target_summary = (
                f"目标 {forecast.target_comparison.school} 的历史录取位置折算到本届约为第 {boundary[0]}–{boundary[1]} 名；"
                f"孩子的综合预估与目标关系为“{forecast.target_comparison.risk}”。"
            )
        elif target and forecast.current_percentile is not None and forecast.target_percentile is not None:
            gap = forecast.target_percentile_gap or 0
            target_summary = (
                f"目标 {target[0]} 在 {self._reference_year()} 年的历史录取位置约为前 {forecast.target_percentile:.1f}%；"
                f"孩子当前预估在前 {forecast.current_percentile:.1f}%，"
                + (f"还需前移约 {gap:.1f} 个百分点。" if gap else "已进入历史参考边界。")
                + f"{target_source_label}。"
            )
        elif target:
            target_summary = f"已记录目标 {target[0]}。待补全年级位置后，才能把孩子的位置与该校历史录取位置进行比较。{target_source_label}。"
        elif input_data.target_school:
            target_summary = f"已记录目标 {input_data.target_school}。这所学校暂缺可比的录取位置。"
        else:
            target_summary = "尚未设定目标高中。先持续记录年级位置，后续可直接比较目标学校的历史录取位置。"

        if target and getattr(self.reference_data, 'candidate_count_confidence', '') == 'rank_coordinate_only':
            target_summary = f"已记录目标 {target[0]}。结合往年录取情况持续比较，后续模考成绩和招生计划更新后，目标差距会重新评估。"

        position = (
            f"按 {self._reference_year()} 年历史数据和本次可得信息，预估处于全区考生前 {forecast.current_percentile:.1f}% 左右"
            if forecast.current_percentile is not None else forecast.position_note or "当前数据不足，暂不输出区域位置。"
        )
        if getattr(self.reference_data, 'candidate_count_confidence', '') == 'rank_coordinate_only':
            low, high = forecast.estimated_rank_range
            position = f"预估全区排名：约第 {low:,}–{high:,} 名。结合往年中考情况估算，后续随模考成绩和招生信息更新。"
        return AdmissionReport(
            headline=f"当前更适合关注：{forecast.tier}",
            current_position=position,
            trend_summary=trend_summary,
            target_summary=target_summary,
            school_context=self._school_context(input_data),
            policy_summary="中考前只使用已经发布的往年政策和数据；当年政策、计划和录取结果发布后再分阶段纳入分析。",
            key_points=basis_with_next_step(forecast.basis),
            data_sources=[
                self._rank_reference_source(),
                forecast.score_bridge_source or "年度计分方案待补充",
                target_source_label if target else "目标校暂缺可比录取资料" if input_data.target_school else "尚未选择目标学校",
            ],
        )

    def _projected_total_range(self, input_data: PredictionInput) -> tuple[float, float]:
        academic_full_mark = self._academic_full_mark(input_data.total_full_mark, input_data.analysis_year)
        academic_score = min(self._academic_score(input_data), academic_full_mark)
        physical_score = input_data.physical_score if input_data.physical_score is not None else PHYSICAL_EDUCATION_FULL_MARK
        total = round(academic_score + physical_score, 2)
        return (total, total)

    def _reasonable_total_range(
        self, input_data: PredictionInput, current_total: tuple[float, float]
    ) -> tuple[float, float]:
        return self._reasonable_total_range_details(input_data, current_total)[0]

    def _reasonable_total_range_details(
        self, input_data: PredictionInput, current_total: tuple[float, float]
    ) -> tuple[tuple[float, float], list[str]]:
        academic_full_mark = self._academic_full_mark(input_data.total_full_mark, input_data.analysis_year)
        physical_score = input_data.physical_score if input_data.physical_score is not None else PHYSICAL_EDUCATION_FULL_MARK
        rates = []
        for history_item in input_data.score_history:
            score, full_mark, year = history_item[:3]
            physical = history_item[3] if len(history_item) > 3 else None
            includes_pe = bool(history_item[4]) if len(history_item) > 4 else False
            history_academic = score - (physical if includes_pe and physical is not None else 0)
            history_full_mark = self._academic_full_mark(full_mark, year)
            if history_full_mark > 0:
                rates.append(min(1, max(0, history_academic / history_full_mark)))
        current_rate = min(1, max(0, self._academic_score(input_data) / academic_full_mark))
        if not rates or abs(rates[-1] - current_rate) > 0.0001:
            rates.append(current_rate)
        profile=self.position_parameters.get('paired_score_profile')
        if profile:
            center=self._academic_score(input_data)+physical_score+float(profile['score_gain'])
            center=min(academic_full_mark+physical_score,max(physical_score,center))
            width=float(profile['residual_points'])
            return (round(max(physical_score,center-width),1),round(min(academic_full_mark+physical_score,center+width),1)), []
        if input_data.stable_rank_score_anchor is not None:
            center = min(academic_full_mark + physical_score, max(physical_score, input_data.stable_rank_score_anchor))
            width = float(self.position_parameters.get('score_projection_range_points', 10.0))
            return (round(max(physical_score, center-width), 1), round(min(academic_full_mark + physical_score, center+width), 1)), []
        if len(rates) < 2:
            return current_total, []

        if self.position_parameters.get("robust_trend_mode") == "median_damped_v2":
            recent_rates = rates[-4:]
            if len(recent_rates) >= 3:
                last_three = recent_rates[-3:]
                weighted_pairs = sorted(zip(last_three, (1.0, 2.0, 2.0)), key=lambda item: item[0])
                cumulative = 0.0
                anchor_rate = weighted_pairs[-1][0]
                for rate_val, weight in weighted_pairs:
                    cumulative += weight
                    if cumulative >= 2.5:
                        anchor_rate = rate_val
                        break
            else:
                anchor_rate = 0.35 * recent_rates[0] + 0.65 * recent_rates[1]
            deltas = sorted(right - left for left, right in zip(recent_rates, recent_rates[1:]))
            median_delta = deltas[len(deltas) // 2] if len(deltas) % 2 == 1 else (deltas[len(deltas) // 2 - 1] + deltas[len(deltas) // 2]) / 2.0
            base_trend_weight = float(self.position_parameters.get("score_projection_trend_weight", 0.6))
            damping = float(self.position_parameters.get("robust_trend_damping", 0.5))
            time_factor = self._remaining_time_factor(input_data)
            trend_points = median_delta * academic_full_mark * base_trend_weight * damping
            max_adjustment = float(self.position_parameters.get("score_projection_max_trend_points", 24.0)) * time_factor
            trend_points = max(-max_adjustment, min(max_adjustment, trend_points))
            difficulty_points = self.position_fusion.score_projection_adjustment(
                input_data.junior_school, input_data.assessment_stage
            )
            raw_center = min(academic_full_mark, max(0.0, anchor_rate * academic_full_mark + trend_points + difficulty_points)) + physical_score
            current_score = (current_total[0] + current_total[1]) / 2.0
            # Floor-anchor at current_total when raw_center < current_total to prevent
            # older lower mock scores from pulling down the current projection center.
            center = max(raw_center, current_score)
            extra_reasons: list[str] = []
            jump_threshold = float(self.position_parameters.get("robust_jump_notice_points", 8.0))
            if current_score - raw_center >= jump_threshold:
                extra_reasons.append(JUMP_PROGRESS_REMINDER)
            sorted_rates = sorted(recent_rates)
            mid = len(sorted_rates) // 2
            med_rate = sorted_rates[mid] if len(sorted_rates) % 2 == 1 else (sorted_rates[mid - 1] + sorted_rates[mid]) / 2.0
            abs_devs = sorted(abs(r - med_rate) for r in recent_rates)
            mad = abs_devs[mid] if len(abs_devs) % 2 == 1 else (abs_devs[mid - 1] + abs_devs[mid]) / 2.0
            mad_points = mad * academic_full_mark * 1.4826
            base_hw = float(self.position_parameters.get("score_channel_half_width_points", 6.0))
            min_hw = float(self.position_parameters.get("score_channel_min_half_width_points", 4.5))
            max_hw = float(self.position_parameters.get("score_channel_max_half_width_points", 10.0))
            effective_time = max(float(self.position_parameters.get("robust_min_time_factor", 0.5)), time_factor)
            half_width = max(min_hw, min(max_hw, (base_hw + 0.5 * mad_points) * sqrt(effective_time)))
            return (
                round(max(physical_score, center - half_width), 1),
                round(min(academic_full_mark + physical_score, center + half_width), 1),
            ), extra_reasons

        recent_rates = rates[-4:]
        deltas = [right - left for left, right in zip(recent_rates, recent_rates[1:])]
        average_delta = sum(deltas) / len(deltas)
        trend_points = average_delta * academic_full_mark * float(
            self.position_parameters.get("score_projection_trend_weight", 0.6)
        )
        time_factor = self._remaining_time_factor(input_data)
        max_adjustment = float(self.position_parameters.get("score_projection_max_trend_points", 24.0)) * time_factor
        trend_points = max(-max_adjustment, min(max_adjustment, trend_points))
        difficulty_points = self.position_fusion.score_projection_adjustment(
            input_data.junior_school, input_data.assessment_stage
        )
        center = min(academic_full_mark, max(0, self._academic_score(input_data) + trend_points + difficulty_points)) + physical_score
        average_rate = sum(recent_rates) / len(recent_rates)
        volatility = sqrt(sum((value - average_rate) ** 2 for value in recent_rates) / len(recent_rates))
        volatility_points = min(
            float(self.position_parameters.get("score_projection_max_volatility_points", 12.0)),
            volatility * academic_full_mark * float(
                self.position_parameters.get("score_projection_volatility_weight", 0.5)
            ),
        )
        half_width = (
            float(self.position_parameters.get("score_projection_range_points", 10.0)) + volatility_points
        ) * sqrt(time_factor)
        return (
            round(max(physical_score, center - half_width), 1),
            round(min(academic_full_mark + physical_score, center + half_width), 1),
        ), []

    def _remaining_time_factor(self, input_data: PredictionInput) -> float:
        if not input_data.analysis_date or not input_data.analysis_year:
            return 1.0
        month = int(self.position_parameters.get("target_exam_month", 6))
        day = int(self.position_parameters.get("target_exam_day", 21))
        exam_date = date(input_data.analysis_year, month, day)
        remaining_days = max(0, (exam_date - input_data.analysis_date).days)
        reference_days = max(1, int(self.position_parameters.get("score_projection_reference_days", 90)))
        minimum = min(1.0, max(0.0, float(self.position_parameters.get("score_projection_min_time_factor", 0.15))))
        return round(max(minimum, min(1.0, remaining_days / reference_days)), 4)

    def _projected_grade_position(self, input_data: PredictionInput) -> tuple[int | None, int | None]:
        if not input_data.grade_rank or not input_data.grade_size:
            return input_data.grade_rank, input_data.grade_size
        history = [rank / size * 100 for rank, size in input_data.rank_history if rank > 0 and size >= rank]
        current = input_data.grade_rank / input_data.grade_size * 100
        if not history or abs(history[-1] - current) > 0.0001:
            history.append(current)
        if len(history) < 2:
            return input_data.grade_rank, input_data.grade_size
        recent = history[-4:]
        trend = sum(right - left for left, right in zip(recent, recent[1:])) / (len(recent) - 1)
        shift = trend * float(self.position_parameters.get("rank_projection_trend_weight", 0.5))
        max_shift = float(self.position_parameters.get("rank_projection_max_shift_pp", 5.0)) * self._remaining_time_factor(input_data)
        shift = max(-max_shift, min(max_shift, shift))
        projected_percentile = min(100, max(0.1, current + shift))
        return max(1, round(projected_percentile / 100 * input_data.grade_size)), input_data.grade_size

    def _estimated_grade_channel(self, inputs, candidate_count):
        if not inputs.junior_rank_range or not inputs.junior_rank_size:
            return None
        bounds = [self.position_fusion.rank_channel(grade_rank=rank, grade_size=inputs.junior_rank_size,
                  candidate_count=candidate_count, calibration_points=self.calibration_points)
                  for rank in inputs.junior_rank_range]
        if any(not bound or bound.method != 'junior_school_calibration' for bound in bounds):
            return None
        low = min(bound.percentile_range[0] for bound in bounds)
        high = max(bound.percentile_range[1] for bound in bounds)
        return replace(bounds[0], center=(low + high) / 2, percentile_range=(low, high), uncertainty_pp=(high - low) / 2)

    @staticmethod
    def _academic_full_mark(total_full_mark: float | None, analysis_year: int | None) -> float:
        scheme = scoring_scheme_for_region("西安城六区", analysis_year) if analysis_year else None
        scheme_academic = scheme.total_full_mark - scheme.counted_subjects.get("pe", 0) if scheme else DEFAULT_ACADEMIC_FULL_MARK
        if total_full_mark is None:
            return scheme_academic
        # 580/760 are accepted for old records created before the form switched
        # to the inclusive total-mark convention.
        return total_full_mark if total_full_mark <= scheme_academic else total_full_mark - PHYSICAL_EDUCATION_FULL_MARK

    @staticmethod
    def _academic_score(input_data: PredictionInput) -> float:
        if not input_data.score_includes_pe:
            return input_data.total_score
        physical_score = input_data.physical_score if input_data.physical_score is not None else PHYSICAL_EDUCATION_FULL_MARK
        return max(0, input_data.total_score - physical_score)

    @staticmethod
    def _total_full_mark(input_data: PredictionInput) -> float:
        scheme = scoring_scheme_for_region(input_data.admission_region, input_data.analysis_year) if input_data.analysis_year else None
        if scheme:
            return scheme.total_full_mark
        if input_data.total_full_mark:
            return input_data.total_full_mark if input_data.total_full_mark > DEFAULT_ACADEMIC_FULL_MARK else input_data.total_full_mark + PHYSICAL_EDUCATION_FULL_MARK
        return DEFAULT_ACADEMIC_FULL_MARK + PHYSICAL_EDUCATION_FULL_MARK

    def _scenario(
        self,
        *,
        title: str,
        total_range: tuple[float, float],
        total_full_mark: float,
        position,
        candidate_count: int | None,
        candidate_count_range: tuple[int, int] | None = None,
        target_percentile: float | None,
        target_rank: int | None,
        summary: str,
    ) -> ForecastScenario:
        percentile_range = position.percentile_range
        # Percentiles were computed on this exact curve/coordinate. Reusing
        # independent min/max denominators here double-counts a shared factor.
        # Absolute ranks retain the existing score-channel uncertainty.
        rank_range = self._project_rank_range(percentile_range, candidate_count)
        if self._is_score_space_v2 and position.center is not None and candidate_count:
            rank = round(position.center / 100 * candidate_count)
        else:
            rank = round(sum(rank_range) / 2) if rank_range != (0, 0) else None
        target_percentile_gap = (
            round(max(0, position.center - target_percentile), 2)
            if position.center is not None and target_percentile is not None else None
        )
        target_rank_gap = max(0, rank - target_rank) if rank is not None and target_rank is not None else None
        return ForecastScenario(
            title=title,
            total_range=total_range,
            total_full_mark=total_full_mark,
            tier=self._tier(position.center) if position.center is not None else "暂缺位置参考",
            estimated_rank_range=rank_range,
            estimated_percentile_range=percentile_range,
            current_percentile=position.center,
            target_percentile_gap=target_percentile_gap,
            target_rank_gap=target_rank_gap,
            summary=summary,
            confidence=position.confidence,
            range_usable=self._range_usable(percentile_range, rank_range, candidate_count),
            position_available=percentile_range is not None and rank_range[0] > 0 and rank_range[1] >= rank_range[0],
            parent_reasons=[summary],
        )

    def _projection_summary(self, input_data: PredictionInput) -> str:
        if len(input_data.score_history) < 2:
            return "成绩记录不足两次，暂以当前成绩作为合理预测。"
        if self.position_fusion.score_projection_adjustment(input_data.junior_school, input_data.assessment_stage):
            return "已结合历次成绩变化和已审核的同校考试难度档案。"
        return "已结合历次成绩观察近期表现；试卷难度差异仍会影响估算范围。"

    @property
    def _is_score_space_v2(self) -> bool:
        return self.position_parameters.get("score_uncertainty_mode") == "score_space_v2"

    @property
    def _is_center_gap_v2(self) -> bool:
        return self.position_parameters.get("fit_mode") == "center_gap_v2"

    def _score_channel_percentiles(
        self,
        bridge: ScoreBridgeResult | None,
        target_total: tuple[float, float],
        annual_curve: AnnualDistributionProjection | None,
        *,
        is_projection: bool,
    ) -> tuple[tuple[float, float] | None, float | None]:
        if self._is_score_space_v2 and annual_curve:
            low_score, high_score = min(target_total), max(target_total)
            center_score = (low_score + high_score) / 2.0
            center_rank = annual_curve.estimate(center_score, self.position_parameters).rank
            if center_rank is None:
                return (None, None) if self._requires_compatible_curve else (self._score_percentile(bridge, target_total, annual_curve), None)
            if is_projection and high_score > low_score:
                if self.position_parameters.get("paired_score_profile"):
                    half_width = (high_score - low_score) / 2.0
                else:
                    min_hw = float(self.position_parameters.get("score_channel_min_half_width_points", 4.5))
                    max_hw = float(self.position_parameters.get("score_channel_max_half_width_points", 10.0))
                    half_width = max(min_hw, min(max_hw, (high_score - low_score) / 2.0))
            else:
                half_width = float(self.position_parameters.get("score_channel_half_width_points", 6.0))
            rank_band = annual_curve.score_range_for_score_band(center_score, half_width)
            if rank_band is not None:
                pct_low = round(max(0.1, rank_band[0] / annual_curve.candidate_count * 100.0), 2)
                pct_high = round(min(99.9, max(pct_low, rank_band[1] / annual_curve.candidate_count * 100.0)), 2)
                true_center = round(min(99.9, max(0.1, center_rank / annual_curve.candidate_count * 100.0)), 2)
                return (pct_low, pct_high), true_center
        return self._score_percentile(bridge, target_total, annual_curve), None

    def _score_percentile(
        self,
        bridge: ScoreBridgeResult | None,
        target_total: tuple[float, float],
        annual_curve: AnnualDistributionProjection | None,
    ) -> tuple[float, float] | None:
        if annual_curve:
            ranks = [annual_curve.estimate(total, self.position_parameters).rank for total in target_total]
            if self._requires_compatible_curve and any(rank is None for rank in ranks):
                return None
            ranks = [rank for rank in ranks if rank is not None]
            if ranks:
                values = [rank / annual_curve.candidate_count * 100 for rank in ranks]
                return (round(max(0.1, min(values)), 2), round(min(99.9, max(values)), 2))
        if self._requires_compatible_curve:
            return None
        if not self.reference_data or not self.reference_data.rank_points or not bridge:
            return None
        ranks = [self._rank_for_score(total) for total in bridge.target_equivalent_range]
        ranks = [rank for rank in ranks if rank is not None]
        if not ranks:
            return None
        base = self.reference_data.candidate_count or self.reference_data.rank_points[-1][1]
        values = [rank / base * 100 for rank in ranks]
        lower, upper = min(values), max(values)
        return (round(max(0.1, lower), 2), round(min(99.9, upper), 2))

    @property
    def _requires_compatible_curve(self) -> bool:
        return (
            self.annual_distribution.parameters.get('require_compatible_curve') is True
            or getattr(self.reference_data, 'require_compatible_curve', False)
        )

    def _outside_reference_note(self, scores, curve: AnnualDistributionProjection | None) -> str | None:
        if not self._requires_compatible_curve or not curve or not scores:
            return None
        minimum, maximum = curve.points[-1][0], curve.points[0][0]
        if min(scores) < minimum or max(scores) > maximum:
            return f"目前的历史分段参考覆盖 {minimum:g}–{maximum:g} 分，这个成绩范围暂缺可换算的区域位次。"
        return None

    def _annual_curve(self, input_data: PredictionInput) -> AnnualDistributionProjection | None:
        if not self.reference_data or not input_data.analysis_year:
            return None
        historical_full_mark = self.reference_data.rank_full_mark
        historical_candidates = self.reference_data.candidate_count
        target_scheme = scoring_scheme_for_region(input_data.admission_region, input_data.analysis_year)
        if not historical_full_mark or not historical_candidates or not target_scheme:
            return None
        coordinate_only = self.reference_data.candidate_count_confidence == 'rank_coordinate_only'
        population_pending = (
            self.reference_data.candidate_count_confidence == 'historical_working_estimate'
            and self.reference_data.target_candidate_count is None
        )
        if self._requires_compatible_curve:
            history_scheme = scoring_scheme_for_region(input_data.admission_region, self.reference_data.reference_year)
            if (coordinate_only or self.reference_data.reference_year >= input_data.analysis_year
                or not history_scheme or history_scheme.total_full_mark != historical_full_mark
                or history_scheme.counted_subjects != target_scheme.counted_subjects):
                return None
        distribution = self.annual_distribution
        if coordinate_only or (population_pending and self._requires_compatible_curve):
            distribution = AnnualDistributionModel(
                {**distribution.parameters, 'candidate_count_multiplier': 1.0}, distribution.version
            )
        projection = distribution.project(
            region="西安",
            target_year=input_data.analysis_year,
            reference_year=self.reference_data.reference_year,
            historical_points=self.reference_data.rank_points,
            historical_full_mark=historical_full_mark,
            historical_candidate_count=historical_candidates,
            target_candidate_count=self.reference_data.target_candidate_count,
            target_candidate_range=self.reference_data.candidate_count_range if self.reference_data.target_candidate_count else None,
            target_full_mark=target_scheme.total_full_mark,
            source_release_id=self.reference_data.release_id,
        )
        return replace(projection, candidate_count_range=None) if projection and (coordinate_only or population_pending) else projection

    @staticmethod
    def _missing_inputs(
        input_data: PredictionInput, annual_curve: AnnualDistributionProjection | None
    ) -> list[str]:
        missing = []
        if not input_data.junior_school:
            missing.append("所在初中")
        if not input_data.grade_rank or not input_data.grade_size:
            missing.append("年级排名")
        if not input_data.class_type_standard or input_data.class_type_standard == "未知":
            missing.append("班型")
        if not annual_curve:
            missing.append("目标年度位置参考")
        return missing

    @staticmethod
    def _prediction_level(
        input_data: PredictionInput, annual_curve: AnnualDistributionProjection | None
    ) -> str:
        if not input_data.analysis_year or input_data.total_full_mark is None:
            return "unavailable"
        if (
            annual_curve
            and input_data.junior_school
            and input_data.grade_rank
            and input_data.grade_size
            and input_data.class_type_standard
            and input_data.class_type_standard != "未知"
        ):
            return "complete"
        return "basic"

    def _target_reference_metrics(
        self,
        school: str | None,
        target_base: int | None,
        annual_curve: AnnualDistributionProjection | None,
        fallback_target_rank: int | None,
        admission_region: str,
    ) -> tuple[int | None, float | None, int | None, float | None]:
        if not school or not self.reference_data:
            return None, None, fallback_target_rank, None
        matches = self._matching_school_references(school)
        unified = [m for m in matches if m.admission_type == '统招' and m.score and m.score > 0]
        candidates = unified or [m for m in matches if m.score and m.score > 0]
        if not candidates:
            return self._reference_year() or None, None, fallback_target_rank, self.reference_data.rank_full_mark
        best = max(candidates, key=lambda m: (m.reference_year, 1 if m.rank else 0))
        ref_year = best.reference_year or self._reference_year() or None
        ref_score = round(float(best.score), 1)
        ref_rank: int | None = None
        if best.rank and best.rank > 0:
            if best.candidate_count and target_base and best.candidate_count != target_base:
                ref_rank = round(best.rank / best.candidate_count * target_base)
            else:
                ref_rank = int(best.rank)
        elif annual_curve and ref_year == self._reference_year():
            est_rank = annual_curve.estimate(ref_score, self.position_parameters).rank
            if est_rank:
                ref_rank = int(est_rank)
        if ref_rank is None and fallback_target_rank is not None:
            ref_rank = int(fallback_target_rank)
        ref_full_mark: float | None = None
        if ref_year == self._reference_year() and self.reference_data.rank_full_mark:
            ref_full_mark = float(self.reference_data.rank_full_mark)
        elif ref_year is not None:
            scheme = scoring_scheme_for_region(admission_region, ref_year)
            if scheme:
                ref_full_mark = float(scheme.total_full_mark)
        return ref_year, ref_score, ref_rank, ref_full_mark

    def _target_comparison(
        self,
        school: str | None,
        school_rank_range: tuple[int, int] | None,
        current_range: tuple[int, int],
        projected_range: tuple[int, int],
        candidate_count: int | None = None,
        *,
        current_center: float | None = None,
        projected_center: float | None = None,
        reference_year: int | None = None,
        reference_score: float | None = None,
        reference_rank: int | None = None,
        current_center_score: float | None = None,
        projected_center_score: float | None = None,
    ) -> TargetComparison | None:
        if not school:
            return None
        if not school_rank_range:
            return TargetComparison(school=school, risk="数据不足")
        school_range = school_rank_range
        current_gap = (
            (current_range[0] - school_range[1], current_range[1] - school_range[0])
            if current_range != (0, 0) else None
        )
        projected_gap = (
            (projected_range[0] - school_range[1], projected_range[1] - school_range[0])
            if projected_range != (0, 0) else None
        )
        current_fit = (
            self._school_fit(current_range, school_range, candidate_count, student_center=current_center)
            if current_gap and candidate_count else None
        )
        projected_fit = (
            self._school_fit(projected_range, school_range, candidate_count, student_center=projected_center)
            if projected_gap and candidate_count else None
        )
        decision = projected_fit if projected_gap else current_fit
        risk = {'safe':'稳妥','match':'匹配','reach':'边界冲刺'}.get(decision[0], '仍有差距') if decision else (
            '仍有差距' if projected_gap or current_gap else '数据不足'
        )
        def relation(fit, gap, student_range):
            if fit:
                return fit[2]
            if gap is None:
                return None
            if sum(student_range) <= sum(school_range):
                return '目前位置已达到目标参考范围'
            return '距目标仍有较大差距' if candidate_count else self._gap_relation(gap)
        resolved_ref_rank = reference_rank if reference_rank is not None else round(sum(school_range) / 2)
        cur_center_rank = (
            current_center
            if current_center is not None
            else (sum(current_range) / 2.0 if current_range != (0, 0) else None)
        )
        proj_center_rank = (
            projected_center
            if projected_center is not None
            else (sum(projected_range) / 2.0 if projected_range != (0, 0) else None)
        )
        current_score_gap = (
            round(reference_score - current_center_score, 1)
            if reference_score is not None and current_center_score is not None
            else None
        )
        projected_score_gap = (
            round(reference_score - projected_center_score, 1)
            if reference_score is not None and projected_center_score is not None
            else None
        )
        current_rank_gap = (
            int(round(cur_center_rank - resolved_ref_rank))
            if cur_center_rank is not None and resolved_ref_rank is not None
            else None
        )
        projected_rank_gap = (
            int(round(proj_center_rank - resolved_ref_rank))
            if proj_center_rank is not None and resolved_ref_rank is not None
            else None
        )
        return TargetComparison(
            school=school,
            school_rank_range=school_range,
            current_gap_rank_range=current_gap,
            projected_gap_rank_range=projected_gap,
            risk=risk,
            current_relation=relation(current_fit, current_gap, current_range),
            projected_relation=relation(projected_fit, projected_gap, projected_range),
            reference_year=reference_year,
            reference_score=reference_score,
            reference_rank=resolved_ref_rank,
            current_score_gap=current_score_gap,
            current_rank_gap=current_rank_gap,
            projected_score_gap=projected_score_gap,
            projected_rank_gap=projected_rank_gap,
        )

    @staticmethod
    def _gap_relation(gap: tuple[int, int]) -> str:
        if gap[1] <= 0:
            return "目前位置已达到目标参考范围"
        if gap[0] <= 0:
            return "有机会冲刺，尚不稳妥"
        if gap[1] - gap[0] > 2000 or gap[1] - gap[0] > sum(gap) / 2:
            return "距离目标仍有较大差距"
        center = round(sum(gap) / 2 / 100) * 100
        return f"还需前移约 {max(100, center):,} 名"

    def _representative_schools(self, ranks, candidate_count):
        """Cover the student's full interval for discovery, separate from tiers."""
        if not self.reference_data or not candidate_count or ranks == (0, 0):
            return []
        nearby = []
        for name in sorted({item.name for item in self.reference_data.school_references}):
            boundary = self._school_boundary(name, candidate_count)
            if boundary:
                distance = max(0, ranks[0] - boundary.rank_range[1], boundary.rank_range[0] - ranks[1])
                if distance == 0:
                    nearby.append((sum(boundary.rank_range) / 2, name))
        selected = []
        for anchor in (ranks[0], sum(ranks) / 2, ranks[1]):
            remaining = [item for item in nearby if item[1] not in selected]
            if remaining:
                selected.append(min(remaining, key=lambda item: (abs(item[0] - anchor), item[1]))[1])
        return selected

    def _school_discovery_message(self, scenario):
        if not scenario.position_available:
            return "先完成升学位置估算，也可以通过学校名称了解高中。"
        if scenario.representative_schools:
            return "可以先了解这些学校，后续随模考成绩和招生信息更新关注范围。"
        if not self.reference_data or not any(item.rank and item.candidate_count for item in self.reference_data.school_references):
            return "该地区的学校录取资料正在补充，可以先按学校名称查看已收录信息。"
        return "这个预估范围内暂未找到对应学校，可扩大范围或按学校名称查找。"

    def _score_bridge(
        self, input_data: PredictionInput, projected_total: tuple[float, float]
    ) -> ScoreBridgeResult | None:
        if not self.reference_data or not input_data.analysis_year:
            return None
        return self.score_bridge.bridge(
            projected_total,
            source_year=input_data.analysis_year,
            target_year=self.reference_data.reference_year,
            subject_scores=input_data.subject_scores,
            as_of_date=input_data.analysis_date,
        )

    def _rank_for_score(self, score: float) -> int | None:
        if not self.reference_data or not self.reference_data.rank_points:
            return None
        return PositionEngine(self.reference_data.rank_points, self.position_parameters, self.calibration_points).estimate(score).rank

    def _rank_percentile(self, rank: int | None) -> float | None:
        base = self.reference_data.candidate_count if self.reference_data else None
        return round(rank / base * 100, 2) if rank and base else None

    @staticmethod
    def _project_rank_range(percentile_range: tuple[float, float] | None, base: int | None) -> tuple[int, int]:
        if not percentile_range or not base:
            return (0, 0)
        return tuple(round(value / 100 * base) for value in percentile_range)

    @staticmethod
    def _tier(percentile: float) -> str:
        if percentile <= 5:
            return "头部高中竞争范围"
        if percentile <= 15:
            return "示范高中竞争范围"
        if percentile <= 35:
            return "优质高中竞争范围"
        return "普通高中竞争范围"

    @staticmethod
    def _school_scope(percentile: float | None, range_usable: bool, lowest_school_percentile: float | None = None) -> str:
        if percentile is None or not range_usable:
            return "学校层次暂时无法判断"
        if percentile <= 3:
            return "头部高中"
        if percentile <= 10:
            return "示范高中"
        if percentile <= 25:
            return "优质普通高中"
        if percentile <= 45:
            return "普通高中中上段"
        if lowest_school_percentile is None or percentile <= lowest_school_percentile:
            return "普通高中"
        if percentile <= min(99.5, lowest_school_percentile + 5):
            return "普通高中录取边界"
        return "普高录取位置仍有差距"

    def _lowest_public_school_percentile(self, candidate_count: int | None) -> float | None:
        if not self.reference_data or not candidate_count:
            return None
        if self._requires_compatible_curve:
            names = {reference.name for reference in self.reference_data.school_references}
            boundaries = [self._school_boundary(name, candidate_count) for name in names]
            centers = [sum(boundary.percentile_range) / 2 for boundary in boundaries if boundary]
            return min(99.5, round(max(centers), 2)) if centers else None
        ranks = [reference.rank for reference in self.reference_data.school_references if reference.rank and reference.rank > 0]
        if not ranks:
            return None
        return min(99.5, round(max(ranks) / candidate_count * 100, 2))

    def _clarity(self, input_data: PredictionInput) -> str:
        # Counts alone do not certify predictive accuracy.
        return "初步估算"

    def _find_school_reference(self, name: str | None) -> tuple[str, float, str] | None:
        if not (self.reference_data and name):
            return None
        match = next(iter(self._matching_school_references(name)), None)
        return (match.name, match.score, match.source) if match else None

    def _matching_school_references(self, name: str):
        normalized = name.replace(" ", "")
        matches = [
            item for item in self.reference_data.school_references
            if item.name.replace(" ", "") == normalized
        ]
        if self._requires_compatible_curve:
            matches = [
                item for item in matches
                if item.reference_year == self.reference_data.reference_year
                and item.admission_type == '统招' and item.school_code and item.campus
                and item.candidate_count == self.reference_data.candidate_count
            ]
        return matches

    def _citywide_plan_ratio(self, ref_year: int | None, target_year: int | None) -> float | None:
        if not self.reference_data or not ref_year or not target_year or ref_year == target_year:
            return None
        plans = getattr(self.reference_data, "school_plans", ()) or ()
        if not plans:
            return None
        by_year: dict[int, dict[tuple[str, str], int]] = {}
        for row in plans:
            year = row.get("year")
            code = row.get("school_code")
            campus = row.get("campus")
            plan = row.get("plan")
            if year in (ref_year, target_year) and code and campus and isinstance(plan, int) and plan > 0:
                by_year.setdefault(year, {})[(code, campus)] = plan
        base_map = by_year.get(ref_year, {})
        target_map = by_year.get(target_year, {})
        common = set(base_map) & set(target_map)
        if len(common) < 10:
            return None
        base_total = sum(base_map[key] for key in common)
        target_total = sum(target_map[key] for key in common)
        return round(target_total / base_total, 6) if base_total > 0 else None

    def _school_boundary(
        self, name: str | None, target_candidate_count: int | None, *, target_year: int | None = None
    ) -> SchoolBoundary | None:
        if not self.reference_data or not name or not target_candidate_count:
            return None
        matches = self._matching_school_references(name)
        verified = [item for item in matches if item.admission_type == '统招' and item.rank and item.candidate_count]
        if verified:
            matches = verified
        identities={(item.school_code,item.campus) for item in matches if item.school_code and item.campus}
        if len(identities)>1:
            return None
        latest_ref_year = max((item.reference_year for item in matches if item.rank and item.candidate_count), default=None)
        citywide_ratio = self._citywide_plan_ratio(latest_ref_year, target_year)
        observations = tuple(
            SchoolAdmissionObservation(
                school=item.name,
                reference_year=item.reference_year,
                rank=item.rank,
                candidate_count=item.candidate_count,
                plan=item.plan,
                previous_year_plan=item.previous_year_plan,
                batch=item.batch,
                anomaly=item.anomaly,
                target_plan=item.target_plan, target_plan_base=item.target_plan_base,
                rank_low=getattr(item, 'rank_low', None),
                rank_high=getattr(item, 'rank_high', None),
                citywide_plan_ratio=citywide_ratio,
            )
            for item in matches
            if item.rank and item.candidate_count
        )
        return self.school_boundary.estimate(
            matches[0].name if matches else name, observations, target_candidate_count
        )

    def _school_tiers(
        self,
        student_rank_range: tuple[int, int],
        target_candidate_count: int | None,
        *,
        student_center: float | None = None,
        target_year: int | None = None,
        preferred_zones: list[str] | tuple[str, ...] = (),
        center_score: float | None = None,
        total_full_mark: float | None = 640.0,
    ) -> dict[str, list[str]]:
        return self._limit_school_tiers(
            self._ranked_school_tiers(
                student_rank_range,
                target_candidate_count,
                student_center=student_center,
                target_year=target_year,
                preferred_zones=preferred_zones,
                center_score=center_score,
                total_full_mark=total_full_mark,
            )
        )

    def _limit_school_tiers(self, candidates: dict[str, list[str]]) -> dict[str, list[str]]:
        limit = max(1, int(self.position_parameters.get("school_tier_display_limit", 5)))
        return {bucket: names[:limit] for bucket, names in candidates.items()}

    def _ranked_school_tiers(
        self,
        student_rank_range: tuple[int, int],
        target_candidate_count: int | None,
        *,
        student_center: float | None = None,
        target_year: int | None = None,
        preferred_zones: list[str] | tuple[str, ...] = (),
        center_score: float | None = None,
        total_full_mark: float | None = 640.0,
    ) -> dict[str, list[str]]:
        return self._school_recommendations(
            student_rank_range,
            target_candidate_count,
            student_center=student_center,
            target_year=target_year,
            preferred_zones=preferred_zones,
            center_score=center_score,
            total_full_mark=total_full_mark,
        )[0]

    def _school_recommendations(
        self,
        student_rank_range,
        target_candidate_count,
        *,
        student_center: float | None = None,
        safe_center: float | None = None,
        target_year: int | None = None,
        preferred_zones: list[str] | tuple[str, ...] = (),
        center_score: float | None = None,
        total_full_mark: float | None = 640.0,
    ):
        candidates: dict[str, list[tuple[float, float, str]]] = {"reach": [], "match": [], "safe": []}
        details = {}
        if not self.reference_data or not target_candidate_count or student_rank_range == (0, 0):
            return {tier: [] for tier in candidates}, details
        for name in sorted({item.name for item in self.reference_data.school_references}):
            boundary = self._school_boundary(name, target_candidate_count, target_year=target_year)
            if not boundary:
                continue
            fit = self._school_fit(
                student_rank_range,
                boundary.rank_range,
                target_candidate_count,
                student_center=student_center,
            )
            if safe_center is not None:
                if fit and fit[0] == "safe":
                    fit = None
                if fit is None:
                    safe_range = (
                        round(safe_center),
                        max(round(safe_center), student_rank_range[1]),
                    )
                    safe_fit = self._school_fit(
                        safe_range,
                        boundary.rank_range,
                        target_candidate_count,
                        student_center=safe_center,
                    )
                    if safe_fit and safe_fit[0] == "safe":
                        fit = safe_fit
            if fit:
                tier, order, label = fit
                penalty = commuter_rank_penalty(
                    name,
                    preferred_zones,
                    center_score=center_score,
                    total_full_mark=total_full_mark,
                )
                candidates[tier].append((order + penalty, order, name))
                details[name] = dict(label=label, rank_range=boundary.rank_range)
                if self._requires_compatible_curve:
                    details[name]['reference_fact_ids'] = [
                        reference.fact_id for reference in self._matching_school_references(name)
                        if reference.rank and reference.fact_id
                    ]
        return {bucket: [name for _, _, name in sorted(items)] for bucket, items in candidates.items()}, details

    def _school_fit(self, student, school, rank_axis, *, student_center=None):
        if self._is_center_gap_v2:
            center = float(student_center) if student_center is not None else sum(student) / 2.0
            school_center = sum(school) / 2.0
            match_r = max(1.0, rank_axis * float(self.position_parameters.get("recommendation_match_pp", 2.2)) / 100.0)
            reach_r = max(match_r, rank_axis * float(self.position_parameters.get("recommendation_reach_pp", 6.0)) / 100.0)
            safe_min_r = max(match_r, rank_axis * float(self.position_parameters.get("recommendation_safe_min_gap_pp", 2.2)) / 100.0)
            safe_max_r = max(safe_min_r, rank_axis * float(self.position_parameters.get("recommendation_safe_window_pp", 8.5)) / 100.0)
            safe_edge_r = max(1.0, rank_axis * float(self.position_parameters.get("recommendation_safe_edge_margin_pp", 1.2)) / 100.0)
            gap = center - school_center
            below_center = school_center - center
            inner_upper_bound = (school[0] + school_center) / 2.0
            edge_margin = inner_upper_bound - center
            if safe_min_r <= below_center <= safe_max_r and edge_margin >= safe_edge_r:
                label = (
                    "备选余量更大"
                    if below_center >= safe_max_r * 0.67
                    else "备选余量较大"
                    if below_center >= safe_min_r + (safe_max_r - safe_min_r) * 0.35
                    else "有一定备选余量"
                )
                return "safe", below_center, label
            if -match_r <= gap <= match_r:
                label = (
                    "接近录取边缘"
                    if gap >= match_r / 3.0
                    else "正常发挥有一定余量"
                    if gap <= -match_r / 3.0
                    else "近期水平基本匹配"
                )
                return "match", abs(gap), label
            if match_r < below_center <= safe_max_r and (below_center < safe_min_r or edge_margin < safe_edge_r):
                # Seamlessly bridge schools sitting between match_r and safe_edge_r into the lower edge
                # of match rather than dropping them into a dead zone or misclassifying them as safe.
                return "match", below_center, "正常发挥有一定余量"
            if match_r < gap <= reach_r and student[0] <= school[1] + match_r * 0.5:
                return "reach", gap, "偏冲 · 接近参考线" if gap <= (match_r + reach_r) / 2.0 else "需要更好的发挥"
            return None
        student_center = sum(student) / 2
        school_center = sum(school) / 2
        match = max(1, rank_axis * float(self.position_parameters.get('recommendation_match_pp', 2.5)) / 100)
        reach = max(match, rank_axis * float(self.position_parameters.get('recommendation_reach_pp', 7)) / 100)
        safe_margin = max(1, rank_axis * float(self.position_parameters.get('recommendation_safe_margin_pp', .5)) / 100)
        safe_window = max(safe_margin, rank_axis * float(self.position_parameters.get('recommendation_safe_window_pp', 9)) / 100)
        gap = student_center - school_center
        margin = school[0] - student[1]
        if safe_margin <= margin <= safe_window:
            label = ('备选余量更大' if margin >= safe_window * .67 else
                     '备选余量较大' if margin >= match else '有一定备选余量')
            return 'safe', margin, label
        if -match <= gap <= match:
            label = '接近录取边缘' if gap >= match / 3 else '正常发挥有一定余量' if gap <= -match / 3 else '近期水平基本匹配'
            return 'match', -gap, label
        # Use an interior point with a bounded gain. Wider uncertainty alone
        # cannot extend the reach window or qualify on a school's loose edge.
        better_rank = student_center - min((student_center - student[0]) / 2, reach)
        if match < gap <= reach and better_rank <= school_center + match / 2:
            return 'reach', gap, '偏冲 · 接近参考线' if gap <= (match + reach) / 2 else '需要更好的发挥'
        return None

    def _resolve_public_control_line_score(self, target_full_mark: float | None) -> float | None:
        """Resolve the regional public high school minimum control line on the target score scale."""
        explicit_param = self.position_parameters.get("public_control_line_score")
        if isinstance(explicit_param, (int, float)) and not isinstance(explicit_param, bool) and float(explicit_param) > 0:
            return float(explicit_param)
        if not self.reference_data:
            return None
        same_scale = (
            target_full_mark is None
            or self.reference_data.rank_full_mark is None
            or abs(float(self.reference_data.rank_full_mark) - float(target_full_mark)) <= 1.0
        )
        if not same_scale:
            return None
        explicit_ref = getattr(self.reference_data, "public_control_line_score", None)
        if isinstance(explicit_ref, (int, float)) and not isinstance(explicit_ref, bool) and float(explicit_ref) > 0:
            return float(explicit_ref)
        # Fallback: effective bottom floor of ranked unified schools in a regional release (>=10 schools).
        unified_ranked_scores = sorted(
            float(ref.score)
            for ref in self.reference_data.school_references
            if ref.score and ref.score > 0 and ref.rank is not None and (not ref.admission_type or ref.admission_type == "统招")
        )
        if len(unified_ranked_scores) < 10:
            return None
        # For large citywide pools (>=20 schools), use the 2nd lowest ranked cutoff so a single low-end
        # C-grade private outlier (e.g. 514.9) does not understate the ~518 regional control floor.
        return unified_ranked_scores[1] if len(unified_ranked_scores) >= 20 else unified_ranked_scores[0]

    @staticmethod
    def _is_near_or_below_control_line(
        total_range: tuple[float, float] | None,
        *,
        control_line_score: float | None,
        buffer_points: float = 3.0,
    ) -> bool:
        if control_line_score is None or not total_range:
            return False
        center_score = (float(total_range[0]) + float(total_range[1])) / 2.0
        return center_score < (control_line_score + max(0.0, buffer_points))

    @staticmethod
    def _apply_control_line_tier_cap(scenario: ForecastScenario) -> None:
        """Downgrade any match/safe candidates to reach (edge watch) when near/below control line."""
        candidates = scenario.school_candidates or {"reach": [], "match": [], "safe": []}
        downgraded = [
            *(candidates.get("match") or []),
            *(candidates.get("safe") or []),
        ]
        existing_reach = list(candidates.get("reach") or [])
        merged_reach: list[str] = []
        for name in (*downgraded, *existing_reach):
            if name not in merged_reach:
                merged_reach.append(name)
        for name in downgraded:
            fit_entry = dict(scenario.school_fit.get(name) or {})
            fit_entry["label"] = "压线观察"
            scenario.school_fit[name] = fit_entry
        scenario.school_candidates = {
            "reach": merged_reach,
            "match": [],
            "safe": [],
        }
        if PUBLIC_CONTROL_LINE_WARNING not in scenario.parent_reasons:
            scenario.parent_reasons.append(PUBLIC_CONTROL_LINE_WARNING)
        scenario.safety_guardrail_warning = PUBLIC_CONTROL_LINE_WARNING

    def _exam_outcomes(
        self,
        projection,
        candidate_count,
        prediction_level,
        target_range,
        annual_curve=None,
        *,
        control_line_score: float | None = None,
        control_line_buffer: float = 3.0,
        preferred_zones: list[str] | tuple[str, ...] = (),
    ):
        if not projection.total_range or not projection.position_available:
            return []
        low, high = projection.total_range
        # These are capability scenarios, not equally probable partitions.
        # Map every boundary through the same curve (which is nonlinear).
        span = high - low
        definitions = (
            ("steady", "正常发挥", (round(low + span * .25, 1), round(low + span * .75, 1))),
            ("strong", "发挥较好", (round(low + span * .75, 1), high)),
            ("variable", "成绩有波动", (low, round(low + span * .25, 1))),
        )
        result = []
        for key, title, score_range in definitions:
            if not annual_curve:
                continue
            mapped = [annual_curve.estimate(score).rank for score in score_range]
            if any(rank is None for rank in mapped):
                continue
            rank_range = (min(mapped), max(mapped))
            center_percentile = sum(rank_range) / 2 / candidate_count * 100 if candidate_count else None
            outcome_center_score = (score_range[0] + score_range[1]) / 2.0
            tiers = (
                self._school_tiers(
                    rank_range,
                    candidate_count,
                    preferred_zones=preferred_zones,
                    center_score=outcome_center_score,
                    total_full_mark=projection.total_full_mark,
                )
                if prediction_level == "complete" and projection.range_usable
                else {"reach": [], "match": [], "safe": []}
            )
            if self._is_near_or_below_control_line(
                score_range,
                control_line_score=control_line_score,
                buffer_points=control_line_buffer,
            ):
                merged_reach = list(dict.fromkeys([*tiers.get("match", []), *tiers.get("safe", []), *tiers.get("reach", [])]))
                tiers = self._limit_school_tiers({"reach": merged_reach, "match": [], "safe": []})
            relation = self._gap_relation((rank_range[0] - target_range[1], rank_range[1] - target_range[0])) if target_range else None
            outcome = ExamOutcomeScenario(
                key=key, title=title, total_range=score_range, total_full_mark=projection.total_full_mark,
                tier=self._tier(center_percentile) if center_percentile is not None else "学校范围仍需观察",
                estimated_rank_range=rank_range, summary="", confidence=projection.confidence,
                position_available=True,
                range_usable=projection.range_usable, school_scope=self._scope_for_range(rank_range, candidate_count),
                school_tiers=tiers, parent_reasons=[], target_relation=relation,
                representative_schools=self._representative_schools(rank_range, candidate_count),
            )
            outcome.school_discovery_message = self._school_discovery_message(outcome)
            result.append(outcome)
        return result

    def _scope_for_range(self, ranks, candidate_count):
        if not candidate_count or ranks[0] <= 0:
            return "学校层次暂时无法判断"
        boundary = self._lowest_public_school_percentile(candidate_count)
        labels = [self._school_scope(rank / candidate_count * 100, True, boundary) for rank in ranks]
        return labels[0] if labels[0] == labels[1] else f"{labels[0]}至{labels[1]}参考范围"

    def _range_usable(
        self,
        percentile_range: tuple[float, float] | None,
        rank_range: tuple[int, int],
        candidate_count: int | None,
    ) -> bool:
        if percentile_range is None or rank_range == (0, 0) or not candidate_count:
            return False
        percentile_width = max(0.0, percentile_range[1] - percentile_range[0])
        rank_width = max(0, rank_range[1] - rank_range[0])
        max_percentile_width = float(self.position_parameters.get("max_parent_rank_interval_pp", 18.0))
        if "max_parent_rank_interval" in self.position_parameters:
            max_rank_width = max(500, int(self.position_parameters["max_parent_rank_interval"]))
        elif self.position_parameters.get("adaptive_parent_rank_interval", False) or self._is_score_space_v2:
            max_rank_width = max(9000, round(candidate_count * max_percentile_width / 100.0))
        else:
            max_rank_width = 9000
        return percentile_width <= max_percentile_width and rank_width <= max_rank_width

    def _historical_basis(self) -> str:
        quality = getattr(self.reference_data, 'candidate_count_confidence', '')
        note = "考生人数和招生计划发布后，会用于更新预估。" if quality in {
            'lower_bound_estimate', 'rank_coordinate_only', 'historical_working_estimate',
        } else ''
        return f"结合 {self._reference_year()} 年及更早的中考、学校录取资料进行预估（{self._rank_reference_source()}）；不使用本年度一分一段表或录取结果。{note}"

    @staticmethod
    def _sanitize_parent_source(source: str | None) -> str:
        if not source:
            return ""
        return (
            source.replace("多源区间参考校准事实", "多源公开录取参考")
            .replace("多源交叉验证校准事实", "多源公开录取参考")
            .replace("官方发布校准事实", "官方公开录取参考")
            .replace("已校准事实", "公开录取参考")
            .replace("校准事实", "公开录取参考")
        )

    @staticmethod
    def _physical_basis(input_data: PredictionInput, observed_total: tuple[float, float]) -> str:
        if input_data.physical_score is not None:
            return f"体育成绩已录入 {input_data.physical_score:g}/60，本次实考计分总分 {observed_total[0]:g} 分。"
        return f"体育成绩尚未录入，本次实考计分总分暂按体育满分 60 分，按 {observed_total[0]:g} 分计算。"

    @staticmethod
    def _position_basis(method: str) -> str:
        if method == "district_rank":
            return "本次已录入全区统考名次，直接以全区名次定位参考范围。"
        if method == "junior_school_tier_prior":
            return "结合所在初中的升学水平与校内位置综合预估城六区参考范围，并与仅看卷面分视角分别展示。"
        if method == "dual_channel_fusion":
            return "本次同时参考了计分方案换算后的成绩位置和所在初中年级位置；两条信息相互校验后再给出范围。"
        if method == "dual_channel_conflict_review":
            return "成绩换算与年级位置给出的范围暂不一致，系统已保留更宽的分析范围；后续同类考试会持续校准。"
        if method == "rank_only":
            return "当前以所在初中的年级位置为主，并保留学校层次差异带来的不确定性。"
        if method == "score_only":
            return "年级排名暂缺，已按两年教育局公布的计分科目进行科目桥接，并保留试卷难度带来的不确定性。"
        return "缺少年级位置或可用历史曲线，暂不输出区域位次。"

    def _position_note(self, percentile_range: tuple[float, float] | None, method: str, input_data: PredictionInput) -> str:
        if not percentile_range:
            return "当前缺少年级位置和可用历史参考曲线，暂不换算全区位置。"
        if method == "district_rank" and input_data.district_rank:
            return f"按本次全区第 {input_data.district_rank:,} 名定位，预估全区前 {percentile_range[0]:.1f}%–{percentile_range[1]:.1f}%。"
        if method == "junior_school_tier_prior":
            return f"综合预估处于全区前 {percentile_range[0]:.1f}%–{percentile_range[1]:.1f}%。"
        if method in {"dual_channel_fusion", "dual_channel_conflict_review"}:
            return f"综合本次成绩和年级第 {input_data.grade_rank}/{input_data.grade_size} 名，预估全区前 {percentile_range[0]:.1f}%–{percentile_range[1]:.1f}%。"
        if method == "rank_only":
            return f"根据年级第 {input_data.grade_rank}/{input_data.grade_size} 名，预估全区前 {percentile_range[0]:.1f}%–{percentile_range[1]:.1f}%。"
        if getattr(self.reference_data, 'candidate_count_confidence', '') == 'rank_coordinate_only':
            return "结合已录入成绩和往年中考情况预估全区排名，后续随模考成绩和招生信息更新。"
        return f"按年度计分科目桥接后的往年曲线，预估全区前 {percentile_range[0]:.1f}%–{percentile_range[1]:.1f}%；补全年级位置后可相互校验。"

    def _school_context(self, input_data: PredictionInput) -> str:
        if not input_data.junior_school:
            return "补充所在初中后，可持续积累该校与全区位置的校准样本。"
        if input_data.grade_rank and input_data.grade_size:
            return f"已使用 {input_data.junior_school} 的年级第 {input_data.grade_rank}/{input_data.grade_size} 名作为本次分析的主要输入。"
        return f"已记录初中：{input_data.junior_school}。下次补全年级排名和年级人数，分析会更贴近孩子所在初中的实际位置。"

    def _reference_year(self) -> int:
        return self.reference_data.reference_year if self.reference_data else 0

    def _rank_reference_source(self) -> str:
        return self.reference_data.rank_source if self.reference_data and self.reference_data.rank_source else "尚未发布可用的历史一分一段参考数据"


def basis_with_next_step(basis: list[str]) -> list[str]:
    return basis + ["下次录入优先补全年级排名和年级人数；体育成绩公布后可直接补录，系统会保留本次分析，不会覆盖历史报告。"]
