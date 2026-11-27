import importlib.util
import json
from pathlib import Path
from fastapi.testclient import TestClient


def test_admin_prefix_assets_login_and_secure_cookie(monkeypatch,tmp_path):
    monkeypatch.setenv('NEXT_PATH_ADMIN_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('NEXT_PATH_ADMIN_USERNAME','qa-admin')
    monkeypatch.setenv('NEXT_PATH_ADMIN_PASSWORD','qa-test-password')
    monkeypatch.setenv('NEXT_PATH_ADMIN_SESSION_SECRET','qa-session-secret')
    spec=importlib.util.spec_from_file_location('qa_admin',Path(__file__).parents[1]/'admin_portal/main.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    with TestClient(module.app) as client:
        h={'X-Forwarded-Prefix':'/ops','X-Forwarded-Proto':'https'}
        response=client.get('/',headers=h,follow_redirects=False)
        assert response.headers['location']=='/ops/login'
        login=client.get('/login',headers=h)
        assert '/ops/assets/login.js' in login.text
        # Existing configured default username/password are not logged by this test.
        with module.connection() as db:
            db.execute('insert into admin_users (username,password_hash,created_at,updated_at) values (?,?,?,?)',('qa-user',module.password_hash('qa-password'),1,1))
        response=client.post('/api/auth/login',headers=h,json={'username':'qa-user','password':'qa-password'})
        assert response.status_code==200
        assert 'Secure' in response.headers['set-cookie']


def test_operator_roles_and_audit_enforce_server_side_permissions(monkeypatch,tmp_path):
    monkeypatch.setenv('NEXT_PATH_ADMIN_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('NEXT_PATH_ADMIN_USERNAME','qa-admin')
    monkeypatch.setenv('NEXT_PATH_ADMIN_PASSWORD','qa-test-password')
    monkeypatch.setenv('NEXT_PATH_ADMIN_SESSION_SECRET','qa-session-secret')
    spec=importlib.util.spec_from_file_location('qa_admin_roles',Path(__file__).parents[1]/'admin_portal/main.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    with TestClient(module.app) as client:
        assert client.get('/api/forecast-scenarios').status_code == 401
        with module.connection() as db:
            db.execute('insert into admin_users (username,password_hash,role,created_at,updated_at) values (?,?,?,?,?)',
                ('qa-reader',module.password_hash('qa-password'),'viewer',1,1))
        assert client.post('/api/auth/login',json={'username':'qa-reader','password':'qa-password'}).status_code==200
        for path in ('/api/users','/api/data/releases','/api/data/facts/id/review','/api/analysis/models/id/activate',
                     '/api/data/ops/model-service','/api/data/ops/model-service/credential','/api/data/ops/model-service/check'):
            data={'username':'new-user','password':'valid-password'} if path=='/api/users' else {}
            assert client.post(path,json=data).status_code==403
        assert len(client.get('/api/users').json())==1
        assert client.get('/api/analysis/family-outcomes').status_code==403
        assert client.get('/api/forecast-scenarios').status_code==403
        assert client.get('/api/audit').status_code==403
        client.post('/api/auth/login',json={'username':'qa-admin','password':'qa-test-password'})
        assert client.get('/api/forecast-scenarios').status_code == 404
        fixture = {'production_model_changed': False, 'cases': [{'case': 'QA'}], 'verification': {'production_replayed': 1}}
        (tmp_path / 'forecast-scenarios.json').write_text(json.dumps(fixture))
        scenarios = client.get('/api/forecast-scenarios')
        assert scenarios.status_code == 200
        assert scenarios.headers['cache-control'] == 'private, no-store'
        assert scenarios.json() == fixture
        assert client.get('/assets/forecast-scenarios.json').status_code == 404
        audit=client.get('/api/audit').json()
        assert any(row['actor']=='qa-reader' and row['status']==403 for row in audit)
        assert all('password' not in row for row in audit)
