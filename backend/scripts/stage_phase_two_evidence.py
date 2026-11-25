"""Stage the reviewed research bundle as evidence-linked candidates, with explicit apply."""
import argparse
import asyncio
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from app.core.database import SessionLocal
from app.core.config import settings
from app.domain.models import DataEvidence, DataFact, DataSource
from app.services.school_library_service import SchoolLibraryService

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / 'docs/business/evidence/phase2-20261125'


def normalize(name):
    return re.sub(r'\s+|[（(](?:省示范|省标|普高)(?:，营利性)?[)）]', '', name or '').strip()


def candidates(bundle, directory):
    exact = defaultdict(list)
    aliases = defaultdict(list)
    for item in directory:
        exact[normalize(item['name'])].append(item)
        for alias in item.get('aliases', []):
            if alias: aliases[normalize(alias)].append(item)
    def match(name, ownership=None):
        matches=exact.get(normalize(name), []) or aliases.get(normalize(name), [])
        selected=matches[0] if len(matches)==1 else None
        if selected and ownership and selected.get('ownership') != ownership:
            return selected, ['办学性质']
        return selected, [] if selected else ['学校身份','招生代码','校区']
    output=[]
    official=json.loads((bundle/'2026-school-plan-extracted-candidates.json').read_text())
    for source in official['sources']:
        path=bundle/source['source_file']
        if hashlib.sha256(path.read_bytes()).hexdigest()!=source['sha256']:
            raise ValueError('官方附件哈希不符')
        for row in source['rows']:
            school, missing=match(row['school_name_raw'], source['ownership'])
            scope={'admission_unit':'西安城六区','admission_type':'统招','plan_category':'统招生类（含特色班）','source_page':row['page'],'source_row':row['ordinal']}
            if school:scope.update(school_code=school.get('school_code'),campus=school.get('campus'))
            if row['unified_category'] is None:missing.append('统招生类计划')
            if not scope.get('school_code') or not scope.get('campus'):missing.extend(['招生代码','校区'])
            scope['missing_fields']=list(dict.fromkeys(missing))
            value={'plan':row['unified_category'],'total_plan':row['total'],'enrollment':row['total'],'unified':row['unified_category'],'featured_within_unified':row['special_curriculum_within_unified'],'featured_quota':row['special_curriculum_within_unified'],'directional_category':row['directional_category'],'directional':row['directional_category'],'source_name_raw':row['school_name_raw'],'ownership':source['ownership'],'published_on':'2026-07-16'}
            output.append(dict(group='official-plan-'+source['ownership'],url=source['url'],file=path,year=2026,field='招生计划',name=school['name'] if school else normalize(row['school_name_raw']),scope=scope,value=value,confidence='official',ready=not missing))
    legacy=json.loads((bundle/'legacy-reference-candidates.json').read_text())
    for row in legacy['school_line_candidates']:
        scope={'admission_unit':'西安城六区','school_code':row.get('school_code'),'campus':row.get('campus'),'batch':row.get('batch'),'missing_fields':['招生方式','实际录取原始证据']}
        output.append(dict(group='legacy-lines-'+str(row['year']),url=row['source_lead'],file=None,year=row['year'],field='录取参考线',name=row['school_name'],scope=scope,value={'score':row['score'],'evidence_kind':'legacy_reference'},confidence='observation',ready=False))
    social=json.loads((bundle/'xhs-2026-admission-candidates.json').read_text())
    for row in social['rows']:
        school, missing=match(row['school_name_raw'])
        scope={'admission_unit':'西安城六区','admission_type':'统招','source_page':row['image_number'],'source_row':row['row_number'],'missing_fields':list(dict.fromkeys(missing+['批次','正常批实录证据']))}
        if school:scope.update(school_code=school.get('school_code'),campus=school.get('campus'))
        output.append(dict(group='social-2026-xhs',url=social['source']['canonical_url'],file=None,year=2026,field='录取参考线',name=school['name'] if school else row['school_name_raw'] or '未识别学校',scope=scope,value={'score':row['reported_score'],'full_mark':640,'evidence_kind':'third_party_reported','source_district':row['source_district']},confidence='observation',ready=False))
    web_path=bundle/'historical-web-source-check.json'
    if web_path.exists():
        for source in json.loads(web_path.read_text()):
            for row in source['rows']:
                school,missing=match(row['school_name_raw'])
                score=row.get('reported_unified',row.get('reported_score'))
                scope={'admission_unit':'西安城六区','admission_type':'统招' if row.get('reported_unified') is not None else None,'missing_fields':missing+['正常批实录证据','批次']}
                if not scope['admission_type']:scope['missing_fields'].append('招生方式')
                if school:scope.update(school_code=school.get('school_code'),campus=school.get('campus'))
                output.append(dict(group='historical-web-'+str(source['year']),url=source['url'],file=None,year=source['year'],field='录取参考线',name=school['name'] if school else row['school_name_raw'],scope=scope,value={'score':score,'reported_name':row['school_name_raw'],'reported_directional_transfer':row.get('reported_directional_transfer'),'evidence_kind':'third_party_reported'},confidence='observation',ready=False))
    curve_path = bundle / 'historical-curve-source-audit.json'
    if curve_path.exists():
        audit = json.loads(curve_path.read_text())
        for series in audit['series']:
            scope = {'admission_unit': audit['scope'], 'source_pages': series['pdf_pages'],
                     'source_sha256': audit['sha256'], 'missing_fields': series['missing_fields']}
            value = {'points': series['points'], 'candidate_count': series['candidate_count'],
                     'max_score': series['max_score'], 'reported_percentage_base': series['published_percent_denominator'],
                     'source': audit['source_type'], 'source_file_name': audit['file_name']}
            output.append(dict(group='historical-curve-handbook-' + str(series['year']),
                               url=None, file=None, year=series['year'], field='一分一段参考点',
                               name='西安城六区', scope=scope, value=value,
                               confidence='observation', ready=False))
    return output


