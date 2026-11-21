"""Production smoke using the existing family's session, no score writes."""
import json,sqlite3,sys
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.parse import urlencode,quote
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.core.config import settings
from app.core.tokens import issue_token
owner=sqlite3.connect('/var/lib/nextpath/nextpath.db').execute('select owner_id from student_profiles limit 1').fetchone()[0]
token=issue_token({'type':'family','owner_id':owner},settings.auth_signing_secret,60)
def read(path,params=None):
    url='http://127.0.0.1:8000/api/v1'+path+('?' + urlencode(params) if params else '')
    with urlopen(Request(url,headers={'Authorization':'Bearer '+token}),timeout=40) as response:return json.load(response)
d=read('/dashboard');assert d['analysis_run_id'] and d['report_id']
assert read('/dashboard',{'exam_id':d['latest_exam']['id']})['analysis_run_id']==d['analysis_run_id']
count=0
for key in ['current_snapshot','reasonable_projection']:
    group=d['forecast'][key];assert all(group['school_tiers'].values())
    for names in group['school_tiers'].values():
        for name in names:
            detail=read('/data/consumer/schools/'+quote(name,safe=''),{'region':'西安','reference_year':2027})
            assert any(f['field']=='学校基本信息' for f in detail['facts']),name;count+=1
report=read('/reports/'+d['report_id']);assert len(report['content']['outcomes'])==2
print(json.dumps({'groups':2,'tier_details':count,'result_report_link':'passed','result_id':d['analysis_run_id']},ensure_ascii=False))
