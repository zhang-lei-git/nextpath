import hashlib,json
from fastapi import HTTPException
from sqlalchemy import select
from app.domain.models import CalibrationDataset,PositionCalibrationSample,DataEvidence
from app.domain.schemas import PositionCalibrationSampleRead


class CalibrationDatasetService:
    def __init__(self,session):self.session=session

    async def create(self,name,region,ids,note,actor):
        rows=[];groups=set()
        for identity in dict.fromkeys(ids):
            item=await self.session.get(PositionCalibrationSample,identity)
            if not item or item.status!='approved' or item.region!=region:raise HTTPException(422,'样本须已审核且地区一致')
            if not item.evidence_ids or not item.source_note:raise HTTPException(422,'样本缺原始证据或来源说明')
            for evidence in item.evidence_ids:
                if not await self.session.get(DataEvidence,evidence):raise HTTPException(422,'样本关联的证据不存在')
            key=(item.anonymous_group or tuple(sorted(item.evidence_ids)),item.cohort_year,item.assessment_stage)
            if key in groups:raise HTTPException(422,'发现相同个体/来源同阶段重复样本，请核对')
            groups.add(key);rows.append(PositionCalibrationSampleRead.model_validate(item).model_dump(mode='json'))
        if not rows:raise HTTPException(422,'请选择已审核样本')
        digest=hashlib.sha256(json.dumps(rows,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        row=CalibrationDataset(name=name,region=region,samples=rows,content_hash=digest,note=note,created_by=actor)
        self.session.add(row);await self.session.commit();return self.read(row)

    @staticmethod
    def read(row):return dict(id=row.id,name=row.name,region=row.region,status=row.status,content_hash=row.content_hash,
        sample_count=len(row.samples),created_at=row.created_at,note=row.note)

    async def list(self):return [self.read(r) for r in await self.session.scalars(select(CalibrationDataset).order_by(CalibrationDataset.created_at.desc()))]

    async def activate(self,identity,note):
        row=await self.session.get(CalibrationDataset,identity)
        if not row:raise HTTPException(404,'数据集不存在')
        if row.status=='active':return self.read(row)
        for other in await self.session.scalars(select(CalibrationDataset).where(CalibrationDataset.region==row.region,CalibrationDataset.status=='active')):
            other.status='inactive'
        row.status='active';row.note+='\n启用依据：'+note
        from app.services.student_service import StudentService
        # Regional fallback samples can affect schools outside the dataset itself.
        await StudentService(self.session).queue_reference_refresh(row.region)
        await self.session.commit();return self.read(row)
