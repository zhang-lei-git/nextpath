from uuid import uuid4
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings
from app.services.published_reference_data import PublishedReferenceDataService,PublishedReferenceData,PublishedSchoolReference


def test_ten_exams_target_change_export_and_family_isolation(monkeypatch):
    async def historical(self,*args,**kwargs):
        return PublishedReferenceData(reference_year=2025,rank_full_mark=820,candidate_count=60000,
            rank_points=((820,1),(700,20000),(610,50440)),school_references=(
                PublishedSchoolReference('目标高中',700,'测试隔离证据',2025,20000,60000),))
    monkeypatch.setattr(PublishedReferenceDataService,'load_historical_bundle',historical)
    h={'X-Demo-User':'ten-exams-'+uuid4().hex};other={'X-Demo-User':'other-'+uuid4().hex}
    with TestClient(app) as client:
        profile={'student_name':'验收','junior_school':'示例初中','cohort_year':2027}
        client.put('/api/v1/profile',headers=h,json=profile)
        for day in range(1,11):
            response=client.post('/api/v1/exams',headers=h,json={'name':'月考','exam_date':f'2027-03-{day:02}',
                'total_score':480+day*3,'total_full_mark':640,'submission_key':uuid4().hex})
            assert response.status_code==201
        exams=client.get('/api/v1/exams',headers=h).json();assert len(exams)==10
        old=client.get('/api/v1/reports',headers=h).json()[0]
        old_html=client.get('/api/v1/reports/'+old['id']+'/html',headers=h).text
        client.put('/api/v1/profile',headers=h,json={**profile,'target_school':'目标高中'})
        result=client.get('/api/v1/dashboard',headers=h).json()
        assert result['target_school']=='目标高中'
        assert result['forecast']['target_comparison']['risk']!='数据不足'
        reports=client.get('/api/v1/reports',headers=h).json();assert len(reports)==10
        assert client.get('/api/v1/reports/'+old['id']+'/html',headers=h).text==old_html
        assert client.get('/api/v1/exams/'+exams[0]['id'],headers=other).status_code==404
        assert client.get('/api/v1/reports/'+old['id'],headers=other).status_code==404
        export=client.get('/api/v1/profile/export',headers=h)
        assert export.status_code==200 and len(export.json()['exams'])==10
        assert export.headers['cache-control']=='private, no-store'
        assert len(client.get('/api/v1/profile/export',headers=other).json()['exams'])==0