async def main(bundle, apply):
    async with SessionLocal() as session:
        schools=await SchoolLibraryService(session).schools('西安',2027)
        rows=candidates(bundle,schools)
        result={'rows':len(rows),'official_plan_rows':sum(r['field']=='招生计划' for r in rows),'matched_official':sum(r['ready'] for r in rows),'pending_other':sum(not r['ready'] for r in rows),'created':0,'existing':0,'groups':{}}
        if not apply:
            print(json.dumps(result,ensure_ascii=False));return
        existing=list(await session.scalars(select(DataFact)))
        sources={s.name:s for s in await session.scalars(select(DataSource))}
        evidence_by_title={item.title:item for item in await session.scalars(select(DataEvidence))}
        for row in rows:
            group=row['group'];source_name='西安市教育局（第二批附件）' if row['confidence']=='official' else '第二批历史与公开平台候选'
            if source_name not in sources:
                source=DataSource(name=source_name,source_type='official' if row['confidence']=='official' else 'manual',reliability=row['confidence']);session.add(source);await session.flush();sources[source_name]=source
            title='第二批资料｜'+group
            evidence=evidence_by_title.get(title)
            if not evidence:
                file_path=None
                if row['file']:
                    content=row['file'].read_bytes();file_path='data-evidence/'+hashlib.sha256(content).hexdigest()+'.pdf';dest=settings.upload_dir/file_path;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(content)
                evidence=DataEvidence(source_id=sources[source_name].id,title=title,url=row['url'],file_path=file_path,excerpt='官方附件结构化提取' if row['confidence']=='official' else '历史结构化或社交媒体图表转录，来源与口径待审核',created_by='phase-two-research');session.add(evidence);await session.flush();evidence_by_title[title]=evidence
            scope=row['scope'];value=row['value'];key_value={k:v for k,v in value.items() if k not in ('enrollment','unified','featured_quota','directional')} if row['field']=='招生计划' else value
            key=hashlib.sha256(json.dumps([group,row['year'],row['name'],scope,key_value],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            if any(f.scope.get('research_key')==key for f in existing):result['existing']+=1;continue
            conflicts=[f.id for f in existing if f.status!='rejected' and f.reference_year==row['year'] and f.entity_name==row['name'] and f.field==row['field'] and f.value.get('score') is not None and value.get('score') is not None and f.value['score']!=value['score']]
            scope={**scope,'research_key':key,**({'conflict_fact_ids':conflicts} if conflicts else {})}
            fact=DataFact(fact_type='admission',entity_name=row['name'],field=row['field'],region='西安',reference_year=row['year'],scope=scope,value=value,evidence_ids=[evidence.id],confidence=row['confidence'],status='pending_review',created_by='phase-two-research');session.add(fact);await session.flush();existing.append(fact);result['created']+=1
            result['groups'][group]=result['groups'].get(group,0)+1
        await session.commit();print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--bundle',type=Path,default=DEFAULT);parser.add_argument('--apply',action='store_true');args=parser.parse_args();asyncio.run(main(args.bundle,args.apply))
