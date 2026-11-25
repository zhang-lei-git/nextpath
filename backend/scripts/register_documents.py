"""Register process documents, freeze batch hashes and validate local links."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import unquote

ROOT=Path(__file__).resolve().parents[2]
DOCS=ROOT/'docs'


def register(check=False,snapshot=None):
    rows=[];errors=[]
    for path in sorted(DOCS.rglob('*')):
        if not path.is_file() or path.suffix not in {'.md','.json'}:continue
        relative=path.relative_to(DOCS).as_posix()
        if relative.startswith('governance/') and path.suffix=='.json':continue
        if relative=='business/business-register.json':continue
        category=relative.split('/')[0] if '/' in relative else (
            'requirements' if 'requirements' in path.name or 'worklist' in path.name else
            'design' if path.name in {'architecture.md','design-system.md'} else
            'plans' if 'plan' in path.name else 'handoff-feedback')
        body=path.read_text();version=re.search(r'版本[：: ]*([0-9]+\.[0-9]+\.[0-9]+)',body)
        declared_status=re.search(r'状态[：:\s]*(draft|effective|historical|research|planned|superseded)\b', '\n'.join(body.splitlines()[:6]))
        business_files={'population-evidence-20261120.json','2026-school-outcome-candidates.json','2026-school-search-evidence-20261108.json','legacy-school-inventory-20261121.json'}
        domain='business' if relative.startswith('business/') or path.name in business_files else 'mixed' if path.name.startswith('PARENT-PLANNING-ASSESSMENT') else 'product_technical'
        rows.append(dict(path=relative,category=category,information_domain=domain,document_id=path.stem,
            version=version.group(1) if version else 'legacy-baseline',
            status=declared_status.group(1) if declared_status else 'research' if category=='internal' else 'historical' if category=='testing' else 'effective' if version else 'legacy-baseline',
            sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        if check and path.suffix=='.md':
            for target in re.findall(r'\]\(([^)]+)\)',body):
                target=target.strip('<>').split('#')[0]
                if not target or '://' in target or target.startswith('/'):continue
                if not (path.parent/unquote(target)).exists():errors.append(f'{relative}: {target}')
    registry={'schema_version':1,'baseline_date':datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat(),'documents':rows}
    folder=DOCS/'governance';folder.mkdir(exist_ok=True)
    (folder/'document-register.json').write_text(json.dumps(registry,ensure_ascii=False,indent=2)+'\n')
    business=DOCS/'business';business.mkdir(exist_ok=True)
    (business/'business-register.json').write_text(json.dumps({'schema_version':1,'purpose':'业务资料索引，当前事实以后台审核发布为准',
        'documents':[row for row in rows if row['information_domain'] in {'business','mixed'}]},ensure_ascii=False,indent=2)+'\n')
    if errors:
        print(json.dumps({'broken_links':errors},ensure_ascii=False));raise SystemExit(1)
    if snapshot:
        destination=folder/'baselines'/f'{snapshot}.json';destination.parent.mkdir(exist_ok=True)
        body=json.dumps(registry,ensure_ascii=False,indent=2)+'\n'
        if destination.exists() and destination.read_text()!=body:raise SystemExit('Baseline exists; create a new version rather than overwrite')
        destination.write_text(body)
    print(json.dumps({'registered':len(rows),'broken_links':len(errors)}))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--check-links',action='store_true');p.add_argument('--snapshot');a=p.parse_args();register(a.check_links,a.snapshot)
