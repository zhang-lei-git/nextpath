import asyncio
import hashlib
from datetime import datetime, time, timezone, timedelta
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy import case, delete, select, update, or_, and_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.models import AnalysisRun, ConsentRecord, Exam, OutcomeSample, ScoreImport, StudentProfile, StudentReport, UsageEvent
from app.domain.schemas import (
    AdmissionReport, Forecast, ActionItem, DashboardResponse, DataGapCreate, ExamCreate, ExamListItem, ExamRead, HomeFirstScreen, ImportResponse, ScoreChangeSummary, StudentProfileRead, StudentProfileUpdate, StudentReportDetail, TrendPoint, TrendResponse,
)
from app.repositories.exam_repository import ExamRepository
from app.repositories.profile_repository import ProfileRepository
from app.services.prediction import FORECAST_CONTRACT, BaselinePredictionEngine, PredictionEngine, PredictionInput
from app.services.published_reference_data import PublishedReferenceDataService
from app.services.analysis_model_service import AnalysisModelService
from app.services.data_service import DataService
from app.services.position_engine import CalibrationPoint
from app.services.report_service import ReportContext, StudentReportService
from app.services.ocr_service import SCORE_PARSER_VERSION, is_configured as ocr_is_configured, parse_score_text, recognize_image
from app.services.scoring_scheme import ScoringScheme, scoring_scheme_for_region


