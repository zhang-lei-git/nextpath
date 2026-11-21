"""Register reviewed public scoring policy and explicit launch data gaps.

Run against the selected environment. No test dataset is promoted and existing
student records/reports are not modified.
"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from app.core.database import SessionLocal
from app.domain.models import DataEvidence, DataFact
from app.domain.schemas import DataFactCreate, DataFactReview, DataReleaseCreate, DataGapCreate
from app.services.data_service import DataService
from app.services.scoring_scheme import SCORING_SCHEMES

async def main():
    async with SessionLocal() as session:
        service=DataService(session)
        existing=await service.repository.latest_release('西安',2027)
        if not existing:
            scheme=SCORING_SCHEMES[2027]
            evidence=DataEvidence(title='西安市中考计分政策：2026年起7科及各科满分',
                url=scheme.source_url,excerpt='2025-02-20政策明确从2026年起计7科；2026年度考试通知列明科目满分及640总分。2027使用现行政策，后续新政策发布后复核。',created_by='phase-one-policy-review')
            session.add(evidence); await session.flush()
            fact=await service.create_fact(DataFactCreate(fact_type='policy',entity_name='西安城六区',field='中考计分方案',region='西安',reference_year=2027,
                scope={'admission_region':'西安城六区','effective_from_cohort':2026},
                value={'counted_subjects':scheme.counted_subjects,'total_full_mark':scheme.total_full_mark,
                    'published_on':'2025-02-20','source_title':scheme.source_title,'source_url':scheme.source_url,
                    'supporting_url':'https://edu.xa.gov.cn/xwzx/tzgg/2028285347979890689.html',
                    'policy_status':'existing_policy_pending_annual_confirmation'}, evidence_ids=[evidence.id],confidence='official'),'phase-one-policy-review')
            await service.review_fact(fact.id,DataFactReview(decision='approved',note='已逐项核对主管部门原文。仅发布计分政策，不包含年度曲线或录取预测。'),'phase-one-policy-review')
            release=await service.publish_release(DataReleaseCreate(name='2027届现行计分政策 v1',region='西安',reference_year=2027,
                fact_ids=[fact.id],notes='依据2026年起持续适用的计分政策；2027年度通知发布后复核。不代表区域预测数据已齐全。'),'phase-one-policy-review')
            print('policy release',release.id)
        for kind, reason in (
            ('annual_distribution','2027首发阻塞：2025曲线49900分母小于末位50440；须核验同招生单元全体人数与分布来源，禁止用末位补总人数。'),
            ('school_boundary','首发学校录取参考缺校区、招生代码及招生方式，需要核验可用学校集合，2026测试包禁止整体转生产。'),
            ('assessment_calibration','模考—中考纵向真实样本为0，需经授权去标识化审核；无法宣称跨届精度。'),
        ):
            await service.create_or_increment_gap(DataGapCreate(region='西安',gap_type=kind,
                details={'reference_year':2027,'reason':reason,'occurrence_key':'phase-one-launch-baseline'}))
        print('registered launch gaps')

if __name__=='__main__':
    asyncio.run(main())
