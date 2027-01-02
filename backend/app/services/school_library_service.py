"""School-centred view over existing evidence, facts and immutable releases."""
from collections import defaultdict
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException
from sqlalchemy import select

from app.domain.models import DataFact, DataRelease, DataReleaseItem, DataEvidence
from app.domain.schemas import DataFactCreate, DataReleaseCreate
from app.services.data_service import DataService


SECTIONS = {
    'basic': ('学校基本信息', {'short_name','aliases','school_stage','level','ownership','district','address','school_code','campus','summary','phone','website'}),
    'classes': ('班型与培养', {'summary','classes','source_title','source_url','note'}),
    'outcomes': ('升学表现', {'summary','cohort_year','sample_size','first_tier_rate','six_hundred_rate','high_score_count','double_first_class_rate','undergraduate_rate','statistical_scope','source_title','source_url','note'}),
    'conditions': ('就读条件', {'summary','boarding','tuition','management','transport','address','phone','website','note'}),
}


def school_identity(region, name, code='', campus=''):
    return str(uuid5(NAMESPACE_URL, f'nextpath-school:{region}:{code or name.strip()}:{campus or "本部"}'))


class SchoolLibraryService:
    def __init__(self,session):
        self.session=session
        self.data=DataService(session)

    async def schools(self, region='西安', year=2027, query=''):
        from app.services.school_reference import legacy_school
        facts=await self.data.repository.published_school_facts(region,year)
        grouped=defaultdict(list)
        for fact in facts:
            code=fact.scope.get('school_code') or fact.value.get('school_code') or ''
            campus=fact.scope.get('campus') or fact.value.get('campus') or '本部'
            grouped[(fact.entity_name,code,campus)].append(fact)
        rows=[]
        for (name,code,campus),items in grouped.items():
            basic=next((f.value for f in items if f.field in {'学校基本信息','学校档案'}),{})
            if basic.get('school_stage') != 'senior':continue
            if query and query.lower() not in ' '.join([name,code,basic.get('short_name') or '',*basic.get('aliases',[])]).lower():continue
            fields={f.field for f in items}
            reference = legacy_school(name, code, campus) if region == '西安' else None
            district = basic.get('district')
            if reference and (not district or (district == '雁塔区' and reference['district'] == '高新区')):
                district = reference['district']
            commuter_zone = None
            if region == '西安':
                from app.services.commuter_zone import align_display_district, resolve_commuter_zone
                commuter_zone = resolve_commuter_zone(name, district=district)
                district = align_display_district(name, district=district) or district
            rows.append(dict(id=school_identity(region,name,code,campus),name=name,school_code=code,campus=campus,
                aliases=[basic.get('short_name') or '',*basic.get('aliases',[])],
                district=district,commuter_zone=commuter_zone,ownership=basic.get('ownership'),level=basic.get('level'),sections=sorted(fields),
                missing_sections=[label for _,(label,_) in SECTIONS.items() if label not in fields],
                reference_year=max(f.reference_year for f in items)))
        return sorted(rows,key=lambda r:r['name'])

    async def page(self,region,year,query,page,size,district='',missing=False,complete=False):
        rows=await self.schools(region,year)
        from app.services.school_reference import school_districts
        districts=school_districts(r['district'] for r in rows)
        rows = [row for row in rows
            if (not district or row['district'] == district)
            and (not missing or row['missing_sections'])
            and (not complete or not row['missing_sections'])
            and query.lower() in ' '.join([row['name'], row['school_code'], *row['aliases']]).lower()]
        items = rows[(page-1)*size:page*size]
        pending = list(await self.session.scalars(select(DataFact).where(
            DataFact.region == region, DataFact.status == 'pending_review', DataFact.fact_type == 'school',
            DataFact.entity_name.in_([row['name'] for row in items])
        ))) if items else []
        pending_ids = {fact.scope.get('school_id') for fact in pending}
        for row in items:
            row['has_pending_revision'] = row['id'] in pending_ids
        return dict(items=items,total=len(rows),page=page,page_size=size,districts=districts)

    async def detail(self,school_id,region='西安',year=2027):
        school=next((r for r in await self.schools(region,year) if r['id']==school_id),None)
        if not school:raise HTTPException(404,'未找到已发布学校及校区')
        consumer=await self.data.consume('school',region,year,school['name'])
        def matches(fact):
            code=fact.scope.get('school_code') or fact.value.get('school_code')
            campus=fact.scope.get('campus') or fact.value.get('campus')
            return (not code or code==school['school_code']) and (not campus or campus==school['campus'])
        current=[{**f.model_dump(mode='json'),'evidence_ids':[e.id for e in f.evidence]} for f in consumer.facts if matches(f)]
        candidates=list(await self.session.scalars(select(DataFact).where(DataFact.entity_name==school['name'],
            DataFact.region==region,DataFact.status.in_(('pending_review', 'approved')))))
        revision_ids = [f.id for f in candidates if f.status == 'approved' and f.scope.get('school_id') == school_id]
        published_ids = set(await self.session.scalars(
            select(DataReleaseItem.fact_id).join(DataRelease).where(
                DataReleaseItem.fact_id.in_(revision_ids), DataRelease.environment == 'production',
                DataRelease.data_purpose == 'school_directory'
            )
        )) if revision_ids else set()
        approved_revisions = [
            dict(id=f.id, field=f.field, reference_year=f.reference_year, value=f.value, scope=f.scope, status=f.status)
            for f in candidates if f.status == 'approved' and f.scope.get('school_id') == school_id and f.id not in published_ids
        ]
        return dict(school=school,facts=current,candidates=[dict(id=f.id,field=f.field,year=f.reference_year,
            value=f.value,scope=f.scope,evidence_ids=f.evidence_ids,review_note=f.review_note)
            for f in candidates if f.status == 'pending_review' and matches(f)],
            approved_revisions=approved_revisions,
            sections=[dict(key=key,label=label,fields=sorted(fields)) for key,(label,fields) in SECTIONS.items()])

    async def revise(self,school_id,payload,actor):
        detail=await self.detail(school_id,payload.region,max(2027,payload.reference_year))
        school=detail['school']
        label,allowed=SECTIONS[payload.section]
        unknown=set(payload.value)-allowed
        if unknown:raise HTTPException(422,'不支持的学校字段：'+','.join(sorted(unknown)))
        if not payload.value or not any(v not in ('',None,[]) for v in payload.value.values()):raise HTTPException(422,'请填写修订内容')
        value=payload.value
        for key,item in value.items():
            if key in {'classes','aliases'}:
                if not isinstance(item,list) or any(not isinstance(v,str) or not v.strip() for v in item):
                    raise HTTPException(422,f'{key}须为非空文本列表')
            elif key.endswith('_rate'):
                if isinstance(item,bool) or not isinstance(item,(int,float)) or not 0<=item<=1:raise HTTPException(422,'升学比例必须在0至1之间')
            elif key in {'cohort_year','sample_size','high_score_count'}:
                if isinstance(item,bool) or not isinstance(item,int) or item<0:raise HTTPException(422,'人数、届别须为非负整数')
            elif not isinstance(item,str):raise HTTPException(422,f'{key}须为文本')
        if payload.section=='outcomes' and (not value.get('statistical_scope') or not value.get('cohort_year')):
            raise HTTPException(422,'升学表现须填写毕业届别和统计对象')
        if payload.section=='outcomes' and not 2000<=value['cohort_year']<=payload.reference_year:
            raise HTTPException(422,'毕业届别不能晚于资料年度')
        source_ids={f['id'] for f in detail['facts']}
        if payload.source_fact_id and payload.source_fact_id not in source_ids:
            raise HTTPException(409,'源事实不属于当前学校或已被替代，请刷新档案')
        # The UI sends the complete section. Empty strings explicitly clear a
        # field in its successor; the original published fact stays immutable.
        basic=next((f for f in detail['facts'] if f['field']==label and (not payload.source_fact_id or f['id']==payload.source_fact_id)),None)
        if basic and payload.source_fact_id is None:raise HTTPException(409,'已有栏目资料，请选择原记录修订')
        if payload.source_fact_id and not basic:raise HTTPException(422,'源事实不属于当前修订栏目')
        value={**(basic['value'] if basic else {}),**value}
        if payload.section=='basic':
            value.update(school_stage='senior',school_code=school['school_code'],campus=school['campus'])
        fact=await self.data.create_fact(DataFactCreate(fact_type='school',entity_name=school['name'],field=label,
            region=payload.region,reference_year=payload.reference_year,
            scope={'school_id':school_id,'school_code':school['school_code'],'campus':school['campus'],
                'section':payload.section,'supersedes_fact_id':payload.source_fact_id,'revision_reason':payload.reason},
            value=value,evidence_ids=payload.evidence_ids,confidence='observation'),actor)
        return fact

    async def publish(self,fact_id,actor,preview=False):
        fact=await self.data.repository.get_fact(fact_id)
        if not fact or fact.fact_type!='school' or not fact.scope.get('school_id'):
            raise HTTPException(422,'请选择学校库结构化修订记录')
        if fact.status!='approved':raise HTTPException(422,'修订必须审核通过后发布')
        if not fact.evidence_ids:raise HTTPException(422,'学校资料必须关联来源证据')
        source_id=fact.scope.get('supersedes_fact_id')
        current=await self.data.repository.published_school_facts(fact.region,fact.reference_year,fact.entity_name)
        if fact.id in {f.id for f in current}:
            return dict(already_published=True,fact_id=fact.id)
        if source_id and source_id not in {f.id for f in current}:
            raise HTTPException(409,'原资料已被更新，请核对新版本后重新修订')
        summary=dict(name=fact.entity_name,field=fact.field,year=fact.reference_year,
            before=next((f.value for f in current if f.id==source_id),None),after=fact.value,
            affects='学校详情；结构化资料不会自动修改预测参数')
        if preview:return summary
        # Carry forward the entire directory release for that year so a
        # single-school revision does not remove unrelated school records.
        base=await self.session.scalar(select(DataRelease).where(DataRelease.region==fact.region,
            DataRelease.reference_year==fact.reference_year,DataRelease.environment=='production',
            DataRelease.data_purpose=='school_directory').order_by(DataRelease.published_at.desc()).limit(1))
        result=await self.data.publish_release(DataReleaseCreate(name=f'学校资料修订-{fact.entity_name}-{fact.id[:8]}',
            region=fact.region,reference_year=fact.reference_year,fact_ids=[fact.id],base_release_id=base.id if base else None,
            remove_fact_ids=[source_id] if source_id else [],environment='production',data_purpose='school_directory',
            usable_for_prediction=False,notes=fact.scope.get('revision_reason')),actor)
        return dict(release=result.model_dump(mode='json'),change=summary)
