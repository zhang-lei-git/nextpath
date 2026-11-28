from uuid import uuid4
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings


def test_paginated_review_and_release_preview_prevent_accidental_loss(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','ops-qa');h={'X-Data-Admin-Key':'ops-qa'};region='ops-'+uuid4().hex
    with TestClient(app) as c:
        eid=c.post('/api/v1/data/evidence',headers=h,json={'title':'证据'}).json()['id']
        def fact(name,score):return c.post('/api/v1/data/facts',headers=h,json={'fact_type':'admission','entity_name':name,'field':'录取参考线','region':region,'reference_year':2025,'value':{'score':score},'evidence_ids':[eid]}).json()['id']
        a,b=fact('甲',500),fact('乙',490)
        r=c.post('/api/v1/data/ops/batch-review',headers=h,json={'fact_ids':[a,b],'decision':'approved','note':'原文核对'})
        assert r.status_code==200 and r.json()['processed']==2
        body={'name':'初版','region':region,'reference_year':2025,'fact_ids':[a,b]}
        def preview(body,mode='incremental'):return c.post('/api/v1/data/ops/release-preview',headers=h,json={'release':body,'mode':mode}).json()
        p=preview(body)
        assert p['counts']['added']==2
        assert c.post('/api/v1/data/ops/release-apply',headers=h,json={'release':body,'preview_token':p['preview_token']}).status_code==200
        new=fact('甲',510);c.post('/api/v1/data/ops/batch-review',headers=h,json={'fact_ids':[new],'decision':'approved','note':'核对修正'})
        body={**body,'name':'修正','fact_ids':[new]};p=preview(body)
        assert p['counts']=={'added':0,'changed':1,'removed':0,'kept':1}
        assert preview(body,'replace')['counts']['removed']==1
        assert c.post('/api/v1/data/ops/release-apply',headers=h,json={'release':body,'preview_token':'stale'}).status_code==409
        assert c.post('/api/v1/data/ops/release-apply',headers=h,json={'release':body,'preview_token':p['preview_token']}).status_code==200
        business=c.get('/api/v1/data/ops/business-data',headers=h,params={'region':region,'page_size':1}).json()
        assert business['total']==2 and len(business['items'])==1
        data=c.get('/api/v1/data/consumer/admissions',params={'region':region,'reference_year':2025}).json()['facts']
        assert {f['id'] for f in data}=={new,b}
        page=c.get('/api/v1/data/ops/records/facts',headers=h,params={'page_size':1,'query':'甲'}).json()
        assert len(page['items'])==1 and page['total']>=2
        filtered=c.get('/api/v1/data/ops/records/facts',headers=h,params={'source':eid}).json()
        assert {a,b,new} <= {f['id'] for f in filtered['items']}
        assert c.get('/api/v1/data/ops/summary').status_code==403


def test_batch_blocks_unverified_and_material_pages_exclude_full_text(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','ops-block');h={'X-Data-Admin-Key':'ops-block'}
    with TestClient(app) as c:
        e=c.post('/api/v1/data/evidence',headers=h,json={'title':'核对来源'}).json()['id']
        f=c.post('/api/v1/data/facts',headers=h,json={'fact_type':'school','entity_name':'待核对学校','field':'班型与培养',
            'region':'隔离'+uuid4().hex,'reference_year':2026,'scope':{'needs_entity_review':True},'value':{'classes':['实验班']},'evidence_ids':[e]}).json()['id']
        r=c.post('/api/v1/data/ops/batch-review',headers=h,json={'fact_ids':[f],'decision':'approved','note':'尚未齐全'})
        assert r.json()['processed']==0 and r.json()['results'][0]['status']=='blocked'
        assert r.json()['results'][0]['reason']=='学校或业务对象待核对'
        detail=c.get('/api/v1/data/ops/material/'+e,headers=h).json()
        assert detail['progress']['pending']==1
        page=c.get('/api/v1/data/ops/records/materials',headers=h).json()
        assert all('extraction_text' not in item for item in page['items'])
        assert c.get('/api/v1/data/ops/records/facts',headers=h,params={'page_size':1000}).status_code==422


def test_review_response_explains_missing_admission_evidence(monkeypatch):
    monkeypatch.setattr(settings, 'data_admin_key', 'ops-admission-review')
    headers = {'X-Data-Admin-Key': 'ops-admission-review'}
    with TestClient(app) as client:
        evidence = client.post('/api/v1/data/evidence', headers=headers, json={'title': '公开录取参考图'}).json()
        fact = client.post('/api/v1/data/facts', headers=headers, json={
            'fact_type': 'admission', 'entity_name': '隔离验收学校', 'field': '录取参考线',
            'region': '隔离' + uuid4().hex, 'reference_year': 2026,
            'scope': {'admission_type': '统招', 'missing_fields': ['批次', '正常批实录证据']},
            'value': {'score': 562.5, 'full_mark': 640}, 'evidence_ids': [evidence['id']],
        }).json()
        result = client.post('/api/v1/data/ops/batch-review', headers=headers, json={
            'fact_ids': [fact['id']], 'decision': 'approved', 'note': '核对公开参考图',
        })
        assert result.status_code == 200
        assert result.json() == {'processed': 0, 'results': [{
            'id': fact['id'], 'status': 'blocked', 'reason': '待核对：批次；待核对：正常批实录证据',
        }]}
        row = client.get(f"/api/v1/data/facts/{fact['id']}/lineage", headers=headers).json()['fact']
        assert row['status'] == 'pending_review' and row['reviewed_at'] is None


def test_gap_progress_requires_published_evidence_for_done(monkeypatch):
    monkeypatch.setattr(settings,'data_admin_key','ops-gap');h={'X-Data-Admin-Key':'ops-gap'}
    with TestClient(app) as c:
        gap=c.post('/api/v1/data/gaps',headers=h,json={'region':'隔离'+uuid4().hex,'gap_type':'school_boundary'}).json()
        path='/api/v1/data/gaps/'+gap['id']
        assert c.patch(path,headers=h,json={'status':'resolved','stage':'done','owner':'验收运营'}).status_code==422
        updated=c.patch(path,headers=h,json={'status':'open','stage':'review','owner':'验收运营','resolution_note':'资料已提交待核对'})
        assert updated.status_code==200
        assert updated.json()['details']['stage']=='review' and updated.json()['details']['owner']=='验收运营'
