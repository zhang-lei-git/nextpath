import asyncio
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.domain.models import AnalysisModelVersion, AnalysisRun, ConsentRecord, DataEvidence, Exam, OutcomeSample, PositionCalibrationSample, StudentProfile
from app.main import app
from app.services.family_outcome_service import FamilyOutcomeService, PURPOSE


async def seed(owner, *, year=2026, full_mark=640, name='民用数据测试二模', region='西安城六区'):
    async with SessionLocal() as session:
        profile = StudentProfile(owner_id=owner, student_name='回填演示', junior_school='回填试验初中',
                                 cohort_year=year, admission_region=region)
        session.add(profile)
        await session.flush()
        exam = Exam(profile_id=profile.id, name=name, exam_date=date(year, 4, 20), total_score=480,
                    total_full_mark=full_mark, score_includes_pe=False, physical_score=48,
                    grade_rank=30, grade_size=200, participant_scope='年级')
        session.add(exam)
        await session.commit()
        return exam.id


def test_family_outcome_consent_access_retries_and_revocation(monkeypatch):
    monkeypatch.setattr(settings, 'data_admin_key', 'test-outcome-admin')
    family = f'family-{uuid4()}'
    other = f'family-{uuid4()}'
    auth = {'X-Demo-User': family}
    admin = {'X-Data-Admin-Key': 'test-outcome-admin'}
    endpoint = '/api/v1/profile/outcome'
    review = '/api/v1/analysis/family-outcomes'

    async def counts():
        async with SessionLocal() as session:
            records = await session.scalar(select(func.count()).select_from(OutcomeSample))
            consents = await session.scalar(select(func.count()).select_from(ConsentRecord).where(ConsentRecord.purpose == PURPOSE))
            approved = await session.scalar(select(func.count()).select_from(PositionCalibrationSample))
            return records, consents, approved

    with TestClient(app) as client:
        baseline = asyncio.run(counts())
        exam_id = asyncio.run(seed(family))
        other_exam = asyncio.run(seed(other))
        future = f'family-{uuid4()}'
        assert client.get(endpoint, headers=auth).json()['exams'] == [{
            'id': exam_id, 'stage': '二模', 'date': '2026-04-20', 'total_score': 528.0,
        }]
        assert client.get(review).status_code == 403
        for payload in (
            {'exam_id': exam_id, 'final_total_score': 548, 'consent': False},
            {'exam_id': other_exam, 'final_total_score': 548, 'consent': True},
            {'exam_id': exam_id, 'final_total_score': 641, 'consent': True},
            {'exam_id': exam_id, 'final_total_score': 548, 'final_city_rank': 300, 'final_candidate_count': 200, 'consent': True},
            {'exam_id': exam_id, 'final_total_score': 548, 'final_candidate_count': 1000, 'consent': True},
        ):
            assert client.put(endpoint, headers=auth, json=payload).status_code == 422
        not_yet = datetime.now(timezone(timedelta(hours=8))).year + 1
        future_exam = asyncio.run(seed(future, year=not_yet))
        future_headers = {'X-Demo-User': future}
        assert client.get(endpoint, headers=future_headers).json()['exams'] == []
        assert client.put(endpoint, headers=future_headers, json={'exam_id': future_exam, 'final_total_score': 548, 'consent': True}).status_code == 422
        assert asyncio.run(counts()) == baseline
        body = {'exam_id': exam_id, 'final_total_score': 548, 'consent': True}
        for _ in range(2):
            saved = client.put(endpoint, headers=auth, json=body)
            assert saved.status_code == 200
            assert saved.json()['submission']['final_city_rank'] is None
        assert asyncio.run(counts()) == (baseline[0] + 1, baseline[1] + 1, baseline[2])
        first_record = client.get(review, headers=admin).json()['items'][0]
        updated = {**body, 'final_total_score': 552, 'final_city_rank': 6600, 'final_candidate_count': 80000}
        assert client.put(endpoint, headers=auth, json=updated).json()['submission']['final_total_score'] == 552
        assert client.get(endpoint, headers={'X-Demo-User': other}).json()['submission'] is None
        result = client.get(review, headers=admin, params={'year': 2026}).json()
        assert result['total'] == 1
        sample = result['items'][0]
        assert sample['status'] == 'pending_review' and sample['final_total_score'] == 552
        assert sample['grade_size'] == 200 and sample['final_city_rank'] == 6600
        assert all(value not in str(sample) for value in (family, exam_id, '回填演示'))
        action = review + '/' + sample['id'] + '/review'
        assert client.post(action, headers=admin, json={
            'decision': 'rejected', 'note': '旧记录', 'submitted_at': first_record['created_at'],
        }).status_code == 409
        verified = {'decision': 'approved', 'note': '核验所提交成绩单的计分和届别', 'submitted_at': sample['created_at']}
        assert client.post(action, headers=admin, json=verified).status_code == 422

        async def seed_evidence():
            async with SessionLocal() as session:
                record = DataEvidence(title='隔离验收用脱敏核验资料', created_by='qa')
                session.add(record)
                await session.commit()
                return record.id

        evidence_id = asyncio.run(seed_evidence())
        assert client.post(action, headers=admin, json={**verified, 'evidence_id': evidence_id}).status_code == 200
        assert client.put(endpoint, headers=auth, json=updated).status_code == 200
        assert client.get(review, headers=admin, params={'status': 'approved'}).json()['total'] == 1
        assert client.get(review, headers=admin, params={'status': 'pending_review'}).json()['total'] == 0
        assert asyncio.run(counts()) == (baseline[0] + 1, baseline[1] + 1, baseline[2])

        async def test_evaluation_cutoff():
            async with SessionLocal() as session:
                exam = await session.get(Exam, exam_id)
                model_id = await session.scalar(select(AnalysisModelVersion.id).limit(1))
                input_data = {'inputs': {'analysis_year': 2026, 'total_full_mark': 640, 'admission_region': '西安城六区',
                                         'assessment_stage': '二模', 'analysis_date': '2026-04-20', 'total_score': 528}}
                late = datetime(2026, 7, 1)
                after = AnalysisRun(profile_id=exam.profile_id, exam_id=exam_id, model_id=model_id, fingerprint=uuid4().hex,
                                    run_at=late, data_cutoff_at=late, result={},
                                    input_snapshot={'replay_context': input_data, 'artifact_id': 'a' * 64})
                session.add(after)
                await session.commit()
                evaluator = FamilyOutcomeService(session)
                cases, ignored = await evaluator.evaluation_cases(2026)
                assert not cases and ignored['no_pre_exam_forecast'] == 1
                early = datetime(2026, 5, 1)
                wrong_input = {'inputs': {**input_data['inputs'], 'total_score': 525}}
                session.add_all([
                    AnalysisRun(profile_id=exam.profile_id, exam_id=exam_id, model_id=model_id, fingerprint=uuid4().hex,
                                run_at=early, data_cutoff_at=early, result={},
                                input_snapshot={'replay_context': wrong_input, 'artifact_id': 'a' * 64}),
                    AnalysisRun(profile_id=exam.profile_id, exam_id=exam_id, model_id=model_id, fingerprint=uuid4().hex,
                                run_at=early, data_cutoff_at=early, result={}, input_snapshot={'replay_context': input_data}),
                ])
                await session.commit()
                cases, ignored = await evaluator.evaluation_cases(2026)
                assert not cases and ignored['missing_replay_artifact'] == 1
                before = AnalysisRun(profile_id=exam.profile_id, exam_id=exam_id, model_id=model_id, fingerprint=uuid4().hex,
                                     run_at=early, data_cutoff_at=early, result={},
                                     input_snapshot={'replay_context': input_data, 'artifact_id': 'b' * 64})
                session.add(before)
                await session.commit()
                cases, ignored = await evaluator.evaluation_cases(2026)
                assert [run_id for _, run_id in cases] == [before.id] and not any(ignored.values())

        asyncio.run(test_evaluation_cutoff())
        assert client.get(review, headers=admin, params={'year': 2025}).json()['total'] == 0
        export = client.get('/api/v1/profile/export', headers=auth).json()
        assert export['shared_outcomes'][0]['final_total_score'] == 552 and len(export['exams']) == 1
        for _ in range(2):
            assert client.delete(endpoint, headers=auth).status_code == 204
        assert client.get(review, headers=admin).json()['total'] == 0
        assert len(client.get('/api/v1/exams', headers=auth).json()) == 1
        assert asyncio.run(counts()) == baseline
        assert client.put(endpoint, headers=auth, json=body).status_code == 200
        assert client.delete('/api/v1/profile', headers=auth).status_code == 204
        assert asyncio.run(counts()) == baseline
