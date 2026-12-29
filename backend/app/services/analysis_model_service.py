import hashlib
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from sqlalchemy import select

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.models import AnalysisModelVersion, AnalysisRun, AnalysisValidationRun, PositionCalibrationSample
from app.domain.schemas import (
    AnalysisModelRead, AnalysisModelUpdate, AnalysisValidationCreate, AnalysisValidationRead,
    PositionCalibrationSampleCreate, PositionCalibrationSampleRead, PositionCalibrationSampleReview,
)
from app.repositories.analysis_repository import AnalysisRepository


DEFAULT_POSITION_PARAMETERS = {
    "engine_contract": "position-fusion-pe-default-60-score-linked-projection-v1",
    "rank_interval_ratio": 0.06,
    "minimum_rank_interval": 400,
    "grade_rank_weight": 0,
    "trend_weight": 0,
    "school_mapping_min_samples": 15,
    "school_mapping_weight": 0.35,
    "score_channel_base_uncertainty_pp": 8.0,
    "rank_channel_prior_uncertainty_pp": 12.0,
    "rank_channel_calibrated_uncertainty_pp": 5.0,
    "rank_channel_min_samples": 15,
    "fusion_conflict_threshold_pp": 8.0,
    "fusion_conflict_uncertainty_multiplier": 1.35,
    "fusion_correlation_inflation": 1.25,
    "difficulty_stage_uncertainty_pp": {"一模": 6.0, "二模": 5.0, "三模": 4.0, "月考": 8.0, "期中": 8.0, "期末": 7.0, "周测": 10.0},
    "school_difficulty_profiles": {},
    "difficulty_profile_min_samples": 20,
    "score_projection_trend_weight": 0.6,
    "score_projection_max_trend_points": 24.0,
    "score_projection_range_points": 10.0,
    "score_projection_volatility_weight": 0.5,
    "score_projection_max_volatility_points": 12.0,
    "rank_projection_trend_weight": 0.5,
    "rank_projection_max_shift_pp": 5.0,
    "score_projection_reference_days": 90,
    "score_projection_min_time_factor": 0.15,
    "target_exam_month": 6,
    "target_exam_day": 21,
}

DEFAULT_ANNUAL_DISTRIBUTION_PARAMETERS = {
    "engine_contract": "annual-distribution-target-curve-v1",
    "candidate_count_multiplier": 1.0,
    "target_score_shift": 0.0,
    "rank_interval_ratio": 0.08,
    "minimum_rank_interval": 600,
}

DEFAULT_SCHOOL_BOUNDARY_PARAMETERS = {
    "engine_contract": "school-boundary-position-range-v1",
    "year_decay": 0.75,
    "plan_elasticity": 0.7,
    "max_plan_adjustment_ratio": 0.3,
    "minimum_boundary_width_pp": 0.8,
    "preferred_observation_count": 3,
    "sparse_data_extra_width_pp": 1.5,
    "anomaly_weight": 0.35,
    "anomaly_extra_width_pp": 0.8,
}


