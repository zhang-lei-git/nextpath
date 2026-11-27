import asyncio
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.domain.models import CollectionJob, CollectionRun, DataEvidence, DataFact, DataIngestion, DataSource, SourceSnapshot, UsageEvent
from app.main import app
from app.services import model_assisted_collection as model


async def seed():
    async with SessionLocal() as session:
        source = DataSource(name='公开官方资料', source_type='official')
        session.add(source)
        await session.flush()
        job = CollectionJob(name='隔离调度', source_id=source.id, parser_key=model.TASK,
                            target_url='https://edu.xa.gov.cn/example.html', region='西安')
        evidence = DataEvidence(title='2026通知', url=job.target_url, created_by='data-scheduler')
        session.add_all([job, evidence])
        await session.flush()
        run = CollectionRun(job_id=job.id, status='normalized', trigger_type='scheduled',
                            idempotency_key=uuid4().hex)
        session.add(run)
        await session.flush()
        session.add_all([
            SourceSnapshot(run_id=run.id, evidence_id=evidence.id, source_url=job.target_url,
                           final_url=job.target_url, change_type='new'),
            DataIngestion(ingestion_type='web', title='2026通知', evidence_id=evidence.id,
                          extraction_text='2026年西安市 普高控制线为492.0分。', created_by='data-scheduler'),
        ])
        await session.commit()
        return evidence.id


def test_live_path_with_provider_transport_and_failure(monkeypatch):
    monkeypatch.setattr(settings, 'data_admin_key', 'llm-test')
    monkeypatch.setattr(settings, 'dashscope_api_key', None)
    headers = {'X-Data-Admin-Key': 'llm-test'}
    with TestClient(app) as client:
        assert client.get('/api/v1/data/ops/model-service').status_code == 403
        response = client.post('/api/v1/data/ops/model-service', headers=headers, json={'enabled': True})
        assert response.status_code == 200
        assert asyncio.run(model.run_once()) == 'missing_key'
        forbidden_edit = client.post('/api/v1/data/governance-rules', headers=headers,
                                     json={'name': '大模型服务', 'version': 'not-a-config'})
        assert forbidden_edit.status_code == 422
        evidence = asyncio.run(seed())
        monkeypatch.setattr(settings, 'dashscope_api_key', 'test-only-token')

        async def reply(config, source):
            assert config.model == 'qwen-plus'
            return model.ModelReply(rows=[
                model.Observation(year=2026, entity='西安市', field='普高录取控制线',
                                  number=492, quote='普高控制线为492.0分'),
                model.Observation(year=2026, entity='西安市', field='普高录取控制线',
                                  number=489, quote='普高控制线为492.0分'),
                model.Observation(year=2027, entity='西安市', field='普高录取控制线',
                                  number=492, quote='普高控制线为492.0分'),
            ]), {'prompt_tokens': 70, 'completion_tokens': 22}, 'qa-request-id'

        monkeypatch.setattr(model, 'ask_model', reply)
        assert asyncio.run(model.run_once()) == 'succeeded'
        assert asyncio.run(model.run_once()) == 'idle'
        view = client.get('/api/v1/data/ops/model-service', headers=headers).json()
        assert view['credential_ready'] is True and 'test-only-token' not in str(view)
        assert view['latest_attempt']['source_checked'] == 1
        assert client.get('/api/v1/data/consumer/admissions?region=西安&reference_year=2026').json()['facts'] == []
        facts = client.get(f'/api/v1/data/ops/material/{evidence}', headers=headers).json()['facts']
        assert len(facts) == 1 and facts[0]['status'] == 'pending_review'
        assert client.post(f"/api/v1/data/facts/{facts[0]['id']}/review", headers=headers,
                           json={'decision': 'approved'}).status_code == 422
        ledger = client.get(f'/api/v1/data/usage-ledger?operation={model.OPERATION}', headers=headers).json()
        assert (ledger['items'][0]['input_units'], ledger['items'][0]['output_units']) == (70, 22)

        async def timeout(*args):
            raise httpx.ReadTimeout('untrusted provider exception')
        monkeypatch.setattr(model, 'ask_model', timeout)
        invalid = asyncio.run(seed())
        assert asyncio.run(model.run_once()) == 'failed'
        assert client.get(f'/api/v1/data/ops/material/{invalid}', headers=headers).json()['facts'] == []
        endpoint = '/api/v1/data/ops/model-service/attempts'
        page_one = client.get(endpoint, headers=headers, params={'page_size': 1}).json()
        page_two = client.get(endpoint, headers=headers, params={'page_size': 1, 'page': 2}).json()
        assert page_one['total'] == page_two['total'] == 2
        assert page_one['items'][0]['id'] != page_two['items'][0]['id']
        assert page_one['items'][0]['error_code'] == 'timeout'
        failed = client.get(endpoint, headers=headers, params={'status': 'failed', 'operation': model.OPERATION}).json()
        assert failed['total'] == 1 and failed['items'][0]['error'] == '大模型请求超时'
        assert client.get(endpoint, headers=headers, params={'operation': model.ATTACHMENT_OPERATION}).json()['total'] == 0
        assert client.get('/api/health').status_code == 200


