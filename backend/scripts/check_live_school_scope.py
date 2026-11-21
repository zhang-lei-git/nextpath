"""Read the existing family's dashboard through authenticated API, without logging identity/token."""
import json
import sqlite3
import sys
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.config import settings
from app.core.tokens import issue_token

database = sqlite3.connect('/var/lib/nextpath/nextpath.db')
row = database.execute('select owner_id from student_profiles limit 1').fetchone()
if not row:
    raise SystemExit('No existing family to inspect')
token = issue_token({'type': 'family', 'owner_id': row[0]}, settings.auth_signing_secret, 60)
request = Request('http://127.0.0.1:8000/api/v1/dashboard', headers={'Authorization': 'Bearer ' + token})
with urlopen(request, timeout=30) as response:
    result = json.load(response)
forecast = result['forecast']
current = forecast['current_snapshot']
projection = forecast['reasonable_projection']
assert current['position_available']
assert current['school_scope'] != '学校层次暂时无法判断'
assert len(forecast['exam_outcomes']) == 3
print(json.dumps({'cohort_year': result['cohort_year'], 'latest_date': result['latest_exam']['exam_date'],
    'current': {k: current[k] for k in ('school_scope','estimated_rank_range','range_usable','position_available')},
    'projection': {k: projection[k] for k in ('school_scope','estimated_rank_range','range_usable','position_available')},
    'home_scope': result['first_screen']['school_scope'], 'home_rank': result['first_screen']['rank_text'],
    'outcomes': [{'title': s['title'], 'scope': s['school_scope']} for s in forecast['exam_outcomes']]}, ensure_ascii=False))
