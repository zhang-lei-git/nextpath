from uuid import uuid4
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings


def test_library_revision_review_publish_preserves_other_schools_and_history(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','library-qa')
    h={'X-Data-Admin-Key':'library-qa'};region='学校库验收-'+uuid4().hex
    with TestClient(app) as client:
        evidence=client.post('/api/v1/data/evidence',headers=h,json={'title':'学校官方档案',
            'file_path':'internal/sample.pdf','excerpt':'内部资料摘录','url':'https://example.org/school'}).json()['id']
        def basic(name,code):
            f=client.post('/api/v1/data/facts',headers=h,json={'fact_type':'school','entity_name':name,'field':'学校基本信息',
                'region':region,'reference_year':2026,'scope':{'school_code':code,'campus':'本部'},
                'value':{'school_stage':'senior','short_name':name,'ownership':'公办','district':'示例区','school_code':code,'campus':'本部'},'evidence_ids':[evidence]}).json()
            client.post('/api/v1/data/facts/'+f['id']+'/review',headers=h,json={'decision':'approved'})
            return f
        a,b=basic('甲高中','001'),basic('乙高中','002')
        base=client.post('/api/v1/data/releases',headers=h,json={'name':'学校库','region':region,'reference_year':2026,
            'fact_ids':[a['id'],b['id']],'data_purpose':'school_directory','usable_for_prediction':False}).json()
        rows=client.get('/api/v1/data/school-library',headers=h,params={'region':region}).json()
        assert len(rows)==2
        filters = {'region':region,'reference_year':2027,'band':'all','district':'示例区','ownership':'公办','query':'001'}
        result = client.get('/api/v1/data/consumer/school-options', params=filters).json()
        assert [row['name'] for row in result['schools']] == ['甲高中']
        assert result['filters'] == {'district':['示例区'],'ownership':['公办']}
        assert not client.get('/api/v1/data/consumer/school-options', params={**filters,'ownership':'民办'}).json()['schools']
        school=next(r for r in rows if r['name']=='甲高中')
        args={'region':region,'reference_year':2026,'section':'basic','source_fact_id':a['id'],
            'value':{'address':'核验地址','aliases':['甲校']},'evidence_ids':[evidence],'reason':'核对地址'}
        revision=client.post('/api/v1/data/school-library/'+school['id']+'/revisions',headers=h,json=args)
        assert revision.status_code==201,revision.text
        fid=revision.json()['id']
        listed=client.get('/api/v1/data/ops/schools',headers=h,params={'region':region,'district':'示例区','missing':True,'page_size':1}).json()
        assert listed['total']==2 and len(listed['items'])==1
        by_code=client.get('/api/v1/data/ops/schools',headers=h,params={'region':region,'query':'001'}).json()
        assert by_code['items'][0]['has_pending_revision']
        assert by_code['districts']==['示例区']
        assert client.get('/api/v1/data/ops/schools',headers=h,params={'region':region,'complete':True}).json()['total']==0
        assert client.post(f'/api/v1/data/school-revisions/{fid}/publish',headers=h).status_code==422
        client.post(f'/api/v1/data/facts/{fid}/review',headers=h,json={'decision':'approved'})
        detail=client.get('/api/v1/data/school-library/'+school['id'],headers=h,params={'region':region}).json()
        assert [row['id'] for row in detail['approved_revisions']]==[fid]
        preview=client.get(f'/api/v1/data/school-revisions/{fid}/preview',headers=h).json()
        assert preview['after']['address']=='核验地址'
        consumer=lambda:client.get('/api/v1/data/consumer/schools/甲高中',params={'region':region,'reference_year':2027}).json()['facts']
        assert not any(f['value'].get('address') for f in consumer())
        public_evidence=consumer()[0]['evidence'][0]
        assert public_evidence['file_path'] is None and public_evidence['excerpt'] is None
        assert public_evidence['url']=='https://example.org/school'
        assert client.post(f'/api/v1/data/school-revisions/{fid}/publish',headers=h).status_code==200
        assert client.post(f'/api/v1/data/school-revisions/{fid}/publish',headers=h).json()['already_published']
        assert consumer()[0]['value']['address']=='核验地址'
        assert len(client.get('/api/v1/data/school-library',headers=h,params={'region':region}).json())==2
        old=client.get(f"/api/v1/data/releases/{base['id']}/facts",headers=h).json()
        assert next(f for f in old if f['id']==a['id'])['value'].get('address') is None
        assert client.post('/api/v1/data/releases/'+base['id']+'/restore',headers=h).status_code==200
        assert not any(f['value'].get('address') for f in consumer())
        # Invalid source identity and scope cannot be submitted silently.
        invalid={**args,'source_fact_id':b['id']}
        assert client.post('/api/v1/data/school-library/'+school['id']+'/revisions',headers=h,json=invalid).status_code==409
        invalid={**args,'section':'outcomes','value':{'first_tier_rate':1.5}}
        assert client.post('/api/v1/data/school-library/'+school['id']+'/revisions',headers=h,json=invalid).status_code==422
        assert client.get('/api/v1/data/school-library').status_code==403


def test_legacy_enrichment_import_is_idempotent_pending_and_preserves_sources(tmp_path,monkeypatch):
    import asyncio,importlib.util
    from pathlib import Path
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from sqlalchemy import select,func
    from app.domain.models import Base,DataFact,DataEvidence,DataRelease
    spec=importlib.util.spec_from_file_location('school_enrichment',Path(__file__).parents[1]/'scripts/import_school_enrichment.py')
    script=importlib.util.module_from_spec(spec);spec.loader.exec_module(script)
    path=tmp_path/'schools-data.js';path.write_text('''const SCHOOL_DATA=[{id:"a",name:"甲高中",code:"001",campus:"本部"}];
const SCHOOL_OUTCOME_DATA={minYear:2021,default:{note:"暂无"},a:{year:2023,firstTierRate:0.8,sourceTitle:"旧出处",sourceUrl:"https://example.org/report",note:"分母待核对"}};
const SCHOOL_CLASS_TYPE_DATA={default:{classes:[]},a:{sourceTitle:"旧班型",sourceUrl:"",classes:[{name:"实验班",count:null}]}};''')
    async def run():
        engine=create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "import.db"}')
        async with engine.begin() as c:await c.run_sync(Base.metadata.create_all)
        factory=async_sessionmaker(engine,expire_on_commit=False);monkeypatch.setattr(script,'SessionLocal',factory)
        await script.main(path);await script.main(path)
        async with factory() as session:
            facts=list(await session.scalars(select(DataFact)))
            assert len(facts)==2 and all(f.status=='pending_review' for f in facts)
            assert all(f.scope['needs_entity_review'] and f.evidence_ids for f in facts)
            assert next(f for f in facts if f.field=='升学表现').value['first_tier_rate']==.8
            assert await session.scalar(select(func.count()).select_from(DataRelease))==0
        await engine.dispose()
    asyncio.run(run())