class AnalysisModelService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = AnalysisRepository(session)

    async def active_position_model(self, region: str) -> AnalysisModelVersion:
        model = await self.repository.active_position_model(region)
        if model:
            return model
        raise HTTPException(status_code=503, detail='位置模型尚未初始化，请在后台初始化基线')

    async def active_annual_distribution_model(self, region: str) -> AnalysisModelVersion:
        model = await self.repository.active_model(region, "annual_distribution")
        if model:
            return model
        raise HTTPException(status_code=503, detail='年度分布模型尚未初始化，请在后台初始化基线')

    async def active_school_boundary_model(self, region: str) -> AnalysisModelVersion:
        model = await self.repository.active_model(region, "school_boundary")
        if model:
            return model
        raise HTTPException(status_code=503, detail='学校边界模型尚未初始化，请在后台初始化基线')

    async def list_models(self) -> list[AnalysisModelRead]:
        return [AnalysisModelRead.model_validate(model) for model in await self.repository.list_models()]

    async def initialize_baselines(self, region: str = '西安'):
        definitions = [
            ('position','一分一段位置模型',DEFAULT_POSITION_PARAMETERS),
            ('annual_distribution','目标年度分数位次曲线',DEFAULT_ANNUAL_DISTRIBUTION_PARAMETERS),
            ('school_boundary','高中录取边界模型',DEFAULT_SCHOOL_BOUNDARY_PARAMETERS),
        ]
        for kind, name, parameters in (
            ('score_forecast','中考分数校准模型',{'paired_score_min_samples':15}),
            ('current_level', '当前水平综合模型', {'current_history_decay': .7}),
            ('school_mapping', '校内位置映射模型', {'rank_channel_min_samples':15,'rank_channel_calibrated_uncertainty_pp':5}),
            ('exam_scenarios', '中考三情景模型', {'score_projection_trend_weight':.6,'score_projection_max_trend_points':24,
                'score_projection_range_points':10,'score_projection_reference_days':90,'score_projection_min_time_factor':.15}),
        ):
            definitions.append((kind,name,parameters))
        for kind,name,parameters in definitions:
            existing = [m for m in await self.repository.list_models() if m.analysis_type == kind and m.region == region]
            if existing:
                continue  # never resurrect a deliberately inactive model
            await self.repository.add_model(AnalysisModelVersion(name=name,version=f'{kind}-baseline-v1-{region}',
                region=region,analysis_type=kind,status='active',parameters=parameters,
                quality_metrics={'validation_status':'initial_baseline','limitations':'初始规则估算，尚无独立跨届精度证明'}))
        await self.session.commit()

    async def active_component_model(self, region, kind, name, parameters):
        model = await self.repository.active_model(region, kind)
        if model:
            return model
        raise HTTPException(status_code=503, detail=f'{name}尚未初始化，请在后台初始化基线')

    async def update_model(self, model_id: str, payload: AnalysisModelUpdate) -> AnalysisModelRead:
        model = await self.repository.model_by_id(model_id)
        if not model:
            raise HTTPException(status_code=404, detail="未找到分析模型")
        merged_parameters = {**model.parameters, **payload.parameters}
        if model.analysis_type == 'annual_distribution':
            for bool_key, label in (
                ('require_compatible_curve', '计分口径一致性开关'),
                ('preserve_pe_floor', '体育底数分离开关'),
            ):
                if bool_key in merged_parameters and not isinstance(merged_parameters[bool_key], bool):
                    raise HTTPException(status_code=422, detail=f'{label}须为布尔值')
        for bool_key, label in (('adaptive_parent_rank_interval', '位次区间自适应开关'),):
            if bool_key in merged_parameters and not isinstance(merged_parameters[bool_key], bool):
                raise HTTPException(status_code=422, detail=f'{label}须为布尔值')
        enum_choices = {
            'score_uncertainty_mode': {'flat_pp_v1', 'score_space_v2'},
            'fit_mode': {'legacy_v1', 'center_gap_v2'},
            'robust_trend_mode': {'legacy_v1', 'median_damped_v2'},
            'boundary_mode': {'legacy_v1', 'supply_heteroscedastic_v2'},
        }
        for key, allowed in enum_choices.items():
            if key in merged_parameters and merged_parameters[key] not in allowed:
                raise HTTPException(status_code=422, detail=f'{key} 仅支持 {sorted(allowed)}')
        from math import isfinite
        for key, value in merged_parameters.items():
            if isinstance(value, (int,float)) and not isinstance(value,bool) and not isfinite(value):
                raise HTTPException(status_code=422, detail=f'{key}不是有效数值')
        generic_bounds = {
            'current_history_decay': (.01, 1),
            'candidate_count_multiplier': (.1, 3),
            'pe_full_mark': (0, 200),
            'target_score_shift': (-200, 200),
            'rank_interval_ratio': (0, 1),
            'minimum_rank_interval': (1, 100000),
            'score_channel_base_uncertainty_pp': (.1, 30),
            'score_channel_min_uncertainty_pp': (.1, 20),
            'score_channel_half_width_points': (1, 30),
            'score_channel_min_half_width_points': (1, 20),
            'score_channel_max_half_width_points': (2, 40),
            'max_parent_rank_interval_pp': (1, 50),
            'max_parent_rank_interval': (500, 100000),
            'recommendation_match_pp': (.5, 15),
            'recommendation_reach_pp': (1, 25),
            'recommendation_safe_min_gap_pp': (.5, 15),
            'recommendation_safe_window_pp': (1, 30),
            'recommendation_safe_edge_margin_pp': (.1, 15),
            'school_tier_display_limit': (1, 10),
            'robust_trend_damping': (0, 1),
            'robust_min_time_factor': (.1, 1),
            'score_projection_trend_weight': (0, 1),
            'score_projection_max_trend_points': (0, 100),
            'score_projection_range_points': (.1, 100),
            'rank_channel_min_samples': (2, 10000),
            'paired_score_min_samples': (2, 10000),
        }
        for key,(low,high) in generic_bounds.items():
            if key in merged_parameters and (isinstance(merged_parameters[key],bool) or not isinstance(merged_parameters[key],(int,float)) or not low <= merged_parameters[key] <= high):
                raise HTTPException(status_code=422, detail=f'{key}应在{low}至{high}之间')
        if (
            'score_channel_min_half_width_points' in merged_parameters
            and 'score_channel_max_half_width_points' in merged_parameters
            and merged_parameters['score_channel_min_half_width_points'] > merged_parameters['score_channel_max_half_width_points']
        ):
            raise HTTPException(status_code=422, detail='score_channel_min_half_width_points 不能大于 score_channel_max_half_width_points')
        if model.analysis_type == 'school_boundary':
            from math import isfinite
            bounds = {
                'year_decay': (0.1, 1), 'plan_elasticity': (0, 2),
                'max_plan_adjustment_ratio': (0, 1), 'minimum_boundary_width_pp': (0.01, 30),
                'preferred_observation_count': (1, 10), 'sparse_data_extra_width_pp': (0, 30),
                'anomaly_weight': (0.01, 1), 'anomaly_extra_width_pp': (0, 30),
            }
            for key, (low, high) in bounds.items():
                value = merged_parameters.get(key, DEFAULT_SCHOOL_BOUNDARY_PARAMETERS[key])
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or not low <= value <= high:
                    raise HTTPException(status_code=422, detail=f'{key} 必须在 {low} 至 {high} 之间')
                if key == 'preferred_observation_count' and int(value) != value:
                    raise HTTPException(status_code=422, detail='历史年度数必须是整数')
            v2_boundary_bounds = {
                'citywide_supply_weight': (0, 1.5),
                'school_seat_weight': (0, 1.5),
                'min_rank_half_width': (50, 20000),
                'relative_rank_width': (0.01, 0.5),
                'supply_envelope_weight': (0, 2.0),
                'sparse_extra_rank_ratio': (0, 0.3),
                'sparse_extra_min_rank': (0, 10000),
                'anomaly_extra_rank_ratio': (0, 0.5),
                'anomaly_extra_min_rank': (0, 10000),
            }
            for key, (low, high) in v2_boundary_bounds.items():
                if key in merged_parameters:
                    value = merged_parameters[key]
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or not low <= value <= high:
                        raise HTTPException(status_code=422, detail=f'{key} 必须在 {low} 至 {high} 之间')
            if 'legacy_historical_plan_adjustment' in merged_parameters and not isinstance(merged_parameters['legacy_historical_plan_adjustment'], bool):
                raise HTTPException(status_code=422, detail='legacy_historical_plan_adjustment 须为布尔值')
        if merged_parameters == model.parameters and payload.status == model.status:
            return AnalysisModelRead.model_validate(model)
        version = await self._next_revision(model.version)
        successor = await self.repository.add_model(AnalysisModelVersion(
            name=model.name,
            version=version,
            analysis_type=model.analysis_type,
            region=model.region,
            status="candidate",
            parameters=merged_parameters,
            quality_metrics={**model.quality_metrics, "parent_version": model.version, "release_validation_passed":False},
        ))
        await self.session.commit()
        return AnalysisModelRead.model_validate(successor)

    async def activate_model(self, model_id: str) -> AnalysisModelRead:
        model = await self.repository.model_by_id(model_id)
        if not model:
            raise HTTPException(status_code=404, detail="未找到分析模型")
        validations = await self.repository.list_validations(model_id)
        if not model.quality_metrics.get('release_validation_passed'):
            raise HTTPException(status_code=422, detail="模型至少需要一条有样本量的验证记录后才能启用")
        if model.status == 'active':
            return AnalysisModelRead.model_validate(model)
        for sibling in await self.repository.list_models():
            if sibling.analysis_type == model.analysis_type and sibling.region == model.region and sibling.id != model.id and sibling.status == "active":
                sibling.status = "inactive"
        model.status = "active"
        from app.services.student_service import StudentService
        await StudentService(self.session).queue_reference_refresh(model.region)
        await self.session.commit()
        await self.session.refresh(model)
        return AnalysisModelRead.model_validate(model)

    async def _next_revision(self, version: str) -> str:
        base_version = version.rsplit(".r", 1)[0]
        existing_versions = {item.version for item in await self.repository.list_models()}
        revision = 2
        candidate = f"{base_version}.r{revision}"
        while candidate in existing_versions:
            revision += 1
            candidate = f"{base_version}.r{revision}"
        return candidate

    async def validations(self, model_id: str) -> list[AnalysisValidationRead]:
        if not await self.repository.model_by_id(model_id):
            raise HTTPException(status_code=404, detail="未找到分析模型")
        return [AnalysisValidationRead.model_validate(item) for item in await self.repository.list_validations(model_id)]

    async def add_validation(self, model_id: str, payload: AnalysisValidationCreate) -> AnalysisValidationRead:
        model = await self.repository.model_by_id(model_id)
        if not model:
            raise HTTPException(status_code=404, detail="未找到分析模型")
        if payload.passed and (payload.sample_size < 1 or not payload.notes):
            raise HTTPException(status_code=422, detail='验证通过需要有效样本量与验证依据说明')
        values = payload.model_dump(exclude={'passed','evaluation_kind'})
        values['notes'] = f"[{payload.evaluation_kind}; {'passed' if payload.passed else 'not_passed'}] {payload.notes or ''}"
        record = await self.repository.add_validation(AnalysisValidationRun(model_id=model_id, **values))
        model.quality_metrics = {**model.quality_metrics, 'release_validation_passed':payload.passed,
                                'evaluation_kind':payload.evaluation_kind, 'validation_id':record.id,
                                'validation_sample_size':payload.sample_size}
        await self.session.commit()
        return AnalysisValidationRead.model_validate(record)

    async def calibration_samples(
        self,
        *,
        region: str | None = None,
        junior_school: str | None = None,
        assessment_stage: str | None = None,
        approved_only: bool = False,
    ) -> list[PositionCalibrationSampleRead]:
        items = await self.repository.list_calibration_samples(
            region=region,
            junior_school=junior_school,
            assessment_stage=assessment_stage,
            approved_only=approved_only,
        )
        return [PositionCalibrationSampleRead.model_validate(item) for item in items]

    async def calibration_samples_for_prediction(
        self,
        *,
        region: str,
        junior_school: str | None,
        class_type_standard: str | None,
        assessment_stage: str | None,
        minimum_samples: int,
        target_year: int | None = None,
        purpose: str | None = None,
        full_mark: float | None = None,
    ) -> tuple[list[PositionCalibrationSampleRead], str]:
        from app.domain.models import CalibrationDataset
        dataset=await self.session.scalar(select(CalibrationDataset).where(CalibrationDataset.region==region,CalibrationDataset.status=='active').order_by(CalibrationDataset.created_at.desc()).limit(1))
        items=[SimpleNamespace(**row,dataset_id=dataset.id) for row in dataset.samples] if dataset else []
        items=[item for item in items if (not assessment_stage or item.assessment_stage==assessment_stage)]
        if target_year: items = [item for item in items if item.cohort_year < target_year]
        if purpose == 'rank':
            items = [item for item in items if all(getattr(item, key, None) for key in ('grade_rank','grade_size','final_city_rank','final_candidate_count'))]
        elif purpose == 'score':
            items = [item for item in items if full_mark and getattr(item,'mock_full_mark',None)==full_mark and getattr(item,'final_full_mark',None)==full_mark and getattr(item,'mock_total_score',None) is not None and getattr(item,'final_total_score',None) is not None]
        school_levels={getattr(item,'school_level',None) for item in items if item.junior_school==junior_school and getattr(item,'school_level',None)}
        school_level=next(iter(school_levels)) if len(school_levels)==1 else None
        levels = (
            ("same_school_class_stage", [item for item in items if item.junior_school == junior_school and item.class_type_standard == class_type_standard]),
            ("same_school_stage", [item for item in items if item.junior_school == junior_school]),
            ("same_level_class_stage", [item for item in items if school_level and getattr(item,'school_level',None)==school_level and item.class_type_standard==class_type_standard]),
            ("same_level_stage", [item for item in items if school_level and getattr(item,'school_level',None)==school_level]),
            ("region_stage", items),
        )
        for level, matches in levels:
            unique = {}
            for item in matches:
                key = (item.cohort_year, getattr(item,"anonymous_group",None) or item.id)
                unique.setdefault(key,item)
            if len(unique) >= minimum_samples:
                return list(unique.values()), level
        return (levels[0][1] or levels[1][1] or items), "insufficient_prior"

    async def add_calibration_sample(
        self, payload: PositionCalibrationSampleCreate
    ) -> PositionCalibrationSampleRead:
        record = await self.repository.add_calibration_sample(PositionCalibrationSample(**payload.model_dump()))
        await self.session.commit()
        return PositionCalibrationSampleRead.model_validate(record)

    async def review_calibration_sample(
        self, sample_id: str, payload: PositionCalibrationSampleReview
    ) -> PositionCalibrationSampleRead:
        sample = await self.repository.calibration_sample_by_id(sample_id)
        if not sample:
            raise HTTPException(status_code=404, detail="未找到校准样本")
        if payload.decision=='approved' and (not payload.note or not payload.note.strip()):
            raise HTTPException(422,'请填写样本核验依据')
        sample.status = payload.decision
        sample.review_note = payload.note
        sample.reviewed_at = datetime.now(timezone.utc)
        await self.session.commit()
        await self.session.refresh(sample)
        return PositionCalibrationSampleRead.model_validate(sample)

    @staticmethod
    def assessment_stage(exam_name: str) -> str | None:
        normalized = exam_name.replace(" ", "")
        for stage in ("一模", "二模", "三模", "期中", "期末", "月考", "周测"):
            if stage in normalized:
                return stage
        return None

    async def record_run(
        self,
        *,
        profile_id: str,
        exam_id: str,
        data_release_id: str | None,
        model_id: str,
        input_snapshot: dict,
        result: dict,
        exam_at: datetime | None = None,
        run_at: datetime | None = None,
        data_cutoff_at: datetime | None = None,
        status: str = "completed",
        model_versions: dict | None = None,
        commit: bool = True,
    ) -> AnalysisRun:
        fingerprint_source = {"profile": profile_id, "exam": exam_id, "release": data_release_id, "model": model_id, "models":model_versions, "input": input_snapshot}
        fingerprint = hashlib.sha256(json.dumps(fingerprint_source, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        existing = await self.repository.run_by_fingerprint(fingerprint)
        if existing:
            return existing
        run = await self.repository.add_run(AnalysisRun(
            fingerprint=fingerprint,
            profile_id=profile_id,
            exam_id=exam_id,
            data_release_id=data_release_id,
            model_id=model_id,
            exam_at=exam_at,
            run_at=run_at or datetime.now(timezone.utc),
            data_cutoff_at=data_cutoff_at,
            status=status,
            model_versions=model_versions or {},
            input_snapshot=input_snapshot,
            result=result,
        ))
        if commit:
            await self.session.commit()
        return run
