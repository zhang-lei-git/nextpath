from copy import deepcopy
import asyncio
from fastapi import HTTPException
from sqlalchemy import select, desc
from app.domain.models import AnalysisRun
from app.services.analysis_model_service import AnalysisModelService
from app.services.model_artifacts import replay


class ModelEvaluationService:
    def __init__(self,session):
        self.session=session

    async def compare(self,model_id,run_id):
        model=await AnalysisModelService(self.session).repository.model_by_id(model_id)
        run=await self.session.get(AnalysisRun,run_id)
        if not model or not run:
            raise HTTPException(404,'未找到模型或分析记录')
        snapshot=run.input_snapshot
        if not snapshot.get('artifact_id') or not snapshot.get('replay_context'):
            raise HTTPException(422,'此历史分析未保存可重放制品，请选择新分析记录')
        context=deepcopy(snapshot['replay_context'])
        if model.region != '西安' or context['inputs'].get('admission_region') != '西安城六区':
            raise HTTPException(422,'模型和分析地区不一致')
        try:
            baseline=await asyncio.to_thread(replay,snapshot['artifact_id'],context)
            if model.analysis_type=='annual_distribution': context['annual_parameters']=model.parameters
            elif model.analysis_type=='school_boundary':context['boundary_parameters']=model.parameters
            elif model.analysis_type == 'position':
                components=snapshot.get('component_parameters',{})
                context['position_parameters']={**model.parameters,
                    **components.get('current_level',{}),**components.get('school_mapping',{}),**components.get('exam_scenarios',{})}
            elif model.analysis_type=='score_forecast':
                from app.services.forecast_calibration import score_profile
                context['position_parameters'].pop('paired_score_profile',None)
                profile=score_profile(snapshot.get('score_calibration_samples',[]),int(model.parameters.get('paired_score_min_samples',15)))
                if profile:context['position_parameters']['paired_score_profile']=profile
            elif model.analysis_type in {'current_level','school_mapping','exam_scenarios'}:
                context['position_parameters'].update(model.parameters)
            else:
                raise ValueError('此模型类型尚无重放契约')
            candidate=await asyncio.to_thread(replay,snapshot['artifact_id'],context)
        except (ValueError,FileNotFoundError,TimeoutError) as error:
            raise HTTPException(422,str(error))
        rows=[]
        for key in ('current_snapshot','reasonable_projection'):
            old,new=baseline.get(key),candidate.get(key)
            rows.append({'scenario':key,'before':old,'after':new,'changed':old!=new})
        return dict(artifact_id=snapshot['artifact_id'],analysis_run_id=run.id,model_id=model.id,
            rows=rows,baseline_outcomes=baseline['exam_outcomes'],candidate_outcomes=candidate['exam_outcomes'],
            scope='固定输入与制品的参数影子比较，不修改家庭结果，不代表预测精度验证',
            persisted_forecast_matches=all(baseline.get(key)==run.result.get('forecast',{}).get(key)
                for key in ('estimated_rank_range','projected_total_range','exam_outcomes')))

    async def recent_runs(self):
        runs=list(await self.session.scalars(select(AnalysisRun).order_by(desc(AnalysisRun.created_at)).limit(30)))
        return [dict(id=r.id,created_at=r.created_at,artifact_available=bool(r.input_snapshot.get('artifact_id')),
            model_versions=r.model_versions) for r in runs]