def test_model_credential_is_write_only_and_replaced_after_success(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'upload_dir', tmp_path / 'uploads')
    monkeypatch.setattr(settings, 'data_admin_key', 'llm-test')
    monkeypatch.setattr(settings, 'dashscope_api_key', 'sk-qa-environment')
    headers = {'X-Data-Admin-Key': 'llm-test'}
    base = '/api/v1/data/ops/model-service'
    accepted_key = 'sk-qa-accepted'
    rejected_key = 'sk-qa-rejected'

    async def request(payload, key, timeout):
        assert payload['model'] == 'qwen-plus' and payload['max_tokens'] == 8
        if key == rejected_key:
            provider_request = httpx.Request('POST', model.ENDPOINT)
            raise httpx.HTTPStatusError(key, request=provider_request,
                                        response=httpx.Response(401, request=provider_request))
        assert key in (settings.dashscope_api_key, accepted_key)
        return httpx.Response(200, json={'id': 'qa-connection', 'usage': {'prompt_tokens': 4, 'completion_tokens': 1},
                                        'choices': [{'message': {'content': 'OK'}}]})

    monkeypatch.setattr(model, 'request_model', request)
    with TestClient(app) as client:
        assert client.post(base + '/check').status_code == 403
        assert client.post(base + '/credential', json={'api_key': accepted_key}).status_code == 403
        assert client.get(base, headers=headers).json()['credential_source'] == 'environment'
        invalid = client.post(base + '/credential', headers=headers, json={'api_key': 'secret invalid example'})
        assert invalid.status_code == 422 and 'secret invalid example' not in invalid.text
        assert client.post(base + '/check', headers=headers).json()['ok']
        error = client.post(base + '/credential', headers=headers, json={'api_key': rejected_key}).json()
        assert error['ok'] is False and 'HTTP 401' in error['message'] and rejected_key not in str(error)
        assert not model.credential_path().exists()
        result = client.post(base + '/credential', headers=headers, json={'api_key': accepted_key}).json()
        assert result['ok'] and accepted_key not in str(result)
        assert model.credential_path().parent.parent == tmp_path
        assert model.credential_path().stat().st_mode & 0o777 == 0o600
        assert model.credential() == (accepted_key, 'managed')
        assert client.post(base + '/credential', headers=headers, json={'api_key': rejected_key}).json()['ok'] is False
        assert model.credential() == (accepted_key, 'managed')
        assert accepted_key not in client.get(base, headers=headers).text
        ledger = '/api/v1/data/usage-ledger'
        params = {'status': 'failed', 'provider': model.PROVIDER, 'operation': model.CONNECTION_OPERATION, 'page_size': 1}
        first = client.get(ledger, headers=headers, params=params).json()
        second = client.get(ledger, headers=headers, params={**params, 'page': 2}).json()
        assert first['total'] == second['total'] == 2
        assert first['items'][0]['id'] != second['items'][0]['id']
        assert first['items'][0]['error_code'] == 'http_401' and rejected_key not in str(first)


