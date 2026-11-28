"""Operator queries: business data is browsed independently of release mechanics."""
import hashlib
import json
from datetime import datetime,timezone
from sqlalchemy import select,func,or_
from fastapi import HTTPException
from app.domain.models import DataFact,DataRelease,DataReleaseItem,DataIngestion,DataEvidence,CollectionRun,CollectionJob,OperationAlert,DataGap,StudentProfile
from app.domain.schemas import DataFactRead,DataFactReview,DataReleaseCreate
from app.services.data_service import DataService


def business_key(fact):
    return (fact.fact_type,fact.entity_name,fact.field,*(fact.scope.get(k) for k in ('campus','batch','admission_type','school_code')))


class OperationsService:
    def __init__(self,session):self.session=session;self.data=DataService(session)

    async def page(self,kind,page=1,size=20,query='',status=None,category=None,source=None):
        models={'facts':DataFact,'materials':DataIngestion,'runs':CollectionRun,'evidence':DataEvidence,'alerts':OperationAlert,'gaps':DataGap}
        model=models[kind];statement=select(model)
        if status and hasattr(model,'status'):statement=statement.where(model.status==status)
        if query:
            fields=[getattr(model,k) for k in ('entity_name','field','title','name') if hasattr(model,k)]
            if fields:statement=statement.where(or_(*(f.contains(query,autoescape=True) for f in fields)))
        if category and kind=='facts':statement=statement.where(model.fact_type==category)
        if source and kind in {'facts','materials'}:
            if kind=='facts':statement=statement.where(model.evidence_ids.contains('"'+source+'"'))
            else:statement=statement.where(model.ingestion_type==source)
        if kind=='runs' and source:statement=statement.where(model.trigger_type==source)
        total=await self.session.scalar(select(func.count()).select_from(statement.subquery()))
        order=getattr(model,'created_at',None)
        if order is None:order=model.captured_at
        rows=list(await self.session.scalars(statement.order_by(order.desc(),model.id.desc()).offset((page-1)*size).limit(size)))
        items=[]
        for row in rows:
            if kind=='facts':items.append(DataFactRead.model_validate(row).model_dump(mode='json'))
            else:
                fields={column.name:getattr(row,column.name) for column in model.__table__.columns}
                if kind=='materials':
                    fields.pop('extraction_text',None);fields.pop('suggested_facts',None)
                    fields['has_text']=bool(row.extraction_text)
                if kind=='runs':
                    job=await self.session.get(CollectionJob,row.job_id);fields['job_name']=job.name if job else '采集任务'
                items.append(fields)
        return dict(items=items,total=total,page=page,page_size=size)

    async def summary(self):
        facts=await self.session.execute(select(DataFact.status,func.count()).group_by(DataFact.status))
        statuses=dict(facts.all())
        return dict(pending_review=statuses.get('pending_review',0),approved=statuses.get('approved',0),
            open_alerts=await self.session.scalar(select(func.count()).select_from(OperationAlert).where(OperationAlert.status=='open')),
            open_gaps=await self.session.scalar(select(func.count()).select_from(DataGap).where(DataGap.status=='open')))

    async def business_data(self,page,size,query,category,region,year):
        now=datetime.now(timezone.utc)
        releases=list(await self.session.scalars(select(DataRelease).where(DataRelease.environment=='production',
            DataRelease.published_at<=now,DataRelease.valid_from.is_(None)|(DataRelease.valid_from<=now),
            DataRelease.valid_until.is_(None)|(DataRelease.valid_until>now),
            (DataRelease.data_purpose=='school_directory')|((DataRelease.data_purpose=='forecast')&DataRelease.usable_for_prediction.is_(True)))
            .order_by(DataRelease.published_at.desc(),DataRelease.id.desc())))
        latest={}
        for release in releases:latest.setdefault((release.region,release.reference_year,release.data_purpose),release.id)
        statement=select(DataFact).join(DataReleaseItem,DataReleaseItem.fact_id==DataFact.id).where(DataReleaseItem.release_id.in_(list(latest.values())))
        if region:statement=statement.where(DataFact.region==region)
        if year:statement=statement.where(DataFact.reference_year==year)
        if category in {'policy','admission','school'}:statement=statement.where(DataFact.fact_type==category)
        elif category=='population':statement=statement.where(or_(DataFact.field.contains('人数'),DataFact.field=='考生规模'))
        elif category=='distribution':statement=statement.where(DataFact.field.contains('一分一段'))
        elif category=='plans':statement=statement.where(DataFact.field.contains('招生计划'))
        if query:statement=statement.where(or_(DataFact.entity_name.contains(query,autoescape=True),DataFact.field.contains(query,autoescape=True)))
        statement=statement.distinct()
        total=await self.session.scalar(select(func.count()).select_from(statement.subquery()))
        rows=list(await self.session.scalars(statement.order_by(DataFact.reference_year.desc(),DataFact.entity_name,DataFact.id).offset((page-1)*size).limit(size)))
        return dict(items=[DataFactRead.model_validate(r).model_dump(mode='json') for r in rows],total=total,page=page,page_size=size)

    async def batch_review(self,ids,decision,note,actor):
        if not note.strip():raise HTTPException(422,'批量审核必须填写核对依据')
        results=[]
        for identity in dict.fromkeys(ids):
            fact=await self.session.get(DataFact,identity)
            if not fact or fact.status!='pending_review':results.append(dict(id=identity,status='skipped',reason='不存在或已处理'));continue
            scope=fact.scope
            if decision=='approved' and (scope.get('needs_entity_review') or scope.get('missing_fields') or scope.get('conflict_fact_ids') or not fact.evidence_ids):
                reasons = [f'待核对：{item}' for item in scope.get('missing_fields') or []]
                if scope.get('needs_entity_review'):
                    reasons.append('学校或业务对象待核对')
                if scope.get('conflict_fact_ids'):
                    reasons.append('存在待处理的冲突记录')
                if not fact.evidence_ids:
                    reasons.append('未关联原始证据')
                results.append(dict(id=identity,status='blocked',reason='；'.join(reasons)));continue
            await self.data.repository.review_fact(fact,decision,note,actor)
            results.append(dict(id=identity,status=decision))
        await self.session.commit()
        return dict(results=results,processed=sum(r['status'] in {'approved','rejected'} for r in results))

    async def release_preview(self,payload,mode):
        values=payload.model_dump()
        if mode=='incremental' and payload.remove_fact_ids:raise HTTPException(422,'停用记录请使用完整替换并核对停用清单')
        current=await self.session.scalar(select(DataRelease).where(DataRelease.region==payload.region,
            DataRelease.reference_year==payload.reference_year,DataRelease.environment==payload.environment,
            DataRelease.data_purpose==payload.data_purpose).order_by(DataRelease.published_at.desc(),DataRelease.id.desc()).limit(1))
        if mode=='incremental':values['base_release_id']=current.id if current else None
        else:values['base_release_id']=None
        selected=[]
        for identity in dict.fromkeys(payload.fact_ids):
            fact=await self.session.get(DataFact,identity)
            if not fact or fact.status!='approved':raise HTTPException(422,'所选数据包含未审核记录')
            if fact.region!=payload.region or fact.reference_year!=payload.reference_year:raise HTTPException(422,'所选记录地区、年度不同，请分批发布')
            if fact.scope.get('needs_entity_review') or fact.scope.get('missing_fields') or fact.scope.get('conflict_fact_ids'):
                raise HTTPException(422,'所选记录仍有未解决核对或冲突')
            selected.append(fact)
        keys=[business_key(f) for f in selected]
        if len(set(keys))!=len(keys):raise HTTPException(422,'同业务口径存在多条记录，请先解决冲突')
        if payload.data_purpose=='school_directory' and any(f.fact_type!='school' for f in selected):raise HTTPException(422,'学校资料批次只能包含学校事实')
        previous=await self.data.repository.all_facts_in_release(current.id) if current else []
        new_keys=set(keys);selected_ids={f.id for f in selected}
        added=[f for f in selected if business_key(f) not in {business_key(p) for p in previous}]
        changed=[f for f in selected if business_key(f) in {business_key(p) for p in previous} and f.id not in {p.id for p in previous}]
        removed=[f for f in previous if (mode=='replace' and business_key(f) not in new_keys) or f.id in payload.remove_fact_ids]
        kept=[f for f in previous if f.id not in {p.id for p in removed} and (business_key(f) not in new_keys or f.id in selected_ids)]
        changes=[dict(name=f.entity_name,field=f.field,year=f.reference_year,action=action) for action,items in [('新增',added),('替换',changed),('停用',removed)] for f in items]
        token=hashlib.sha256(json.dumps(dict(payload=values,mode=mode,current=current.id if current else None,
            facts=[DataFactRead.model_validate(f).model_dump(mode='json') for f in selected]),sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        return dict(payload=values,mode=mode,preview_token=token,current_release_id=current.id if current else None,
            counts=dict(added=len(added),changed=len(changed),removed=len(removed),kept=len(kept)),changes=changes,
            impact=dict(regions=[payload.region],years=[payload.reference_year],schools=sorted({f.entity_name for f in [*selected,*removed]}),
                target_families=await self.session.scalar(select(func.count()).select_from(StudentProfile)),
                family_count_note='系统家庭总数上界，尚非逐家庭重算影响数',
                consumer='学校资料' if payload.data_purpose=='school_directory' else '当前业务数据及后续分析；旧报告保留'))

    async def release_apply(self,payload,mode,token,actor):
        preview=await self.release_preview(payload,mode)
        if preview['preview_token']!=token:raise HTTPException(409,'数据或当前版本发生变化，请重新预览')
        result=await self.data.publish_release(DataReleaseCreate(**preview['payload']),actor)
        return dict(release=result,counts=preview['counts'])
