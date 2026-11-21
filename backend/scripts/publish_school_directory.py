"""Publish existing approved school descriptions independently of test forecasts.

Only descriptive fields are copied; numerical admission/plan/test results are
excluded. Original facts/evidence and test releases are left unchanged.
"""
import asyncio
import json
import sys
from pathlib import Path
from collections import Counter

from sqlalchemy import select
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.database import SessionLocal
from app.domain.models import DataFact, DataEvidence, DataRelease
from app.domain.schemas import DataReleaseCreate
from app.services.data_service import DataService

VERSION = 'school-directory-descriptions-20261120-v1'
FIELDS = {'school_stage','short_name','level','ownership','district','address','management','boarding','phone','website','summary','tuition'}


async def main():
    async with SessionLocal() as session:
        existing = await session.scalar(select(DataRelease).where(DataRelease.name == VERSION))
        if existing:
            print(json.dumps({'existing_release':existing.id,'new_facts':0}))
            return
        sources = list(await session.scalars(select(DataFact).where(DataFact.fact_type=='school',
            DataFact.region=='西安', DataFact.status=='approved', DataFact.reference_year==2026)))
        sources = [f for f in sources if f.value.get('school_stage')=='senior'
            and not f.scope.get('needs_entity_review') and not f.scope.get('missing_fields')]
        counts = Counter(f.entity_name for f in sources)
        if any(n != 1 for n in counts.values()):
            raise RuntimeError('Resolve duplicate school identities before directory publication')
        if not sources:
            raise RuntimeError('No approved senior school descriptions')
        ids = []
        for source in sources:
            if not source.evidence_ids:
                raise RuntimeError('Missing school evidence')
            for eid in source.evidence_ids:
                if await session.get(DataEvidence,eid) is None:
                    raise RuntimeError('Missing school evidence')
            value = {key:val for key,val in source.value.items() if key in FIELDS and val is not None and val != ''}
            value.update({key:val for key,val in source.scope.items() if key in {'campus','school_code'} and val})
            fact = DataFact(fact_type='school',entity_name=source.entity_name,field='学校基本信息',region='西安',
                reference_year=2026,scope={'source_fact_id':source.id,'directory_version':VERSION,
                    **{key:val for key,val in source.scope.items() if key in {'campus','school_code'}}},
                value=value,evidence_ids=source.evidence_ids,confidence=source.confidence,status='approved',
                created_by=VERSION,reviewed_by=VERSION,
                review_note='复核已有已审核学校描述及实体；独立发布基础字段，剥离录取线、招生计划和预测参数；不代表重新外部核实所有描述。')
            session.add(fact)
            await session.flush()
            ids.append(fact.id)
        result = await DataService(session).publish_release(DataReleaseCreate(name=VERSION,region='西安',
            reference_year=2026,fact_ids=ids,environment='production',data_purpose='school_directory',
            usable_for_prediction=False,notes='已有已审核学校描述独立发布。保留源事实与证据；剥离年度录取/预测字段，不提升测试包为生产预测。'),VERSION)
        print(json.dumps({'release_id':result.id,'descriptive_facts':len(ids),'prediction_facts':0}))


if __name__=='__main__':
    asyncio.run(main())