class StudentService:
    @staticmethod
    def _scheme_snapshot(profile):
        from app.services.scoring_scheme import scoring_scheme_for_region
        scheme = scoring_scheme_for_region(profile.admission_region, profile.cohort_year)
        return dict(year=scheme.year, total_full_mark=scheme.total_full_mark, counted_subjects=scheme.counted_subjects,
            published_on=scheme.published_on.isoformat(), source_url=scheme.source_url) if scheme else None

    def __init__(self, session: AsyncSession, predictor: PredictionEngine | None = None) -> None:
        self.session = session
        self.profiles = ProfileRepository(session)
        self.exams = ExamRepository(session)
        self.predictor = predictor
        self._last_analysis_run_id: str | None = None

    @staticmethod
    def _as_utc(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    @staticmethod
    def _effective_cycle_attempts(exam: Exam) -> int:
        if exam.analysis_status in ("failed", "running") and exam.analysis_cycle_attempts == 0:
            return exam.analysis_attempts
        return exam.analysis_cycle_attempts

    @staticmethod
    def _effective_cycle_attempts_expr():
        return case(
            (
                Exam.analysis_status.in_(["failed", "running"]),
                case((Exam.analysis_cycle_attempts > 0, Exam.analysis_cycle_attempts), else_=Exam.analysis_attempts),
            ),
            else_=Exam.analysis_cycle_attempts,
        )

    @classmethod
    def _is_running_stale(cls, exam: Exam, now: datetime) -> bool:
        if exam.analysis_status != "running":
            return False
        reference = cls._as_utc(exam.updated_at or exam.analysis_started_at)
        if reference is None:
            return True
        return reference < now - timedelta(minutes=settings.analysis_running_timeout_minutes)

    @staticmethod
    def _is_sqlite_locked(exc: OperationalError) -> bool:
        message = str(exc).lower()
        return "locked" in message or "busy" in message

    @staticmethod
    def _format_analysis_error(exc: Exception) -> tuple[str, str, str]:
        error_type = type(exc).__name__
        raw_detail = (str(exc.detail) if isinstance(exc, HTTPException) else str(exc)).strip()
        if isinstance(exc, (ValueError, HTTPException)) and raw_detail:
            user_message = raw_detail[:500]
        elif raw_detail:
            user_message = f"成绩已保存，分析暂未完成：{raw_detail}"[:500]
        else:
            user_message = "成绩已保存，分析暂未完成，请重试"
        return user_message, error_type, (raw_detail or user_message)[:1000]

    @staticmethod
    def _normalize_submission_key(profile_id: str, submission_key: str | None) -> str | None:
        cleaned = (submission_key or "").strip()
        if not cleaned:
            return None
        return hashlib.sha256(f"{profile_id}:{cleaned}".encode()).hexdigest()

    async def queue_reference_refresh(self, region: str, reference_year: int | None = None, *,
                                      cohort_year: int | None = None, junior_school: str | None = None) -> None:
        profiles = select(StudentProfile.id).where(StudentProfile.city == region)
        if reference_year is not None:
            profiles = profiles.where(StudentProfile.cohort_year >= reference_year)
        if cohort_year is not None:
            profiles = profiles.where(StudentProfile.cohort_year == cohort_year)
        if junior_school:
            profiles = profiles.where(StudentProfile.junior_school == junior_school)
        await self.session.execute(update(Exam).where(
            Exam.profile_id.in_(profiles), Exam.comparison_mode == 'standard', Exam.analysis_status.in_(('completed', 'running', 'failed')),
        ).values(
            analysis_status='pending',
            analysis_error=None,
            analysis_cycle_attempts=0,
            revision=Exam.revision + 1,
            updated_at=datetime.now(timezone.utc),
        ))

    async def dashboard(self, owner_id: str, exam_id: str | None = None) -> DashboardResponse:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exams = await self.exams.list(profile.id)
        latest = next((item for item in exams if item.id == exam_id), None) if exam_id else exams[0] if exams else None
        if not exam_id and latest and latest.comparison_mode == 'special':
            latest = next((item for item in exams if item.comparison_mode == 'standard'), latest)
        if exam_id and not latest: raise HTTPException(404, "未找到这次成绩")
        forecast = None
        actions: list[ActionItem] = []
        profile_complete = bool(profile.student_name and profile.junior_school and profile.grade)
        report = None
        change_summary = None
        result_run = None
        result_report = None
        if latest and profile_complete:
            result_report = await StudentReportService(self.session).repository.latest_exam_report(profile.id, latest.id)
            if result_report and result_report.analysis_run_id:
                result_run = await self.session.get(AnalysisRun, result_report.analysis_run_id)
            elif latest.analysis_status == 'completed':
                result_run = await self.session.scalar(select(AnalysisRun).where(AnalysisRun.exam_id == latest.id,
                    AnalysisRun.status == 'completed').order_by(AnalysisRun.run_at.desc(), AnalysisRun.id.desc()).limit(1))
            if result_run:
                forecast = Forecast.model_validate(result_run.result['forecast'])
                report = AdmissionReport.model_validate(result_run.result['report'])
                from app.domain.schemas import ScoreChangeSummary
                change_summary = ScoreChangeSummary.model_validate(result_run.result['change_summary']) if result_run.result.get('change_summary') else None
            elif latest.analysis_status == 'completed':
                forecast, report = await self._analyze_exam(profile, latest, exams, publish_report=False)
                change_summary = await self._change_summary(profile, latest, exams, forecast)
            if not latest.district_rank and (not latest.grade_rank or not latest.grade_size):
                actions.append(ActionItem(
                    title="补齐排名信息",
                    detail="补录年级排名和年级人数后，孩子在全区的大致位置会更清楚。",
                    priority="high",
                ))
            subject_scores = [
                value for key, value in latest.scores.items()
                if key != "pe" and isinstance(value, (int, float))
            ]
            if len(subject_scores) < 3:
                actions.append(ActionItem(
                    title="补充各科成绩",
                    detail="补充各科成绩后，可以看清主要差距来自哪些学科。",
                    priority="medium",
                ))
        elif not profile_complete:
            actions.append(ActionItem(
                title="先完成孩子档案",
                detail="只需姓名、初中和年级三项，完成后就能看到面向中考的位置分析。",
                priority="high",
            ))
        else:
            actions.append(ActionItem(
                title="录入最近一次考试",
                detail="上传成绩截图或手动录入。先有一条准确成绩，才能看清孩子现在的位置。",
                priority="high",
            ))
        first_screen = self._build_first_screen(profile.student_name, latest, forecast) if latest and forecast else None
        parent_analysis = result_report.report_json.get('parent_analysis') if result_report else None
        if parent_analysis is None and forecast and report and result_report:
            parent_analysis = StudentReportService.legacy_parent_analysis(result_report, report.headline)
        elif parent_analysis is None and latest and forecast and report and latest.analysis_status == 'completed':
            parent_analysis = StudentReportService._parent_analysis(ReportContext(
                profile, latest, exams, forecast, report, None, result_run.id if result_run else None,
                change_summary.model_dump(mode='json') if change_summary else None,
            ))
        return DashboardResponse(
            analysis_run_id=result_run.id if result_run else None,
            report_id=result_report.id if result_report else None,
            analysis_at=result_run.created_at if result_run else None,
            student_name=profile.student_name,
            cohort_year=profile.cohort_year,
            admission_region=profile.admission_region,
            profile_complete=profile_complete,
            junior_school=profile.junior_school,
            grade=profile.grade,
            class_type_standard=profile.class_type_standard,
            class_type_raw=profile.class_type_raw,
            target_school=profile.target_school,
            preferred_zones=profile.preferred_zones,
            latest_exam=ExamRead.model_validate(latest) if latest else None,
            forecast=forecast,
            action_items=actions,
            trend=[ExamRead.model_validate(item) for item in reversed(exams[:6])],
            change_summary=change_summary,
            report=report,
            first_screen=first_screen,
            parent_analysis=parent_analysis,
            report_update=result_report.report_json.get('report_update') if result_report else None,
        )

    async def _change_summary(self, profile, latest: Exam, exams: list[Exam], forecast) -> ScoreChangeSummary | None:
        earlier = [item for item in exams if item.id != latest.id and item.exam_date <= latest.exam_date]
        if not earlier:
            return None
        comparable_exams = [item for item in earlier if item.comparison_mode == latest.comparison_mode == 'standard'
            and item.total_full_mark and item.total_full_mark == latest.total_full_mark]
        previous = max(comparable_exams or earlier, key=lambda item: (item.exam_date, item.created_at))
        comparable = bool(latest.comparison_mode == "standard" and previous.comparison_mode == "standard" and latest.total_full_mark and previous.total_full_mark and latest.total_full_mark == previous.total_full_mark)
        latest_rate = self._inclusive_total(latest) / latest.total_full_mark if latest.total_full_mark else None
        previous_rate = self._inclusive_total(previous) / previous.total_full_mark if previous.total_full_mark else None
        # Compare both examinations under one evidence set; preserve each saved report.
        previous_forecast, _ = await self._analyze_exam(profile, previous, exams, publish_report=False, record_result=False)
        prior_run = await self.session.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.exam_id == previous.id)
            .order_by(AnalysisRun.created_at.desc(), AnalysisRun.id.desc())
            .limit(1)
        )
        latest_run = await self.session.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.exam_id == latest.id)
            .order_by(AnalysisRun.created_at.desc(), AnalysisRun.id.desc())
            .limit(1)
        )
        reference_change = None
        if prior_run and latest_run and (prior_run.model_versions != latest_run.model_versions
            or prior_run.input_snapshot.get('reference_release_ids') != latest_run.input_snapshot.get('reference_release_ids')
            or prior_run.input_snapshot.get('algorithm_artifacts') != latest_run.input_snapshot.get('algorithm_artifacts')):
            reference_change = "参考资料或估算方法已更新。这里按当前同一依据比较两次考试；历史报告保留当时结论，范围调整不等于孩子进退。"
        latest_range = forecast.current_snapshot.estimated_rank_range if forecast.current_snapshot else (0, 0)
        previous_range = previous_forecast.current_snapshot.estimated_rank_range if previous_forecast.current_snapshot else (0, 0)
        city_delta = None
        if latest_range != (0, 0) and previous_range != (0, 0):
            city_delta = (previous_range[0] - latest_range[1], previous_range[1] - latest_range[0])
        projected=forecast.reasonable_projection
        prior_projected=previous_forecast.reasonable_projection
        decision='中考预期先维持目前范围'
        if projected and prior_projected and projected.position_available and prior_projected.position_available:
            if projected.estimated_rank_range[1] < prior_projected.estimated_rank_range[0]:decision='可以适当上调中考预期'
            elif projected.estimated_rank_range[0] > prior_projected.estimated_rank_range[1]:decision='建议下调中考预期，重新安排学校选择'
        same_schools=bool(projected and prior_projected and projected.school_tiers==prior_projected.school_tiers)
        school_note='学校范围差不多' if same_schools else '学校建议已更新，可按本次冲、稳、保重新了解'
        delta=round(self._inclusive_total(latest)-self._inclusive_total(previous),2)
        summary=f'较{previous.name}{"多" if delta>=0 else "少"}了{abs(delta):g}分。{decision}，{school_note}。' if comparable else '本次考试口径不同，不直接比较总分；中考准备请参考常规模考。'
        rank_history = self._comparable_rank_history(latest, exams)
        same_population = len(rank_history) > 1 and rank_history[-2].id == previous.id
        if comparable and same_population and self._stable_rank_score_anchor(latest, exams) is not None and delta:
            summary=f'这次{"多" if delta > 0 else "少"}了{abs(delta):g}分，年级相对位置变化较小。{decision}，{school_note}。'
        return ScoreChangeSummary(
            previous_exam_name=previous.name, previous_exam_date=previous.exam_date, summary=summary, reference_change=reference_change,
            comparable=comparable,
            total_delta=round(self._inclusive_total(latest) - self._inclusive_total(previous), 2) if comparable else None,
            score_rate_delta=round((latest_rate - previous_rate) * 100, 1) if latest_rate is not None and previous_rate is not None else None,
            grade_rank_delta=(previous.grade_rank - latest.grade_rank) if same_population else None,
            grade_percentile_delta=round((previous.grade_rank / previous.grade_size - latest.grade_rank / latest.grade_size) * 100, 1) if same_population else None,
            city_rank_delta=city_delta,
            school_scope_changed=(forecast.current_snapshot.school_scope != previous_forecast.current_snapshot.school_scope) if forecast.current_snapshot and previous_forecast.current_snapshot else False,
            previous_position_range=previous_range if comparable and previous_range != (0, 0) else None,
            previous_target_relation=previous_forecast.target_comparison.projected_relation
                if comparable and previous_forecast.target_comparison else None,
            previous_target_gap=previous_forecast.target_comparison.projected_gap_rank_range
                if comparable and previous_forecast.target_comparison else None,
            previous_safe_count=len((prior_projected.school_candidates or prior_projected.school_tiers).get('safe', []))
                if comparable and prior_projected and prior_projected.position_available else None,
        )

    async def _analyze_exam(
        self,
        profile,
        exam: Exam,
        exams: list[Exam],
        *,
        publish_report: bool,
        record_result: bool = True,
    ):
            run_at = datetime.now(timezone.utc)
            from app.services.scoring_scheme import bind_published_scheme
            await bind_published_scheme(self.session, profile.admission_region, profile.cohort_year)
            trend_delta = self._trend_delta(exam, exams)
            reference_data = await PublishedReferenceDataService(self.session).load_historical_bundle(
                profile.city, profile.cohort_year, as_of=run_at
            )
            analysis_models = AnalysisModelService(self.session)
            position_model = await analysis_models.active_position_model(profile.city)
            annual_distribution_model = await analysis_models.active_annual_distribution_model(profile.city)
            school_boundary_model = await analysis_models.active_school_boundary_model(profile.city)
            current_model = await analysis_models.active_component_model(profile.city, 'current_level', '当前水平综合模型', {'current_history_decay': .7})
            mapping_model = await analysis_models.active_component_model(profile.city, 'school_mapping', '校内位置映射模型', {'rank_channel_min_samples':15,'rank_channel_calibrated_uncertainty_pp':5})
            scenario_model = await analysis_models.active_component_model(profile.city, 'exam_scenarios', '中考三情景模型', {
                'score_projection_trend_weight':.6,'score_projection_max_trend_points':24,'score_projection_range_points':10,
                'score_projection_reference_days':90,'score_projection_min_time_factor':.15})
            score_model = await analysis_models.active_component_model(profile.city,'score_forecast','中考分数校准模型',{'paired_score_min_samples':15})
            combined_parameters = {**position_model.parameters, **current_model.parameters, **mapping_model.parameters, **scenario_model.parameters}
            assessment_stage = analysis_models.assessment_stage(exam.name)
            samples, calibration_level = await analysis_models.calibration_samples_for_prediction(
                region=profile.city,
                junior_school=profile.junior_school,
                class_type_standard=profile.class_type_standard,
                assessment_stage=assessment_stage,
                minimum_samples=int(mapping_model.parameters.get("rank_channel_min_samples", 15)),
                target_year=profile.cohort_year, purpose="rank",
            ) if assessment_stage else ([], "insufficient_prior")
            if calibration_level == 'insufficient_prior':
                samples = []
            samples = [s for s in samples if s.cohort_year < profile.cohort_year]
            score_samples, score_calibration_level = await analysis_models.calibration_samples_for_prediction(
                region=profile.city, junior_school=profile.junior_school,
                class_type_standard=profile.class_type_standard, assessment_stage=assessment_stage,
                minimum_samples=int(score_model.parameters.get('paired_score_min_samples', 15)),
                target_year=profile.cohort_year, purpose='score', full_mark=exam.total_full_mark,
            ) if assessment_stage and exam.total_full_mark else ([], 'insufficient_prior')
            if score_calibration_level == 'insufficient_prior':
                score_samples = []
            predictor = self.predictor or BaselinePredictionEngine(
                reference_data,
                position_parameters=combined_parameters,
                model_version=position_model.version,
                annual_distribution_parameters=annual_distribution_model.parameters,
                annual_distribution_version=annual_distribution_model.version,
                school_boundary_parameters=school_boundary_model.parameters,
                school_boundary_version=school_boundary_model.version,
                calibration_points=tuple(
                    CalibrationPoint(item.grade_rank, item.grade_size, item.final_city_rank, item.final_candidate_count)
                    for item in samples
                ),
            )
            from app.services.forecast_calibration import score_profile
            from app.services.junior_school_position import school_position
            junior_position = await school_position(self.session, profile, exam)
            paired_profile=score_profile([vars(sample) if hasattr(sample,'dataset_id') else {} for sample in score_samples],
                int(score_model.parameters.get('paired_score_min_samples',15)))
            if paired_profile and isinstance(predictor,BaselinePredictionEngine): predictor.position_parameters['paired_score_profile']=paired_profile
            prediction_input = PredictionInput(
                total_score=exam.total_score,
                class_rank=exam.class_rank,
                target_school=profile.target_school,
                junior_school=profile.junior_school,
                trend_delta=trend_delta,
                grade_rank=exam.grade_rank,
                grade_size=exam.grade_size,
                assessment_stage=assessment_stage,
                total_full_mark=exam.total_full_mark,
                physical_score=exam.physical_score if exam.physical_score is not None else exam.scores.get("pe"),
                score_includes_pe=exam.score_includes_pe,
                analysis_year=profile.cohort_year,
                analysis_date=exam.exam_date,
                subject_scores=exam.scores,
                score_history=tuple(
                    (item.total_score, item.total_full_mark, profile.cohort_year, item.physical_score, item.score_includes_pe)
                    for item in sorted(exams, key=lambda item: item.exam_date)
                    if item.exam_date <= exam.exam_date and item.comparison_mode == "standard" and item.total_full_mark == exam.total_full_mark
                ),
                rank_history=tuple(
                    (item.grade_rank, item.grade_size)
                    for item in self._comparable_rank_history(exam, exams)
                ),
                stable_rank_score_anchor=self._stable_rank_score_anchor(exam, exams) if profile.junior_school else None,
                class_type_standard=profile.class_type_standard,
                calibration_level=calibration_level,
                admission_region=profile.admission_region,
                junior_rank_range=tuple(junior_position['rank_range']) if junior_position else None,
                junior_rank_size=junior_position['grade_size'] if junior_position else None,
                district_rank=exam.district_rank,
                preferred_zones=tuple(profile.preferred_zones),
            )
            forecast = predictor.predict(prediction_input)
            if paired_profile:forecast.basis.append("已结合所在初中、班型和考试阶段的已核验模考—中考配对资料。")
            report = predictor.build_report(prediction_input)
            if exam.comparison_mode == "special":
                forecast.prediction_level = "unavailable"
                forecast.position_note = "本次为特殊考试，成绩已保存；中考预估请查看最近一次常规模考。"
            if not scoring_scheme_for_region(profile.admission_region, profile.cohort_year):
                forecast.prediction_level = 'unavailable'
                forecast.exam_outcomes = []
                forecast.estimated_rank_range = (0,0)
                for scenario in (forecast.current_snapshot, forecast.reasonable_projection):
                    if scenario:
                        scenario.range_usable=False
                        scenario.position_available=False
                        scenario.estimated_rank_range=(0,0)
                        scenario.school_scope='计分方案待确认，成绩已保存'
            if not reference_data or not reference_data.rank_points or not reference_data.candidate_count:
                forecast.prediction_level='unavailable'
                forecast.exam_outcomes=[]
                forecast.estimated_rank_range=(0,0)
                forecast.position_note='成绩已保存，区域参考资料正在核验，暂未完成中考范围估算。'
                for scenario in (forecast.current_snapshot,forecast.reasonable_projection):
                    if scenario:
                        scenario.estimated_rank_range=(0,0);scenario.range_usable=False;scenario.position_available=False
                        scenario.school_scope='区域参考资料待核验'
            if forecast.prediction_level == 'unavailable':
                forecast.current_rank=None; forecast.current_percentile=None
                forecast.target_rank_gap=None; forecast.target_percentile_gap=None
                forecast.target_comparison=None
                forecast.school_tiers={'reach':[],'match':[],'safe':[]}
                report = report.model_copy(update={'current_position':'成绩已保存，参考资料尚待核验。',
                    'target_summary':'目标已保留，暂缺可靠依据计算差距。', 'headline':'成绩已保存，升学预估待完成'})
                for scenario in (forecast.current_snapshot,forecast.reasonable_projection):
                    if scenario:
                        scenario.representative_schools=[]
                        scenario.school_tiers={'reach':[],'match':[],'safe':[]}
                        scenario.school_candidates = None
                        scenario.school_fit = {}
                        scenario.target_rank_gap=None;scenario.target_percentile_gap=None
            else:
                from app.services.evidence_calibration.guardrails import (
                    PARENT_D_GRADE_NOTICE,
                    CalibratedFactGuardrailResolver,
                    apply_forecast_guardrails,
                    resolve_full_mark_for_year,
                )
                guardrail_school_names: set[str] = set()
                for scenario in (forecast.current_snapshot, forecast.reasonable_projection, *(forecast.exam_outcomes or [])):
                    if not scenario:
                        continue
                    for bucket in ('reach', 'match', 'safe'):
                        guardrail_school_names.update((scenario.school_candidates or scenario.school_tiers).get(bucket, []) or [])
                    guardrail_school_names.update(scenario.representative_schools or [])
                if forecast.target_comparison and forecast.target_comparison.school:
                    guardrail_school_names.add(forecast.target_comparison.school)
                guardrail_region = profile.admission_region or profile.city
                calibrated_map = await CalibratedFactGuardrailResolver(self.session).load_for_schools(
                    school_names=guardrail_school_names,
                    region=guardrail_region,
                    max_reference_year=profile.cohort_year,
                )
                school_meta_map: dict[str, dict[str, object]] = {}
                try:
                    from app.services.school_library_service import SchoolLibraryService
                    dir_rows = await SchoolLibraryService(self.session).schools(profile.city, profile.cohort_year)
                    for row in dir_rows:
                        name = row.get('name')
                        if name and name not in school_meta_map:
                            school_meta_map[name] = {
                                'district': row.get('district'),
                                'school_nature': row.get('ownership'),
                            }
                except Exception:
                    pass
                if reference_data and reference_data.school_references:
                    latest_ref_by_school: dict[str, tuple[int, int]] = {}
                    for ref_item in reference_data.school_references:
                        if not ref_item.rank or ref_item.rank <= 0:
                            continue
                        if ref_item.admission_type and ref_item.admission_type != '统招':
                            continue
                        prev = latest_ref_by_school.get(ref_item.name)
                        if prev is None or ref_item.reference_year >= prev[0]:
                            latest_ref_by_school[ref_item.name] = (ref_item.reference_year, int(ref_item.rank))
                    for name, (_, ref_rank) in latest_ref_by_school.items():
                        entry = school_meta_map.setdefault(name, {})
                        entry['reference_rank'] = ref_rank
                display_limit = max(1, int(combined_parameters.get('school_tier_display_limit', 5)))
                fallback_year = forecast.reference_year or (profile.cohort_year - 1)
                apply_forecast_guardrails(
                    forecast,
                    calibrated_map,
                    region=guardrail_region,
                    fallback_year=fallback_year,
                    fallback_full_mark=resolve_full_mark_for_year(
                        fallback_year,
                        guardrail_region,
                        explicit_full_mark=(
                            (forecast.reasonable_projection.total_full_mark if forecast.reasonable_projection else None)
                            or exam.total_full_mark
                        ),
                    ),
                    display_limit=display_limit,
                    school_meta_map=school_meta_map,
                )
                if forecast.target_comparison:
                    target_comp = forecast.target_comparison
                    if target_comp.confidence_grade == 'D_low_lead':
                        report = report.model_copy(
                            update={
                                'target_summary': (
                                    f"已记录目标 {target_comp.school}。"
                                    f"{PARENT_D_GRADE_NOTICE}，正式填报建议再多备一所历史位次更稳的学校。"
                                )
                            }
                        )
                    elif not target_comp.safety_anchor_eligible:
                        updated_summary = report.target_summary.replace(
                            '目标关系为“稳妥”',
                            f'目标关系为“{target_comp.risk}”',
                        ).replace('稳妥', target_comp.risk)
                        if target_comp.safety_guardrail_warning and '多备一所' not in updated_summary:
                            updated_summary = (
                                f"{updated_summary}（该校近年公开分数参考偏少或有一定波动，"
                                "正式填报建议再多备一所历史位次更稳的学校。）"
                            )
                        report = report.model_copy(update={'target_summary': updated_summary})
            if not record_result:
                return forecast, report
            change = await self._change_summary(profile, exam, exams, forecast) if publish_report else None
            previous_run = await self.session.scalar(select(AnalysisRun).where(AnalysisRun.exam_id==exam.id)
                .order_by(AnalysisRun.run_at.desc()).limit(1))
            if change and previous_run and (previous_run.input_snapshot.get('reference_release_ids') != list(reference_data.release_ids if reference_data else [])
                or previous_run.model_versions.get('algorithm') != FORECAST_CONTRACT
                or previous_run.model_versions.get('school_boundary') != school_boundary_model.version):
                change.reference_change='招生参考资料或估算方法已更新，本次结果已重新计算。'
            await self._record_analysis_gaps(
                profile=profile,
                exam=exam,
                assessment_stage=assessment_stage,
                reference_data=reference_data,
                forecast=forecast,
                commit=not publish_report,
            )
            analysis_run = await analysis_models.record_run(
                profile_id=profile.id,
                exam_id=exam.id,
                data_release_id=reference_data.release_id if reference_data else None,
                model_id=position_model.id,
                exam_at=datetime.combine(exam.exam_date, time.min, tzinfo=timezone.utc),
                run_at=run_at,
                data_cutoff_at=run_at,
                status="completed",
                commit=not publish_report,
                model_versions={
                    "student_forecast": position_model.version,
                    "annual_distribution": annual_distribution_model.version,
                    "school_boundary": school_boundary_model.version,
                    "score_forecast": score_model.version,
                    "current_level": current_model.version,
                    "school_mapping": mapping_model.version,
                    "exam_scenarios": scenario_model.version,
                    "algorithm": FORECAST_CONTRACT,
                },
                input_snapshot={
                    **self._replay_snapshot(reference_data, prediction_input, predictor, samples),
                    "population_basis": dict(kind=reference_data.candidate_count_confidence,
                        rank_normalizer=reference_data.candidate_count,
                        target_count=reference_data.target_candidate_count,
                        target_range=reference_data.candidate_count_range,
                        evidence_ids=list(reference_data.population_evidence_ids)) if reference_data else None,
                    "algorithm_artifacts": {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
                        for name in ('prediction.py','forecast_calibration.py','position_fusion.py','annual_distribution.py','school_boundary.py','scoring_scheme.py','junior_school_tier_prior.py','commuter_zone.py')},
                    "scoring_scheme": self._scheme_snapshot(profile),
                    "cohort_year": profile.cohort_year,
                    "reference_release_ids": list(reference_data.release_ids) if reference_data else [],
                    "admission_region": profile.admission_region,
                    "exam_date": exam.exam_date.isoformat(),
                    "revision": exam.revision,
                    "scores": exam.scores,
                    "history": [dict(id=item.id, date=item.exam_date.isoformat(), total=item.total_score,
                                     inclusive_total=self._inclusive_total(item),
                                     full_mark=item.total_full_mark, rank=item.grade_rank, size=item.grade_size,
                                     physical_score=item.physical_score, score_includes_pe=item.score_includes_pe)
                                for item in exams if item.exam_date <= exam.exam_date],
                    "total_score": exam.total_score,
                    "inclusive_total_score": self._inclusive_total(exam),
                    "total_full_mark": exam.total_full_mark,
                    "physical_score": exam.physical_score,
                    "score_includes_pe": exam.score_includes_pe,
                    "grade_rank": exam.grade_rank,
                    "grade_size": exam.grade_size,
                    "district_rank": exam.district_rank,
                    "assessment_stage": assessment_stage,
                    "exam_scope": exam.exam_scope,
                    "participant_scope": exam.participant_scope,
                    "participant_count": exam.participant_count,
                    "paper_version": exam.paper_version,
                    "junior_school": profile.junior_school,
                    "junior_position": junior_position,
                    "class_type_raw": profile.class_type_raw,
                    "class_type_standard": profile.class_type_standard,
                    "target_school": profile.target_school,
                    "preferred_zones": profile.preferred_zones,
                    "model_version": position_model.version,
                    "model_parameters": combined_parameters,
                    "component_parameters": {m.analysis_type: m.parameters for m in (current_model, mapping_model, scenario_model)},
                    "annual_distribution_version": annual_distribution_model.version,
                    "annual_distribution_parameters": annual_distribution_model.parameters,
                    "school_boundary_version": school_boundary_model.version,
                    "school_boundary_parameters": school_boundary_model.parameters,
                    "calibration_sample_ids": [item.id for item in samples],
                    "calibration_dataset_ids": sorted({item.dataset_id for item in [*samples,*score_samples] if hasattr(item,"dataset_id")}),
                    "score_calibration": paired_profile,
                    "score_calibration_level": score_calibration_level,
                    "score_calibration_samples": [vars(item) for item in score_samples if hasattr(item,"dataset_id")],
                    "calibration_level": calibration_level,
                },
                result={
                    "forecast": forecast.model_dump(),
                    "report": report.model_dump(),
                    "change_summary": change.model_dump(mode='json') if change else None,
                    "internal_diagnostics": {
                        "position_channels": forecast.position_channels,
                        "position_conflict_pp": forecast.position_conflict_pp,
                        "consistency_check": "passed" if all(
                            scenario is None
                            or scenario.estimated_rank_range == (0, 0)
                            or scenario.total_range is not None
                            for scenario in (forecast.current_snapshot, forecast.reasonable_projection)
                        ) else "failed",
                    },
                },
            )
            self._last_analysis_run_id = analysis_run.id
            if publish_report:
                await StudentReportService(self.session).publish(ReportContext(
                    profile=profile,
                    exam=exam,
                    exams=exams,
                    forecast=forecast,
                    admission_report=report,
                    reference_data=reference_data,
                    analysis_run_id=analysis_run.id,
                    change_summary=change.model_dump(mode='json') if change else None,
                    junior_position=junior_position,
                ), commit=False)
            return forecast, report

    @staticmethod
    def _replay_snapshot(reference, inputs, predictor, samples):
        if not isinstance(predictor, BaselinePredictionEngine):
            return {}
        from app.services.model_artifacts import capture_artifact, replay_context
        points = tuple(CalibrationPoint(s.grade_rank,s.grade_size,s.final_city_rank,s.final_candidate_count) for s in samples)
        return {'artifact_id':capture_artifact(),'replay_context':replay_context(reference,inputs,predictor,points)}

    async def _record_analysis_gaps(
        self,
        *,
        profile,
        exam: Exam,
        assessment_stage: str | None,
        reference_data,
        forecast,
        commit=True,
    ) -> None:
        occurrence_key = hashlib.sha256(profile.id.encode()).hexdigest()[:16]
        common = {
            "region": profile.city,
            "junior_school": profile.junior_school,
            "class_type_standard": profile.class_type_standard,
            "assessment_stage": assessment_stage,
            "affected_users": 1,
        }
        gaps: list[tuple[str, dict]] = []
        if not reference_data or not reference_data.rank_points or not reference_data.candidate_count:
            gaps.append(("annual_distribution", {
                "reference_year": profile.cohort_year,
                "reason": "缺少历史分数位次曲线或目标年度规模估计",
            }))
        elif (reference_data.candidate_count_confidence in {'lower_bound_estimate', 'rank_coordinate_only'}
              or (reference_data.candidate_count_confidence == 'historical_working_estimate'
                  and reference_data.target_candidate_count is None)):
            gaps.append(("annual_distribution", {
                "reference_year": profile.cohort_year,
                "reason": "历史累计位次可用；全体人数及跨届规模变化待核验，不得用曲线末位乘固定系数推算",
                "estimate_range": reference_data.candidate_count_range,
            }))
        if exam.grade_rank and exam.grade_size and "rank" not in forecast.position_channels:
            gaps.append(("junior_school_mapping", {
                "reference_year": exam.exam_date.year,
                "reason": "已有年级排名，但缺少同校同阶段纵向映射样本",
                "uncertainty_pp": 8,
            }))
        if exam.class_rank and not (exam.grade_rank and exam.grade_size) and profile.junior_school:
            gaps.append(("junior_school_mapping", {
                "reference_year": profile.cohort_year,
                "reason": "需核验该届初中校区、年级人数、班型分布及校内到区域位次配对",
            }))
        if profile.class_type_standard == "未知":
            gaps.append(("class_type_mapping", {
                "reference_year": exam.exam_date.year,
                "reason": "学生班型尚未标准化",
            }))
        if profile.target_school and forecast.target_percentile is None:
            gaps.append(("school_boundary", {
                "reference_year": exam.exam_date.year,
                "target_school": profile.target_school,
                "reason": "缺少目标高中可用的录取位置边界",
            }))
        service = DataService(self.session)
        for gap_type, details in gaps:
            await service.create_or_increment_gap(DataGapCreate(
                **common,
                gap_type=gap_type,
                details={**details, "occurrence_key": occurrence_key},
            ), commit=False)
        if gaps and commit:
            await self.session.commit()

    @staticmethod
    def _comparable_rank_history(exam: Exam, exams: list[Exam]) -> list[Exam]:
        if (exam.comparison_mode != 'standard' or not exam.grade_rank or not exam.grade_size
            or exam.participant_scope not in (None, '', '年级')):
            return []
        return [item for item in sorted(exams, key=lambda row: (row.exam_date, row.created_at))
                if (item.exam_date, item.created_at) <= (exam.exam_date, exam.created_at)
                and item.comparison_mode == 'standard' and item.grade_rank and item.grade_size
                and item.total_full_mark == exam.total_full_mark and item.participant_scope in (None, '', '年级')
                and abs(item.grade_size - exam.grade_size) / exam.grade_size <= .05]

    @classmethod
    def _stable_rank_score_anchor(cls, exam: Exam, exams: list[Exam]) -> float | None:
        history = cls._comparable_rank_history(exam, exams)
        if len(history) < 2 or not exam.total_full_mark:
            return None
        current = exam.grade_rank / exam.grade_size
        anchor = exam
        for item in reversed(history[:-1]):
            if abs(item.grade_rank / item.grade_size - current) > .01:
                break
            anchor = item
        return cls._inclusive_total(anchor) if anchor.id != exam.id else None

    @staticmethod
    def _trend_delta(exam: Exam, exams: list[Exam]) -> float | None:
        earlier = [item for item in exams if item.id != exam.id and item.exam_date <= exam.exam_date
            and item.comparison_mode == exam.comparison_mode == 'standard' and item.total_full_mark == exam.total_full_mark]
        previous = sorted(earlier, key=lambda item: item.exam_date, reverse=True)
        if not previous:
            return None
        return StudentService._inclusive_total(exam) - StudentService._inclusive_total(previous[0])

    @staticmethod
    def _inclusive_total(exam: Exam) -> float:
        if exam.score_includes_pe:
            return exam.total_score
        return round(exam.total_score + (exam.physical_score if exam.physical_score is not None else 60), 2)

    async def get_profile(self, owner_id: str) -> StudentProfileRead:
        profile = await self.profiles.get_or_create_demo(owner_id)
        return StudentProfileRead.model_validate(profile)

    async def delete_account_data(self, owner_id: str) -> None:
        profile = await self.profiles.get_or_create_demo(owner_id)
        imports = list(await self.session.scalars(select(ScoreImport).where(ScoreImport.profile_id == profile.id)))
        consent_ids = list(await self.session.scalars(select(ConsentRecord.id).where(ConsentRecord.owner_id == owner_id)))
        await self.session.execute(delete(StudentReport).where(StudentReport.profile_id == profile.id))
        await self.session.execute(delete(AnalysisRun).where(AnalysisRun.profile_id == profile.id))
        if consent_ids:
            await self.session.execute(delete(OutcomeSample).where(OutcomeSample.consent_id.in_(consent_ids)))
        await self.session.execute(delete(ConsentRecord).where(ConsentRecord.owner_id == owner_id))
        await self.session.execute(delete(UsageEvent).where(UsageEvent.owner_id == owner_id, UsageEvent.operation == "exam_confirmed"))
        await self.session.execute(update(UsageEvent).where(UsageEvent.owner_id == owner_id).values(owner_id=None))
        await self.session.execute(delete(Exam).where(Exam.profile_id == profile.id))
        await self.session.execute(delete(ScoreImport).where(ScoreImport.profile_id == profile.id))
        await self.session.execute(delete(StudentProfile).where(StudentProfile.id == profile.id))
        await self.session.commit()
        for item in imports:
            (settings.upload_dir / item.file_path).unlink(missing_ok=True)

    async def export_account_data(self, owner_id: str):
        profile=await self.profiles.get_or_create_demo(owner_id)
        exams=await self.exams.list(profile.id)
        reports=list(await self.session.scalars(select(StudentReport).where(StudentReport.profile_id==profile.id)))
        return dict(profile=StudentProfileRead.model_validate(profile).model_dump(mode='json'),
            exams=[ExamRead.model_validate(exam).model_dump(mode='json') for exam in exams],
            reports=[dict(id=report.id,title=report.title,created_at=report.created_at.isoformat(),
                content=report.report_json,html=report.html_content) for report in reports])

    async def update_profile(self, owner_id: str, payload: StudentProfileUpdate) -> StudentProfileRead:
        profile = await self.profiles.get_or_create_demo(owner_id)
        changed = any(getattr(profile, key) != value for key, value in payload.model_dump().items())
        profile = await self.profiles.update(profile, payload)
        exams = await self.exams.list(profile.id)
        if exams and changed:
            exams[0].analysis_status = 'pending'
            exams[0].analysis_error = None
            exams[0].analysis_cycle_attempts = 0
            exams[0].revision += 1
            exams[0].updated_at = datetime.now(timezone.utc)
        await self.session.commit()
        return StudentProfileRead.model_validate(profile)

    async def _invalidate_following_exams(self, profile_id: str, from_date, exclude_id: str) -> None:
        await self.session.execute(update(Exam).where(Exam.profile_id == profile_id,
            Exam.id != exclude_id, Exam.exam_date >= from_date).values(
                analysis_status='pending',
                analysis_error=None,
                analysis_cycle_attempts=0,
                revision=Exam.revision + 1,
                updated_at=datetime.now(timezone.utc),
            ))

    async def process_pending_exams(self, owner_id: str) -> None:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exams = await self.exams.list(profile.id)
        pending_ids = [exam.id for exam in reversed(exams) if exam.analysis_status == 'pending']
        for exam_id in pending_ids:
            await self.process_exam(owner_id, exam_id)

    async def create_exam(self, owner_id: str, payload: ExamCreate) -> ExamRead:
        exam, _ = await self.create_exam_with_dedup(owner_id, payload)
        return exam

    async def create_exam_with_dedup(self, owner_id: str, payload: ExamCreate) -> tuple[ExamRead, bool]:
        profile = await self.profiles.get_or_create_demo(owner_id)
        profile_id = profile.id
        values = payload.model_dump()
        values['submission_key'] = self._normalize_submission_key(profile_id, payload.submission_key)
        default_name = f'{"专项" if payload.comparison_mode == "special" else "模考"}-{payload.exam_date:%y%m%d}'
        if values.get('name') in {'', '本次模考', '待确认成绩', default_name}:
            values['name'] = self._short_exam_name(values.get('comparison_mode'), values.get('exam_date'), await self.exams.list(profile_id))
        if values['submission_key']:
            existing = await self.session.scalar(select(Exam).where(Exam.submission_key == values['submission_key']))
            if existing:
                return ExamRead.model_validate(existing), False
        await self._validate_subject_total(profile, payload)
        await self.session.commit()
        for attempt_idx in range(4):
            exam = Exam(profile_id=profile_id, **values)
            try:
                await self.exams.add(exam)
                await self._record_exam_save(owner_id, exam)
                await self._invalidate_following_exams(profile_id, exam.exam_date, exam.id)
                await self.session.commit()
                return ExamRead.model_validate(exam), True
            except IntegrityError:
                await self.session.rollback()
                if not values['submission_key']:
                    raise
                existing = await self.session.scalar(select(Exam).where(Exam.submission_key == values['submission_key']))
                if not existing:
                    raise
                return ExamRead.model_validate(existing), False
            except OperationalError as exc:
                await self.session.rollback()
                if not self._is_sqlite_locked(exc) or attempt_idx == 3:
                    raise
                if values['submission_key']:
                    existing = await self.session.scalar(select(Exam).where(Exam.submission_key == values['submission_key']))
                    if existing:
                        return ExamRead.model_validate(existing), False
                await asyncio.sleep(0.02 * (attempt_idx + 1))
        raise RuntimeError("成绩保存失败，请重试")

    async def _validate_subject_total(self, profile, payload: ExamCreate) -> None:
        if not payload.scores:
            return
        from app.services.scoring_scheme import bind_published_scheme
        await bind_published_scheme(self.session, profile.admission_region, profile.cohort_year)
        scheme = scoring_scheme_for_region(profile.admission_region, profile.cohort_year)
        subjects = set(scheme.counted_subjects) - {'pe'} if scheme else set()
        if subjects and subjects.issubset(payload.scores):
            total = sum(payload.scores[key] for key in subjects)
            if payload.score_includes_pe:
                total += payload.physical_score
            if abs(round(total, 2) - payload.total_score) > 1e-6:
                raise HTTPException(422, '成绩单总分与完整分科合计不一致，请核对分科和体育计入方式')

    @staticmethod
    def _short_exam_name(comparison_mode, exam_date, existing):
        kind = '专项' if comparison_mode == 'special' else '模考'
        base = f'{kind}-{exam_date.strftime("%y%m%d")}'
        used = {row.name for row in existing}
        if base not in used:
            return base
        suffix = 2
        while f'{base}-{suffix}' in used:
            suffix += 1
        return f'{base}-{suffix}'

    async def process_exam(self, owner_id: str, exam_id: str) -> bool:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exam = await self.exams.get(profile.id, exam_id)
        if not exam or exam.analysis_status == "completed":
            return False
        profile_id = profile.id
        max_attempts = max(1, settings.analysis_max_attempts)
        timeout = timedelta(minutes=settings.analysis_running_timeout_minutes)
        effective_cycle = self._effective_cycle_attempts_expr()
        # End the read transaction before atomic claim to prevent SQLite SHARED->RESERVED upgrade deadlocks.
        await self.session.commit()
        claimed_rowcount = 0
        started_at = datetime.now(timezone.utc)
        for lock_retry in range(4):
            started_at = datetime.now(timezone.utc)
            stale_cutoff = started_at - timeout
            try:
                claimed = await self.session.execute(
                    update(Exam)
                    .where(
                        Exam.id == exam_id,
                        Exam.profile_id == profile_id,
                        effective_cycle < max_attempts,
                        or_(
                            Exam.analysis_status.in_(["pending", "failed"]),
                            and_(Exam.analysis_status == "running", Exam.updated_at < stale_cutoff),
                        ),
                    )
                    .values(
                        analysis_status="running",
                        analysis_error=None,
                        analysis_attempts=Exam.analysis_attempts + 1,
                        analysis_cycle_attempts=effective_cycle + 1,
                        analysis_started_at=started_at,
                        analysis_finished_at=None,
                        analysis_duration_ms=None,
                        updated_at=started_at,
                    )
                    .execution_options(synchronize_session=False)
                )
                await self.session.commit()
                claimed_rowcount = claimed.rowcount or 0
                break
            except OperationalError as exc:
                await self.session.rollback()
                if not self._is_sqlite_locked(exc) or lock_retry == 3:
                    raise
                await asyncio.sleep(0.02 * (lock_retry + 1))
        if claimed_rowcount != 1:
            return False

        self.session.expire_all()
        profile = await self.session.get(StudentProfile, profile_id)
        exam = await self.exams.get(profile_id, exam_id)
        if not profile or not exam:
            return False
        revision = exam.revision
        attempt = exam.analysis_attempts
        cycle_attempt = exam.analysis_cycle_attempts
        started_perf = perf_counter()
        self._last_analysis_run_id = None
        error_type: str | None = None
        error_detail: str | None = None
        analysis_run_id: str | None = None
        try:
            if not profile.student_name or not profile.junior_school:
                raise ValueError("请先补充孩子称呼和所在初中，再重试分析")
            exams = await self.exams.list(profile.id)
            await self._analyze_exam(profile, exam, exams, publish_report=True)
            status, error = "completed", None
            analysis_run_id = self._last_analysis_run_id
        except Exception as exc:
            await self.session.rollback()
            status = "failed"
            error, error_type, error_detail = self._format_analysis_error(exc)

        finished_at = datetime.now(timezone.utc)
        duration_ms = max(0, round((perf_counter() - started_perf) * 1000))
        saved = await self.session.execute(
            update(Exam)
            .where(
                Exam.id == exam_id,
                Exam.profile_id == profile_id,
                Exam.revision == revision,
                Exam.analysis_attempts == attempt,
                Exam.analysis_status == "running",
            )
            .values(
                analysis_status=status,
                analysis_error=error,
                analysis_cycle_attempts=0 if status == "completed" else cycle_attempt,
                analysis_finished_at=finished_at,
                analysis_duration_ms=duration_ms,
                updated_at=finished_at,
            )
            .execution_options(synchronize_session=False)
        )
        if saved.rowcount != 1:
            await self.session.rollback()
            return False
        from app.services.usage_service import record_usage
        await record_usage(
            self.session,
            provider="internal",
            operation="analysis_complete" if status == "completed" else "analysis_failure",
            status="succeeded" if status == "completed" else "failed",
            owner_id=owner_id,
            metadata={
                "exam_id": exam_id,
                "revision": revision,
                "attempt": attempt,
                "cycle_attempt": cycle_attempt,
                "started_at": started_at.isoformat(),
                "finished_at": finished_at.isoformat(),
                "duration_ms": duration_ms,
                "analysis_run_id": analysis_run_id,
                "error_type": error_type,
                "error_message": error_detail,
                "external_calls": 0,
            },
        )
        await self.session.commit()
        return True

    async def request_retry(self, owner_id: str, exam_id: str) -> tuple[ExamRead, bool]:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exam = await self.exams.get(profile.id, exam_id)
        if not exam:
            raise HTTPException(status_code=404, detail="未找到这次成绩")
        if exam.analysis_status == "completed":
            return ExamRead.model_validate(exam), False
        now = datetime.now(timezone.utc)
        if exam.analysis_status == "running" and not self._is_running_stale(exam, now):
            return ExamRead.model_validate(exam), False
        max_attempts = max(1, settings.analysis_max_attempts)
        effective_cycle = self._effective_cycle_attempts(exam)
        if effective_cycle >= max_attempts:
            if exam.analysis_status == "running":
                await self._mark_stale_exhausted(exam, owner_id, now, max_attempts)
                await self.session.commit()
            raise HTTPException(
                status_code=409,
                detail=f"已达到本次分析允许的最大重试次数（{max_attempts}次），请核对成绩或档案信息后修改保存",
            )
        if exam.analysis_status == "pending":
            return ExamRead.model_validate(exam), True
        stale_cutoff = now - timedelta(minutes=settings.analysis_running_timeout_minutes)
        effective_expr = self._effective_cycle_attempts_expr()
        profile_id = profile.id
        await self.session.commit()
        updated = await self.session.execute(
            update(Exam)
            .where(
                Exam.id == exam_id,
                Exam.profile_id == profile_id,
                effective_expr < max_attempts,
                or_(
                    Exam.analysis_status == "failed",
                    and_(Exam.analysis_status == "running", Exam.updated_at < stale_cutoff),
                ),
            )
            .values(
                analysis_status="pending",
                analysis_cycle_attempts=effective_expr,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        await self.session.commit()
        self.session.expire_all()
        refreshed = await self.exams.get(profile_id, exam_id)
        return ExamRead.model_validate(refreshed or exam), (updated.rowcount or 0) == 1

    async def request_refresh(self, owner_id: str, exam_id: str | None = None) -> dict:
        profile = await self.profiles.get_or_create_demo(owner_id)
        if exam_id:
            exam = await self.exams.get(profile.id, exam_id)
            if not exam:
                raise HTTPException(404, "未找到这次成绩")
        else:
            exams = await self.exams.list(profile.id)
            if not exams:
                return {"scheduled": False}
            exam = exams[0]
            if exam.comparison_mode == "special":
                exam = next((item for item in exams if item.comparison_mode == "standard"), exam)
        now = datetime.now(timezone.utc)
        if exam.analysis_status == "pending" or (
            exam.analysis_status == "running" and not self._is_running_stale(exam, now)
        ):
            return {
                "scheduled": False,
                "exam_id": exam.id,
                "analysis_status": exam.analysis_status,
                "reason": "already_in_progress",
            }
        max_attempts = max(1, settings.analysis_max_attempts)
        effective_cycle = self._effective_cycle_attempts(exam)
        if exam.analysis_status in ("failed", "running") and effective_cycle >= max_attempts:
            if exam.analysis_status == "running":
                await self._mark_stale_exhausted(exam, owner_id, now, max_attempts)
                await self.session.commit()
            return {
                "scheduled": False,
                "exam_id": exam.id,
                "analysis_status": "failed",
                "reason": "max_attempts_reached",
            }
        stale_cutoff = now - timedelta(minutes=settings.analysis_running_timeout_minutes)
        effective_expr = self._effective_cycle_attempts_expr()
        target_exam_id = exam.id
        profile_id = profile.id
        await self.session.commit()
        for lock_retry in range(4):
            try:
                updated = await self.session.execute(
                    update(Exam)
                    .where(
                        Exam.id == target_exam_id,
                        Exam.profile_id == profile_id,
                        or_(
                            Exam.analysis_status == "completed",
                            and_(Exam.analysis_status == "failed", effective_expr < max_attempts),
                            and_(
                                Exam.analysis_status == "running",
                                Exam.updated_at < stale_cutoff,
                                effective_expr < max_attempts,
                            ),
                        ),
                    )
                    .values(
                        analysis_status="pending",
                        analysis_error=case((Exam.analysis_status == "completed", None), else_=Exam.analysis_error),
                        analysis_cycle_attempts=case(
                            (Exam.analysis_status == "completed", 0),
                            else_=effective_expr,
                        ),
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                )
                await self.session.commit()
                if (updated.rowcount or 0) == 1:
                    return {"scheduled": True, "exam_id": target_exam_id, "analysis_status": "pending"}
                return {
                    "scheduled": False,
                    "exam_id": target_exam_id,
                    "reason": "already_in_progress",
                }
            except OperationalError as exc:
                await self.session.rollback()
                if not self._is_sqlite_locked(exc) or lock_retry == 3:
                    raise
                await asyncio.sleep(0.02 * (lock_retry + 1))
        return {"scheduled": False, "exam_id": target_exam_id, "reason": "already_in_progress"}

    async def _mark_stale_exhausted(
        self, exam: Exam, owner_id: str, now: datetime, max_attempts: int
    ) -> bool:
        stale_cutoff = now - timedelta(minutes=settings.analysis_running_timeout_minutes)
        effective_cycle = self._effective_cycle_attempts(exam)
        started_at = self._as_utc(exam.analysis_started_at or exam.updated_at) or now
        duration_ms = max(0, round((now - started_at).total_seconds() * 1000))
        error_msg = f"分析任务超时且已达最大重试次数（{max_attempts}次）"
        updated = await self.session.execute(
            update(Exam)
            .where(
                Exam.id == exam.id,
                Exam.analysis_status == "running",
                Exam.updated_at < stale_cutoff,
            )
            .values(
                analysis_status="failed",
                analysis_error=error_msg,
                analysis_cycle_attempts=effective_cycle,
                analysis_finished_at=now,
                analysis_duration_ms=duration_ms,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        if (updated.rowcount or 0) != 1:
            return False
        from app.services.usage_service import record_usage
        await record_usage(
            self.session,
            provider="internal",
            operation="analysis_failure",
            status="failed",
            owner_id=owner_id,
            metadata={
                "exam_id": exam.id,
                "revision": exam.revision,
                "attempt": exam.analysis_attempts,
                "cycle_attempt": effective_cycle,
                "started_at": started_at.isoformat(),
                "finished_at": now.isoformat(),
                "duration_ms": duration_ms,
                "analysis_run_id": None,
                "error_type": "TimeoutError",
                "error_message": error_msg,
                "external_calls": 0,
            },
        )
        return True

    async def recover_stale_running_exams(self) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        stale_cutoff = now - timedelta(minutes=settings.analysis_running_timeout_minutes)
        max_attempts = max(1, settings.analysis_max_attempts)
        effective_expr = self._effective_cycle_attempts_expr()

        exhausted_rows = list(
            await self.session.execute(
                select(Exam, StudentProfile.owner_id)
                .join(StudentProfile, Exam.profile_id == StudentProfile.id)
                .where(
                    Exam.analysis_status == "running",
                    Exam.updated_at < stale_cutoff,
                    effective_expr >= max_attempts,
                )
            )
        )
        exhausted = 0
        for exam, owner_id in exhausted_rows:
            if await self._mark_stale_exhausted(exam, owner_id, now, max_attempts):
                exhausted += 1

        recovered_result = await self.session.execute(
            update(Exam)
            .where(
                Exam.analysis_status == "running",
                Exam.updated_at < stale_cutoff,
                effective_expr < max_attempts,
            )
            .values(
                analysis_status="pending",
                analysis_error="分析任务超时，已自动恢复待重试",
                analysis_cycle_attempts=effective_expr,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        recovered = recovered_result.rowcount or 0
        await self.session.commit()
        return {"recovered": recovered, "exhausted": exhausted}

    async def update_exam(self, owner_id: str, exam_id: str, payload: ExamCreate) -> ExamRead:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exam = await self.exams.get(profile.id, exam_id)
        if not exam:
            raise HTTPException(status_code=404, detail="未找到这次成绩")
        values = payload.model_dump(exclude={'submission_key'})
        if all(getattr(exam, key) == value for key, value in values.items()):
            return ExamRead.model_validate(exam)
        score_fields = ('scores', 'total_score', 'physical_score', 'score_includes_pe')
        if any(getattr(exam, key) != values[key] for key in score_fields):
            await self._validate_subject_total(profile, payload)
        from_date = min(exam.exam_date, payload.exam_date)
        exam = await self.exams.update(exam, {**values, 'analysis_status': 'pending', 'analysis_error': None,
                                               'analysis_cycle_attempts': 0,
                                               'revision': exam.revision + 1, 'updated_at': datetime.now(timezone.utc)})
        await self._record_exam_save(owner_id, exam)
        await self._invalidate_following_exams(profile.id, from_date, exam.id)
        await self.session.commit()
        return ExamRead.model_validate(exam)

    async def delete_exam(self, owner_id: str, exam_id: str) -> None:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exam = await self.exams.get(profile.id, exam_id)
        if not exam:
            raise HTTPException(status_code=404, detail="未找到这次成绩")

        # Invalidate in-flight work before removing reports it may have used.
        await self._invalidate_following_exams(profile.id, exam.exam_date, exam_id)
        runs = await self.session.scalars(select(AnalysisRun).where(AnalysisRun.profile_id == profile.id))
        affected_runs = [
            run for run in runs if run.exam_id == exam_id
            or any(row.get("id") == exam_id for row in (run.input_snapshot.get("history") or []))
        ]
        run_ids = {
            run.id for run in affected_runs
        }
        affected_exam_ids = {run.exam_id for run in affected_runs}
        reports = await self.session.scalars(select(StudentReport).where(StudentReport.profile_id == profile.id))
        exam_label = (exam.name, exam.exam_date.isoformat(), self._inclusive_total(exam))
        report_ids = []
        for report in reports:
            if report.exam_id == exam_id or report.analysis_run_id in run_ids:
                report_ids.append(report.id)
                continue
            # Older reports may contain an exam in the rendered history without
            # linking to the analysis run that recorded its ID.
            parent_history = (report.report_json.get("parent_analysis") or {}).get("history") or []
            report_history = (report.report_json.get("data") or {}).get("exams") or []
            if any(row.get("id") == exam_id for row in parent_history) or any(
                (row.get("label"), row.get("exam_date"), row.get("total_score")) == exam_label
                for row in report_history
            ):
                report_ids.append(report.id)
                affected_exam_ids.add(report.exam_id)

        affected_exam_ids.discard(exam_id)
        if affected_exam_ids:
            await self.session.execute(update(Exam).where(
                Exam.profile_id == profile.id, Exam.id.in_(affected_exam_ids),
                Exam.exam_date < exam.exam_date,
            ).values(
                analysis_status='pending',
                analysis_error=None,
                analysis_cycle_attempts=0,
                revision=Exam.revision + 1,
                updated_at=datetime.now(timezone.utc),
            ))
        if report_ids:
            await self.session.execute(delete(StudentReport).where(StudentReport.id.in_(report_ids)))
        if run_ids:
            await self.session.execute(delete(AnalysisRun).where(AnalysisRun.id.in_(run_ids)))
        consent_ids = select(ConsentRecord.id).where(ConsentRecord.profile_id == profile.id)
        await self.session.execute(delete(OutcomeSample).where(
            OutcomeSample.exam_id == exam_id, OutcomeSample.consent_id.in_(consent_ids),
        ))
        await self.session.delete(exam)
        await self.session.commit()

    async def _record_exam_save(self, owner_id: str, exam: Exam) -> None:
        from app.services.usage_service import record_usage
        await record_usage(self.session, operation='exam_confirmed', provider='internal',
                           owner_id=owner_id, metadata={'exam_id': exam.id})

    async def exam_entry_defaults(self, owner_id: str) -> dict:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exams = await self.exams.list(profile.id)
        if not exams:
            return {'physical_score': 60, 'grade_size': None, 'has_exams': False}
        saved = await self.session.scalar(select(UsageEvent).where(
            UsageEvent.owner_id == owner_id, UsageEvent.operation == 'exam_confirmed',
        ).order_by(UsageEvent.created_at.desc(), UsageEvent.id.desc()).limit(1))
        latest = next((exam for exam in exams if saved and exam.id == saved.metadata_json.get('exam_id')), None)
        if latest is None:
            latest = max(exams, key=lambda exam: (exam.created_at, exam.exam_date, exam.id))
        return {'physical_score': latest.physical_score if latest.physical_score is not None else 60,
                'grade_size': latest.grade_size, 'has_exams': True}

    async def list_exams(self, owner_id: str) -> list[ExamListItem]:
        profile = await self.profiles.get_or_create_demo(owner_id)
        scheme = scoring_scheme_for_region(profile.admission_region, profile.cohort_year)
        return [
            ExamListItem(
                **ExamRead.model_validate(exam).model_dump(exclude={"inclusive_total_score"}),
                inclusive_total_score=self._inclusive_total(exam),
                analysis_full_mark=self._analysis_full_mark(exam, scheme),
            )
            for exam in await self.exams.list(profile.id)
        ]

    async def get_exam(self, owner_id: str, exam_id: str) -> ExamRead:
        profile = await self.profiles.get_or_create_demo(owner_id)
        exam = await self.exams.get(profile.id, exam_id)
        if not exam:
            raise HTTPException(status_code=404, detail="未找到这次成绩")
        return ExamRead.model_validate(exam)

    async def reports(self, owner_id: str):
        profile = await self.profiles.get_or_create_demo(owner_id)
        return await StudentReportService(self.session).list_for_profile(profile.id)

    async def report_html(self, owner_id: str, report_id: str) -> str:
        profile = await self.profiles.get_or_create_demo(owner_id)
        report = await StudentReportService(self.session).get_for_profile(profile.id, report_id)
        return report.html_content

    async def report_detail(self, owner_id: str, report_id: str) -> StudentReportDetail:
        profile = await self.profiles.get_or_create_demo(owner_id)
        return await StudentReportService(self.session).detail_for_profile(profile.id, report_id)

    async def report_access_url(self, owner_id: str, report_id: str) -> str:
        profile = await self.profiles.get_or_create_demo(owner_id)
        service = StudentReportService(self.session)
        await service.get_for_profile(profile.id, report_id)
        return service.create_access_url(report_id)

    async def create_score_import(self, owner_id: str, file: UploadFile) -> ImportResponse:
        if file.content_type not in {"image/jpeg", "image/png", "image/webp"}:
            raise HTTPException(status_code=415, detail="仅支持 JPG、PNG 或 WebP 成绩截图")
        content = await file.read(settings.max_upload_size + 1)
        if len(content) > settings.max_upload_size:
            raise HTTPException(status_code=413, detail="图片不能超过 10MB")
        profile = await self.profiles.get_or_create_demo(owner_id)
        from app.services.scoring_scheme import bind_published_scheme
        await bind_published_scheme(self.session, profile.admission_region, profile.cohort_year)
        scheme = scoring_scheme_for_region(profile.admission_region, profile.cohort_year)
        academic = sorted(set(scheme.counted_subjects) - {'pe'}) if scheme else []
        content_hash = hashlib.sha256(content).hexdigest()
        previous_imports = list(await self.session.scalars(select(ScoreImport).where(ScoreImport.profile_id == profile.id)))
        cached = next((item for item in previous_imports if item.extracted_payload.get('_content_hash') == content_hash
                       and item.extracted_payload.get('_ocr_completed')
                       and item.extracted_payload.get('_parser_version') == SCORE_PARSER_VERSION
                       and item.extracted_payload.get('_academic_subjects') == academic), None)
        if cached:
            return ImportResponse(import_id=cached.id, status=cached.status,
                extraction=ExamCreate.model_validate(cached.extracted_payload), message='已读取同一截图的识别结果，请核对后保存',recognition_status='reused',
                pe_confirmation_required=cached.extracted_payload.get('_pe_confirmation_required', True),
                pe_detected=cached.extracted_payload.get('_pe_detected', False),
                exam_date_detected=cached.extracted_payload.get('_exam_date_detected', False),
                total_from_subjects=cached.extracted_payload.get('_total_from_subjects', False),
                total_detected=cached.extracted_payload.get('_total_detected', False))
        suffix = Path(file.filename or "score.png").suffix.lower() or ".png"
        stored_name = f"{uuid4()}{suffix}"
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        (settings.upload_dir / stored_name).write_bytes(content)

        candidate_data = None
        ocr_message = "图片已收到，请核对并补全本次成绩后保存。"
        if ocr_is_configured():
            try:
                from app.services.usage_service import measured_ocr
                result = await measured_ocr(self.session, content, operation='score_image_ocr',
                    recognize=recognize_image, owner_id=owner_id,metadata={'content_hash':content_hash,'cost_scope':'family'})
                candidate_data = parse_score_text(result.text, academic)
                # Supplier text is untrusted. Impossible ranks/scores must fall
                # back to manual confirmation while keeping the original file.
                ExamCreate.model_validate({**candidate_data,'score_includes_pe':candidate_data.get('score_includes_pe') is not False,'name':candidate_data.get('name') or '待确认成绩',
                    'exam_date':candidate_data.get('exam_date') or datetime.now(timezone.utc).date()})
                ocr_message = "已完成文字识别，请核对识别结果后保存。"
            except Exception:
                # OCR is an enhancement; a provider outage must not block manual entry.
                candidate_data = None
        candidate_data = candidate_data or {
            "name": "待确认成绩",
            "exam_date": __import__("datetime").date.today(),
            "total_score": 0,
            "scores": {"pe": 60},
            "physical_score": 60,
        }
        candidate = ExamCreate(
            name=candidate_data.get("name") or "待确认成绩",
            exam_date=candidate_data.get("exam_date") or __import__("datetime").date.today(),
            total_score=float(candidate_data.get("total_score") or 0),
            total_full_mark=candidate_data.get("total_full_mark"),
            score_includes_pe=candidate_data.get('score_includes_pe') is not False,
            scores=candidate_data.get("scores") or {},
            physical_score=candidate_data.get("physical_score", 60),
            class_rank=candidate_data.get("class_rank"),
            grade_rank=candidate_data.get("grade_rank"),
            grade_size=candidate_data.get("grade_size"),
        )
        score_import = ScoreImport(
            profile_id=profile.id,
            file_path=stored_name,
            status="awaiting_confirmation",
            extracted_payload={**candidate.model_dump(mode="json"), '_content_hash':content_hash, '_ocr_completed': bool(candidate_data and ocr_message.startswith('已完成')),
                '_parser_version':SCORE_PARSER_VERSION, '_academic_subjects':academic,
                '_pe_confirmation_required':candidate_data.get('pe_confirmation_required', True),
                '_pe_detected':candidate_data.get('pe_detected', False), '_exam_date_detected':bool(candidate_data.get('exam_date')) and ocr_message.startswith('已完成'),
                '_total_from_subjects':bool(candidate_data.get('total_from_subjects')), '_total_detected':bool(candidate_data.get('total_detected'))},
        )
        self.session.add(score_import)
        await self.session.commit()
        return ImportResponse(
            import_id=score_import.id,
            status=score_import.status,
            extraction=candidate,
            message=ocr_message,
            recognition_status='recognized' if ocr_message.startswith('已完成') else 'manual_required',
            pe_confirmation_required=candidate_data.get('pe_confirmation_required', True),
            pe_detected=candidate_data.get('pe_detected', False),
            exam_date_detected=bool(candidate_data.get('exam_date')) and ocr_message.startswith('已完成'),
            total_from_subjects=bool(candidate_data.get('total_from_subjects')),
            total_detected=bool(candidate_data.get('total_detected')),
        )

    def _build_first_screen(self, student_name: str, latest: Exam, forecast) -> HomeFirstScreen:
        """Create the compact, parent-facing status summary shown on the homepage."""
        current = forecast.current_snapshot
        projected = forecast.reasonable_projection
        source = current if current and current.position_available else projected
        total_range = (self._inclusive_total(latest), self._inclusive_total(latest))
        if total_range:
            score = str(total_range[0]) if total_range[0] == total_range[1] else f"{total_range[0]}–{total_range[1]}"
        else:
            score = str(self._inclusive_total(latest))
        full_mark = (
            latest.total_full_mark
            or (current.total_full_mark if current else None)
            or (projected.total_full_mark if projected else None)
        )
        score_rate = f"{self._inclusive_total(latest) / full_mark * 100:.1f}%" if full_mark else "—"
        grade_text = f"年级第 {latest.grade_rank} / {latest.grade_size} 名" if latest.grade_rank and latest.grade_size else "年级排名待补充"
        rank_range = source.estimated_rank_range if source and source.position_available else (0, 0)
        rank_text = f"预计全区第 {rank_range[0]:,}–{rank_range[1]:,} 名" if rank_range != (0, 0) else "学校范围仍需继续观察"
        if current and source is current and rank_range[0] == rank_range[1] and rank_range[0] > 0:
            rank_text = f"按本次分数换算：全区约第 {round(rank_range[0]/100)*100:,} 名"
        if rank_range != (0, 0):
            rank_text = f"预估全区排名：约第 {rank_range[0]:,}–{rank_range[1]:,} 名"
        tiers = source.school_tiers if source else {}
        school_tiers = [
            {"label": "冲刺", "schools": (tiers.get("reach") or [])[:2]},
            {"label": "匹配", "schools": (tiers.get("match") or [])[:2]},
            {"label": "保底", "schools": (tiers.get("safe") or [])[:2]},
        ]
        return HomeFirstScreen(
            student_name=student_name,
            score=score,
            full_mark=full_mark,
            score_rate=score_rate,
            grade_text=grade_text,
            class_text=f"班级第 {latest.class_rank} 名" if latest.class_rank else None,
            rank_text=rank_text,
            school_scope=(source.school_scope if source else None) or "学校范围仍需继续观察",
            clarity=source.clarity if source else "初步估算",
            school_tiers=[item for item in school_tiers if item["schools"]],
            rank_basis_note="结合已录入成绩和往年中考情况估算，后续随模考成绩和招生信息更新。" if rank_range != (0, 0) else None,
            safety_guardrail_warning=forecast.safety_guardrail_warning,
        )

    @staticmethod
    def _analysis_full_mark(exam: Exam, scheme: ScoringScheme | None) -> float | None:
        return exam.total_full_mark or (scheme.total_full_mark if scheme and exam.comparison_mode == "standard" else None)

    async def trend_data(self, owner_id: str) -> TrendResponse:
        """Return comparable exam trend points for the parent-facing score page."""
        profile = await self.profiles.get_or_create_demo(owner_id)
        exams = await self.exams.list(profile.id)
        if not exams:
            return TrendResponse(points=[])
        scheme = scoring_scheme_for_region(profile.admission_region, profile.cohort_year)
        points = []
        for exam in sorted(exams, key=lambda item: item.exam_date):
            inclusive_total = self._inclusive_total(exam)
            full_mark = self._analysis_full_mark(exam, scheme)
            run = await self.session.scalar(select(AnalysisRun).where(AnalysisRun.exam_id == exam.id).order_by(AnalysisRun.created_at.desc()).limit(1))
            forecast_dict = (run.result or {}).get("forecast") or {} if run else {}
            current_snap = forecast_dict.get("current_snapshot") or {}
            proj_snap = forecast_dict.get("reasonable_projection") or {}
            raw_cur = current_snap.get("estimated_rank_range")
            raw_proj = proj_snap.get("estimated_rank_range")
            current_range = (
                (int(raw_cur[0]), int(raw_cur[1]))
                if isinstance(raw_cur, (list, tuple)) and len(raw_cur) == 2 and raw_cur[0] > 0 and raw_cur[1] > 0
                else None
            )
            projected_range = (
                (int(raw_proj[0]), int(raw_proj[1]))
                if isinstance(raw_proj, (list, tuple)) and len(raw_proj) == 2 and raw_proj[0] > 0 and raw_proj[1] > 0
                else None
            )
            current_center = int(round((current_range[0] + current_range[1]) / 2)) if current_range else None
            raw_center = forecast_dict.get("current_rank")
            if projected_range:
                if isinstance(raw_center, (int, float)) and projected_range[0] <= raw_center <= projected_range[1]:
                    projected_center = int(round(raw_center))
                else:
                    projected_center = int(round((projected_range[0] + projected_range[1]) / 2))
            else:
                projected_center = None
            has_distinct_views = bool(forecast_dict.get("has_distinct_views", False))
            projection_basis = forecast_dict.get("projection_basis")
            primary_range = projected_range if (has_distinct_views and projected_range) else (current_range or projected_range)
            points.append(TrendPoint(
                exam_id=exam.id,
                exam_name=exam.name,
                exam_date=exam.exam_date,
                total_score=inclusive_total,
                full_mark=full_mark,
                score_rate=round(inclusive_total / full_mark * 100, 1) if full_mark else None,
                grade_percentile=round(exam.grade_rank / exam.grade_size * 100, 1) if exam.grade_rank and exam.grade_size else None,
                class_rank=exam.class_rank, grade_rank=exam.grade_rank,
                comparison_mode=exam.comparison_mode,
                estimated_rank_range=primary_range,
                projected_rank_range=projected_range,
                projected_rank_center=projected_center,
                current_rank_range=current_range,
                current_rank_center=current_center,
                has_distinct_views=has_distinct_views,
                projection_basis=projection_basis,
            ))
        return TrendResponse(points=points, full_mark_label=f"{scheme.total_full_mark:g}" if scheme else "")
