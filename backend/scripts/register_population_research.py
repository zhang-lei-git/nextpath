"""Idempotent evidence intake; never publishes a researched claim automatically."""
import asyncio
import json
import sys
from pathlib import Path
from sqlalchemy import select
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.core.database import SessionLocal
from app.domain.models import DataEvidence, DataFact, DataSource

async def main(path):
    data=json.loads(Path(path).read_text())
    async with SessionLocal() as session:
        count=0
        for source in data['sources']:
            if not source.get('url'):
                continue
            existing=await session.scalar(select(DataFact).where(DataFact.field=='人数研究线索',DataFact.entity_name==source['id']))
            if existing:
                continue
            registered=DataSource(name=source['publisher'],source_type='official' if source['quality']=='official' else 'media',
                reliability='official' if source['quality']=='official' else 'observation',homepage_url=source['url'])
            session.add(registered);await session.flush()
            evidence=DataEvidence(source_id=registered.id,title=source['title'],url=source['url'],
                excerpt=json.dumps(source,ensure_ascii=False)[:3900],created_by='population-research-20261120')
            session.add(evidence);await session.flush()
            session.add(DataFact(fact_type='admission',entity_name=source['id'],field='人数研究线索',region='西安市全市',
                reference_year=2027,scope={'research_only':True,'source_quality':source['quality'],'needs_entity_review':True},
                value=source,evidence_ids=[evidence.id],confidence='observation',status='pending_review',
                review_note='研究证据已登记；须逐条拆分为正确年度和招生单元的考生规模/计划，再审核发布。',created_by='population-research-20261120'))
            count+=1
        await session.commit()
        print(json.dumps({'new_evidence_and_pending_facts':count,'published':0}))

if __name__=='__main__':
    asyncio.run(main(sys.argv[1]))
