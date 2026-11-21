"""Verify existing family's school discovery without changing exams or reports."""
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.config import settings
from app.core.tokens import issue_token

database = sqlite3.connect('/var/lib/nextpath/nextpath.db')
owner = database.execute('select owner_id from student_profiles limit 1').fetchone()
if not owner:
    raise SystemExit('No existing family to inspect')
token = issue_token({'type':'family','owner_id':owner[0]}, settings.auth_signing_secret, 60)


def read(path, params=None):
    url = 'http://127.0.0.1:8000/api/v1' + path
    if params:
        url += '?' + urlencode(params)
    with urlopen(Request(url, headers={'Authorization':'Bearer '+token}), timeout=30) as response:
        return json.load(response)


dashboard = read('/dashboard')
forecast = dashboard['forecast']
assert '预估全区排名' in dashboard['first_screen']['rank_text']
assert forecast['target_comparison']['current_relation']
assert forecast['target_comparison']['projected_relation']
region = '西安' if dashboard['admission_region'] == '西安城六区' else dashboard['admission_region']
summary = []
for scenario in [forecast['current_snapshot'],forecast['reasonable_projection'],*forecast['exam_outcomes']]:
    assert scenario['position_available']
    assert scenario['representative_schools'], scenario['title']
    low, high = scenario['estimated_rank_range']
    options = read('/data/consumer/school-options', dict(region=region, reference_year=dashboard['cohort_year'],
        rank_low=low,rank_high=high,rank=round((low+high)/2)))['schools']
    names = {item['name'] for item in options}
    assert set(scenario['representative_schools']) <= names
    for name in scenario['representative_schools']:
        details = read('/data/consumer/schools/'+quote(name,safe=''),dict(region=region,reference_year=dashboard['cohort_year']))
        assert any(f['field']=='学校基本信息' for f in details['facts']), name
    summary.append(dict(title=scenario['title'],rank_range=[low,high],
        representatives=scenario['representative_schools'], schools_in_full_range=len(options)))
target_details=read('/data/consumer/schools/'+quote(dashboard['target_school'],safe=''),dict(region=region,reference_year=dashboard['cohort_year']))
assert any(f['field']=='学校基本信息' for f in target_details['facts'])
print(json.dumps(dict(home_rank=dashboard['first_screen']['rank_text'],scenarios=summary,
    target_comparison=forecast['target_comparison']),ensure_ascii=False))
