import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from app.core.database import SessionLocal
from app.services.data_service import DataService
logger = logging.getLogger(__name__)

async def recover_analysis_jobs():
    from sqlalchemy import select, or_
    from app.domain.models import Exam, StudentProfile
    from app.services.student_service import StudentService
    async with SessionLocal() as session:
        stale = datetime.now(timezone.utc) - timedelta(minutes=5)
        rows = list(await session.execute(select(Exam.id, StudentProfile.owner_id).join(StudentProfile, Exam.profile_id == StudentProfile.id)
            .where(or_(Exam.analysis_status == 'pending', (Exam.analysis_status == 'running') & (Exam.updated_at < stale)))
            .limit(10)))
    for exam_id, owner_id in rows:
        async with SessionLocal() as session:
            await StudentService(session).process_exam(owner_id, exam_id)


async def run_due_jobs() -> int:
    executed = 0
    async with SessionLocal() as session:
        service = DataService(session)
        jobs = await service.repository.list_collection_jobs()
        due_ids = []
        now = datetime.now(timezone.utc)
        for job in jobs:
            if not job.is_active:
                continue
            last_run_at = job.last_run_at
            if last_run_at and last_run_at.tzinfo is None:
                last_run_at = last_run_at.replace(tzinfo=timezone.utc)
            if last_run_at and last_run_at + timedelta(minutes=job.interval_minutes) > now:
                continue
            due_ids.append(job.id)
    for job_id in due_ids:
        async with SessionLocal() as session:
            try:
                await DataService(session).run_collection_job(job_id, "data-scheduler", trigger_type="scheduled")
            except Exception:
                await session.rollback()
                logger.exception('Scheduled collection failed for job %s',job_id)
            executed += 1
    return executed


async def serve(poll_seconds: int) -> None:
    while True:
        from app.core.config import settings
        settings.upload_dir.mkdir(parents=True,exist_ok=True)
        (settings.upload_dir / '.scheduler-heartbeat').write_text(datetime.now(timezone.utc).isoformat())
        try:
            await recover_analysis_jobs()
        except Exception:
            logger.exception('Analysis recovery pass failed; retrying next poll')
        try:
            await run_due_jobs()
        except Exception:
            logger.exception('Collection scheduling pass failed; retrying next poll')
        await asyncio.sleep(poll_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run NextPath scheduled data collection jobs")
    parser.add_argument("--once", action="store_true", help="Run due jobs once and exit")
    parser.add_argument("--poll-seconds", type=int, default=60)
    args = parser.parse_args()
    if args.once:
        asyncio.run(run_due_jobs())
        return
    asyncio.run(serve(max(15, args.poll_seconds)))


if __name__ == "__main__":
    main()
