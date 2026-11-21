"""Evaluate the new implementation on an existing family, preserving report snapshots."""
import asyncio,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from app.core.database import SessionLocal
from app.domain.models import StudentProfile,AnalysisRun,StudentReport
from app.services.student_service import StudentService

async def main():
 async with SessionLocal() as session:
  profile=await session.scalar(select(StudentProfile).limit(1))
  service=StudentService(session);exams=await service.exams.list(profile.id)
  if not exams:raise RuntimeError('No existing exam to verify')
  # Explicit rollout evaluation: creates a new analysis run, never edits old reports.
  forecast,_=await service._analyze_exam(profile,exams[0],exams,publish_report=True)
  await session.commit()
  result=await service.dashboard(profile.owner_id)
  assert result.analysis_run_id
  assert result.forecast.model_dump(mode="json")==forecast.model_dump(mode="json")
  assert all(result.forecast.current_snapshot.school_tiers.values())
  assert all(result.forecast.reasonable_projection.school_tiers.values())
  print(json.dumps({'result_id':result.analysis_run_id,'groups':[{'title':g.title,'rank':g.estimated_rank_range,'tiers':g.school_tiers} for g in (forecast.current_snapshot,forecast.reasonable_projection)]},ensure_ascii=False))
asyncio.run(main())