def test_official_pdf_pages_are_evidence_linked_and_advance(monkeypatch, tmp_path):
    import hashlib
    from pathlib import Path

    monkeypatch.setattr(settings, 'data_admin_key', 'llm-test')
    monkeypatch.setattr(settings, 'dashscope_api_key', 'test-only-token')
    monkeypatch.setattr(settings, 'upload_dir', tmp_path)
    headers = {'X-Data-Admin-Key': 'llm-test'}
    path = Path(__file__).parents[2] / 'docs/business/evidence/phase2-20261125/2025-xian-six-public-plans.pdf'
    blob = path.read_bytes()
    digest = hashlib.sha256(blob).hexdigest()
    saved = tmp_path / 'data-attachments' / (digest + '.pdf')
    saved.parent.mkdir()
    saved.write_bytes(blob)
    url = 'https://edu.xa.gov.cn/web_files/edu/file/2025/07/18/202507181020451855206.pdf'

    async def attach(identity):
        async with SessionLocal() as session:
            snapshot = await session.scalar(select(SourceSnapshot).where(SourceSnapshot.evidence_id == identity))
            snapshot.diff_summary = {'attachments': [
                {'url': url.replace('edu.xa.gov.cn', 'other.test'), 'storage_path': f'data-attachments/{digest}.pdf', 'content_hash': digest},
                {'url': url, 'storage_path': f'data-attachments/{digest}.pdf', 'content_hash': digest},
            ]}
            await session.commit()

    async def reply(config, source):
        if '西北工业' not in source:
            return model.ModelReply(rows=[]), {}, None
        quote = next(line for line in source.splitlines() if '西北工业' in line).strip()
        entity = '西北工业大学附属中学'
        return model.ModelReply(rows=[
            model.Observation(year=2025, entity=entity, field='招生计划', number=1000, quote=quote[:240]),
            model.Observation(year=2025, entity=entity, field='招生计划', number=500, quote=quote[:240]),
        ]), {'prompt_tokens': 100, 'completion_tokens': 20}, 'fixture-pdf'

    monkeypatch.setattr(model, 'ask_model', reply)
    with TestClient(app) as client:
        client.post('/api/v1/data/ops/model-service', headers=headers, json={'enabled': True, 'daily_limit': 100})
        identity = asyncio.run(seed())
        asyncio.run(attach(identity))
        for _ in range(5):
            assert asyncio.run(model.run_once()) == 'succeeded'
            status = client.get('/api/v1/data/ops/model-service', headers=headers).json()['latest_attempt']
            if status['candidate_ids']:
                break
        assert status['source_page'] == 1
        assert status['source_checked'] == 1
        candidate = client.get(f"/api/v1/data/facts/{status['candidate_ids'][0]}/lineage", headers=headers).json()
        assert candidate['fact']['value']['reported_number'] == 1000
        assert len(candidate['evidence']) == 2 and candidate['evidence'][1]['url'] == url
        assert asyncio.run(model.run_once()) == 'succeeded'
        next_status = client.get('/api/v1/data/ops/model-service', headers=headers).json()['latest_attempt']
        assert next_status['source_page'] == 2


def test_plan_total_must_match_first_number_after_school_name():
    source = '2025年西安市普通高中招生计划\n西北工业大学附属中学(省示范) 1000 500'
    reply = model.ModelReply(rows=[
        model.Observation(year=2025, entity='西北工业大学附属中学', field='招生计划', number=500,
                          quote='西北工业大学附属中学(省示范) 1000 500'),
        model.Observation(year=2025, entity='西北工业大学附属中学', field='招生计划', number=1000,
                          quote='西北工业大学附属中学(省示范) 1000 500'),
    ])
    assert [item.number for item in model.checked_rows(reply, source)] == [1000]
