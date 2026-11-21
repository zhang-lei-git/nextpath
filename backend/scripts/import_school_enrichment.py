"""Import omitted legacy descriptions as reviewable candidates, never publish."""
import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from sqlalchemy import select
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.core.database import SessionLocal
from app.domain.models import DataFact,DataEvidence,DataSource
from app.services.school_library_service import school_identity


def extract(path):
    script="""const fs=require('fs'),vm=require('vm');const c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8').replace(/^const\\s+([A-Za-z0-9_]+)\\s*=/gm,'globalThis.$1 ='),c);console.log(JSON.stringify({schools:c.SCHOOL_DATA,outcomes:c.SCHOOL_OUTCOME_DATA,classes:c.SCHOOL_CLASS_TYPE_DATA}));"""
    return json.loads(subprocess.run(['node','-e',script,str(path)],capture_output=True,text=True,check=True).stdout)


async def main(path):
    data=extract(path);digest=hashlib.sha256(Path(path).read_bytes()).hexdigest()
    async with SessionLocal() as session:
        source=await session.scalar(select(DataSource).where(DataSource.name=='旧志愿系统学校详情补充'))
        if not source:
            source=DataSource(name='旧志愿系统学校详情补充',source_type='manual',reliability='observation',homepage_url='http://120.26.231.225/volunteer/')
            session.add(source);await session.flush()
        schools={s['id']:s for s in data['schools']};created=0
        for kind in ('outcomes','classes'):
            group=data.get(kind) or {}
            if isinstance(group,dict) and 'schools' in group:group=group['schools']
            for identity,row in group.items():
                if identity in {'minYear','maxYear','year','note','sourceTitle','sourceUrl','default'}:continue
                school=schools.get(identity)
                if not school:raise RuntimeError('Unmatched legacy school '+identity)
                key=f'{digest}:{kind}:{identity}'
                existing=list(await session.scalars(select(DataFact).where(DataFact.entity_name==school['name'],DataFact.fact_type=='school')))
                if any(f.scope.get('legacy_import_key')==key for f in existing):continue
                evidence=DataEvidence(source_id=source.id,title=row.get('sourceTitle') or school['name']+'旧资料',
                    url=row.get('sourceUrl') or 'http://120.26.231.225/volunteer/',
                    excerpt=json.dumps({'source_file_sha256':digest,'legacy_id':identity,'raw':row},ensure_ascii=False),created_by='school-enrichment-20261121')
                session.add(evidence);await session.flush()
                if kind=='classes':
                    value={'classes':[item['name'] for item in row.get('classes',[])], 'source_title':row.get('sourceTitle',''),
                        'source_url':row.get('sourceUrl',''),'note':row.get('note','')}
                else:
                    keys={'firstTierRate':'first_tier_rate','sixHundredRate':'six_hundred_rate','highScoreCount':'high_score_count','doubleFirstClassRate':'double_first_class_rate','undergraduateRate':'undergraduate_rate'}
                    value={keys[k]:v for k,v in row.items() if k in keys and v is not None}
                    value.update(cohort_year=row.get('year'),source_title=row.get('sourceTitle',''),source_url=row.get('sourceUrl',''),note=row.get('note',''))
                session.add(DataFact(fact_type='school',entity_name=school['name'],region='西安',reference_year=row.get('year') or 2026,
                    field='升学表现' if kind=='outcomes' else '班型与培养',
                    scope={'school_id':school_identity('西安',school['name'],school.get('code'),school.get('campus')),
                        'school_code':school.get('code'),'campus':school.get('campus') or '本部','legacy_import_key':key,
                        'section':kind,'needs_entity_review':True,'missing_fields':['statistical_scope','source_verification'] if kind=='outcomes' else ['source_verification']},
                    value=value,evidence_ids=[evidence.id],status='pending_review',confidence='observation',
                    created_by='school-enrichment-20261121',review_note='旧系统已有详情待核验；保留原始值及文件哈希，不视为官方或已验证结论。'))
                created+=1
        await session.commit()
        print(json.dumps({'new_candidates':created,'published':0,'source_sha256':digest}))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--source',required=True);args=parser.parse_args()
    asyncio.run(main(args.source))
