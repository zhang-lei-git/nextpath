"""P0-3 isolated tests: analysis task idempotency, concurrency claim, controlled retry, timeout recovery, revision safety, refresh protection, and audit trail."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import SessionLocal
from app.domain.models import AnalysisRun, Base, Exam, StudentProfile, StudentReport, UsageEvent
from app.domain.schemas import ExamCreate, ExamUpdate, StudentProfileUpdate
from app.main import app
from app.services import model_assisted_collection, ocr_service, student_service
from app.services.analysis_model_service import AnalysisModelService
from app.services.student_service import StudentService
from app.workers.scheduler import recover_analysis_jobs


def _setup_family(client: TestClient, *, name: str = "幂等验收") -> dict[str, str]:
    headers = {"X-Demo-User": f"p0-3-{uuid4().hex}"}
    res = client.put(
        "/api/v1/profile",
        headers=headers,
        json={"student_name": name, "junior_school": "隔离验收初中", "cohort_year": 2027},
    )
    assert res.status_code == 200, res.text
    return headers


def _isolated_session_factory(tmp_path, db_name: str):
    db_path = tmp_path / db_name
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")

    @event.listens_for(engine.sync_engine, "connect")
    def _configure_sqlite(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    return engine, factory


async def _init_isolated_db(engine, factory) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as session:
        await AnalysisModelService(session).initialize_baselines()


def test_submission_key_deduplicates_sequential_and_concurrent_submissions(tmp_path, monkeypatch):
    # 1) Sequential HTTP duplicate submissions (including duplicate while failed) & blank key normalization.
    ocr_calls: list[bytes] = []
    monkeypatch.setattr(student_service, "ocr_is_configured", lambda: True)
    monkeypatch.setattr(
        student_service,
        "recognize_image",
        lambda content: (ocr_calls.append(content), SimpleNamespace(text="总分：520", provider="aliyun-general"))[1],
    )
    analyze_calls: list[str] = []
    original_analyze = StudentService._analyze_exam

    async def spy_analyze(self, profile, exam, exams, *, publish_report, record_result=True):
        if publish_report and record_result:
            analyze_calls.append(exam.id)
        return await original_analyze(self, profile, exam, exams, publish_report=publish_report, record_result=record_result)

    monkeypatch.setattr(StudentService, "_analyze_exam", spy_analyze)

    with TestClient(app) as client:
        headers = _setup_family(client)
        other_headers = _setup_family(client, name="另一家庭")
        sub_key = f"sub-{uuid4().hex}"
        payload = {
            "name": "一模",
            "exam_date": "2027-03-10",
            "total_score": 525,
            "total_full_mark": 640,
            "submission_key": sub_key,
        }
        first = client.post("/api/v1/exams", headers=headers, json=payload)
        assert first.status_code == 201, first.text
        exam_id = first.json()["id"]

        # Duplicate with exact same key & whitespace-padded key must return same record without extra analysis.
        second = client.post("/api/v1/exams", headers=headers, json=payload)
        third = client.post("/api/v1/exams", headers=headers, json={**payload, "submission_key": f"  {sub_key}  "})
        assert second.status_code == 201 and second.json()["id"] == exam_id
        assert third.status_code == 201 and third.json()["id"] == exam_id
        assert len(client.get("/api/v1/exams", headers=headers).json()) == 1
        assert analyze_calls.count(exam_id) == 1
        assert len(ocr_calls) == 0

        # Same submission_key for another family must NOT collide.
        other_exam = client.post("/api/v1/exams", headers=other_headers, json=payload)
        assert other_exam.status_code == 201
        assert other_exam.json()["id"] != exam_id

        # Empty / whitespace submission_key must normalize to None and never collide globally.
        blank_a = client.post("/api/v1/exams", headers=headers, json={**payload, "name": "月考A", "exam_date": "2027-02-01", "submission_key": ""})
        blank_b = client.post("/api/v1/exams", headers=headers, json={**payload, "name": "月考B", "exam_date": "2027-02-15", "submission_key": "   "})
        assert blank_a.status_code == 201 and blank_b.status_code == 201
        assert blank_a.json()["id"] != blank_b.json()["id"]
        assert blank_a.json()["submission_key"] is None and blank_b.json()["submission_key"] is None

        # Duplicate submission while existing exam is failed must NOT re-trigger background analysis.
        fail_key = f"fail-{uuid4().hex}"
        fail_calls: list[str] = []

        async def fail_once(self, *args, **kwargs):
            fail_calls.append("fail")
            raise RuntimeError("injected submit failure")

        monkeypatch.setattr(StudentService, "_analyze_exam", fail_once)
        f1 = client.post("/api/v1/exams", headers=headers, json={**payload, "name": "二模", "exam_date": "2027-04-01", "submission_key": fail_key})
        assert f1.status_code == 201
        assert len(fail_calls) == 1
        f2 = client.post("/api/v1/exams", headers=headers, json={**payload, "name": "二模", "exam_date": "2027-04-01", "submission_key": fail_key})
        assert f2.status_code == 201 and f2.json()["id"] == f1.json()["id"]
        assert len(fail_calls) == 1  # duplicate POST did not schedule another run

    # 2) Concurrent create_exam_with_dedup with identical submission_key across two DB sessions.
    async def run_concurrent_submissions():
        engine, factory = _isolated_session_factory(tmp_path, "concurrent_submit.db")
        await _init_isolated_db(engine, factory)
        owner = f"concurrent-sub-{uuid4().hex}"
        async with factory() as session:
            await StudentService(session).update_profile(
                owner, StudentProfileUpdate(student_name="并发学生", junior_school="并发初中", cohort_year=2027)
            )
        shared_key = f"race-{uuid4().hex}"
        req = ExamCreate(name="一模", exam_date=date(2027, 3, 12), total_score=540, total_full_mark=640, submission_key=shared_key)

        async def submit():
            async with factory() as session:
                return await StudentService(session).create_exam_with_dedup(owner, req)

        (exam_a, created_a), (exam_b, created_b) = await asyncio.gather(submit(), submit())
        assert exam_a.id == exam_b.id
        assert sorted([created_a, created_b]) == [False, True]

        async with factory() as session:
            exam_count = await session.scalar(select(func.count(Exam.id)))
            confirm_events = await session.scalar(
                select(func.count(UsageEvent.id)).where(UsageEvent.owner_id == owner, UsageEvent.operation == "exam_confirmed")
            )
            assert exam_count == 1
            assert confirm_events == 1
        await engine.dispose()

    asyncio.run(run_concurrent_submissions())


def test_concurrent_process_exam_single_claim_and_single_artifacts(tmp_path, monkeypatch):
    async def scenario():
        engine, factory = _isolated_session_factory(tmp_path, "concurrent_claim.db")
        await _init_isolated_db(engine, factory)
        owner = f"claim-{uuid4().hex}"
        async with factory() as session:
            svc = StudentService(session)
            await svc.update_profile(
                owner, StudentProfileUpdate(student_name="单领取学生", junior_school="单领取初中", cohort_year=2027)
            )
            exam = await svc.create_exam(
                owner,
                ExamCreate(name="一模", exam_date=date(2027, 3, 15), total_score=535, total_full_mark=640),
            )
            exam_id = exam.id

        entered = asyncio.Event()
        release = asyncio.Event()
        invocations = 0
        original_analyze = StudentService._analyze_exam

        async def gated_analyze(self, profile, exam_obj, exams, *, publish_report, record_result=True):
            nonlocal invocations
            if publish_report and record_result:
                invocations += 1
                entered.set()
                await release.wait()
            return await original_analyze(self, profile, exam_obj, exams, publish_report=publish_report, record_result=record_result)

        monkeypatch.setattr(StudentService, "_analyze_exam", gated_analyze)

        async def worker_one():
            async with factory() as session:
                return await StudentService(session).process_exam(owner, exam_id)

        async def worker_two():
            await entered.wait()
            async with factory() as session:
                result = await StudentService(session).process_exam(owner, exam_id)
            release.set()
            return result

        claimed_1, claimed_2 = await asyncio.gather(worker_one(), worker_two())
        assert sorted([claimed_1, claimed_2]) == [False, True]
        assert invocations == 1

        async with factory() as session:
            stored_exam = await session.get(Exam, exam_id)
            assert stored_exam.analysis_status == "completed"
            assert stored_exam.analysis_attempts == 1
            assert stored_exam.analysis_cycle_attempts == 0
            runs = list(await session.scalars(select(AnalysisRun).where(AnalysisRun.exam_id == exam_id)))
            reports = list(await session.scalars(select(StudentReport).where(StudentReport.exam_id == exam_id)))
            usage_rows = list(
                await session.scalars(
                    select(UsageEvent).where(UsageEvent.owner_id == owner, UsageEvent.operation == "analysis_complete")
                )
            )
            assert len(runs) == 1
            assert len(reports) == 1
            assert len(usage_rows) == 1

        await engine.dispose()

    asyncio.run(scenario())


def test_failure_preserves_old_report_and_retry_respects_max_attempts(monkeypatch):
    monkeypatch.setattr(settings, "analysis_max_attempts", 3)
    original_analyze = StudentService._analyze_exam

    with TestClient(app) as client:
        headers = _setup_family(client)
        created = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "一模",
                "exam_date": "2027-03-20",
                "total_score": 530,
                "total_full_mark": 640,
                "scores": {"math": 108, "chinese": 102},
            },
        )
        assert created.status_code == 201, created.text
        exam_id = created.json()["id"]

        before_dashboard = client.get("/api/v1/dashboard", headers=headers).json()
        old_report_id = before_dashboard["report_id"]
        assert old_report_id
        old_html = client.get(f"/api/v1/reports/{old_report_id}/html", headers=headers).text

        # Inject deterministic failure and trigger recalculation via refresh.
        fail_count = 0

        async def injected_failure(self, *args, **kwargs):
            nonlocal fail_count
            fail_count += 1
            raise RuntimeError(f"injected analysis outage #{fail_count}")

        monkeypatch.setattr(StudentService, "_analyze_exam", injected_failure)

        # Cycle attempt 1 (via refresh) -> fails, old score & report preserved.
        refreshed = client.post("/api/v1/dashboard/refresh", headers=headers, params={"exam_id": exam_id})
        assert refreshed.status_code == 200 and refreshed.json()["scheduled"] is True
        exam_after_1 = client.get(f"/api/v1/exams/{exam_id}", headers=headers).json()
        assert exam_after_1["analysis_status"] == "failed"
        assert exam_after_1["total_score"] == 530
        assert "injected analysis outage #1" in (exam_after_1["analysis_error"] or "")
        assert exam_after_1["analysis_attempts"] == 2  # 1 initial success + 1 failed refresh

        dash_after_fail = client.get("/api/v1/dashboard", headers=headers).json()
        assert dash_after_fail["report_id"] == old_report_id
        assert dash_after_fail["parent_analysis"] == before_dashboard["parent_analysis"]
        assert client.get(f"/api/v1/reports/{old_report_id}/html", headers=headers).text == old_html

        # Cycle attempt 2 via /retry -> allowed (200), still fails.
        retry_1 = client.post(f"/api/v1/exams/{exam_id}/retry", headers=headers)
        assert retry_1.status_code == 200
        assert client.get(f"/api/v1/exams/{exam_id}", headers=headers).json()["analysis_attempts"] == 3

        # Cycle attempt 3 via /retry -> allowed (200), reaches max_attempts (3).
        retry_2 = client.post(f"/api/v1/exams/{exam_id}/retry", headers=headers)
        assert retry_2.status_code == 200
        assert client.get(f"/api/v1/exams/{exam_id}", headers=headers).json()["analysis_attempts"] == 4
        assert fail_count == 3

        # Cycle attempt 4 via /retry -> REJECTED with 409 Conflict and clear hint!
        retry_blocked = client.post(f"/api/v1/exams/{exam_id}/retry", headers=headers)
        assert retry_blocked.status_code == 409
        assert "最大重试次数" in retry_blocked.json()["detail"]
        assert fail_count == 3

        # Refresh must NOT bypass retry cap while failed at max attempts.
        refresh_blocked = client.post("/api/v1/dashboard/refresh", headers=headers, params={"exam_id": exam_id})
        assert refresh_blocked.status_code == 200
        assert refresh_blocked.json()["scheduled"] is False
        assert refresh_blocked.json()["reason"] == "max_attempts_reached"
        assert fail_count == 3

        # Direct process_exam must also enforce max_attempts.
        async def direct_claim():
            async with SessionLocal() as session:
                return await StudentService(session).process_exam(headers["X-Demo-User"], exam_id)

        assert asyncio.run(direct_claim()) is False
        assert fail_count == 3

        # Restoring analysis and editing the exam starts a new revision with a fresh retry budget.
        monkeypatch.setattr(StudentService, "_analyze_exam", original_analyze)
        edited = client.put(
            f"/api/v1/exams/{exam_id}",
            headers=headers,
            json={
                "name": "一模",
                "exam_date": "2027-03-20",
                "total_score": 542,
                "total_full_mark": 640,
                "scores": {"math": 112, "chinese": 105},
            },
        )
        assert edited.status_code == 200
        assert edited.json()["revision"] == 2
        recovered_exam = client.get(f"/api/v1/exams/{exam_id}", headers=headers).json()
        assert recovered_exam["analysis_status"] == "completed"
        assert recovered_exam["analysis_error"] is None
        assert recovered_exam["analysis_attempts"] == 5


def test_scheduler_recovers_stale_running_jobs_idempotently(tmp_path, monkeypatch):
    assert settings.analysis_running_timeout_minutes == 5
    monkeypatch.setattr(settings, "analysis_max_attempts", 3)

    async def scenario():
        engine, factory = _isolated_session_factory(tmp_path, "scheduler_recovery.db")
        await _init_isolated_db(engine, factory)
        owner = f"sched-{uuid4().hex}"
        now = datetime.now(timezone.utc)

        async with factory() as session:
            svc = StudentService(session)
            await svc.update_profile(
                owner, StudentProfileUpdate(student_name="恢复学生", junior_school="恢复初中", cohort_year=2027)
            )
            fresh = await svc.create_exam(
                owner, ExamCreate(name="近期运行中", exam_date=date(2027, 3, 1), total_score=510, total_full_mark=640)
            )
            stale = await svc.create_exam(
                owner, ExamCreate(name="超时卡死", exam_date=date(2027, 3, 5), total_score=520, total_full_mark=640)
            )
            exhausted = await svc.create_exam(
                owner, ExamCreate(name="超时耗尽", exam_date=date(2027, 3, 8), total_score=525, total_full_mark=640)
            )
            # Simulate active running (2 min ago), stale running (6 min ago), and stale exhausted (10 min ago).
            await session.execute(
                update(Exam)
                .where(Exam.id == fresh.id)
                .values(
                    analysis_status="running",
                    analysis_attempts=1,
                    analysis_cycle_attempts=1,
                    analysis_started_at=now - timedelta(minutes=2),
                    updated_at=now - timedelta(minutes=2),
                )
            )
            await session.execute(
                update(Exam)
                .where(Exam.id == stale.id)
                .values(
                    analysis_status="running",
                    analysis_attempts=1,
                    analysis_cycle_attempts=1,
                    analysis_started_at=now - timedelta(minutes=6),
                    updated_at=now - timedelta(minutes=6),
                )
            )
            await session.execute(
                update(Exam)
                .where(Exam.id == exhausted.id)
                .values(
                    analysis_status="running",
                    analysis_attempts=3,
                    analysis_cycle_attempts=3,
                    analysis_started_at=now - timedelta(minutes=10),
                    updated_at=now - timedelta(minutes=10),
                )
            )
            await session.commit()
            fresh_id, stale_id, exhausted_id = fresh.id, stale.id, exhausted.id

        # Pass 1: recover only (process=False) transitions stale->pending and exhausted->failed, leaves fresh untouched.
        first_recover = await recover_analysis_jobs(session_factory=factory, process=False)
        assert first_recover == {"recovered": 1, "exhausted": 1, "processed": 0}

        # Pass 2: repeated recover_only is strictly idempotent.
        second_recover = await recover_analysis_jobs(session_factory=factory, process=False)
        assert second_recover == {"recovered": 0, "exhausted": 0, "processed": 0}

        async with factory() as session:
            fresh_row = await session.get(Exam, fresh_id)
            stale_row = await session.get(Exam, stale_id)
            exhausted_row = await session.get(Exam, exhausted_id)
            assert fresh_row.analysis_status == "running" and fresh_row.analysis_attempts == 1
            assert stale_row.analysis_status == "pending" and stale_row.analysis_attempts == 1
            assert "超时" in (stale_row.analysis_error or "")
            assert exhausted_row.analysis_status == "failed" and exhausted_row.analysis_attempts == 3
            assert exhausted_row.analysis_finished_at is not None and exhausted_row.analysis_duration_ms >= 0
            assert "最大重试次数" in (exhausted_row.analysis_error or "")

        # Pass 3: full recovery processes the recovered pending exam to completion.
        full_run = await recover_analysis_jobs(session_factory=factory, process=True)
        assert full_run == {"recovered": 0, "exhausted": 0, "processed": 1}

        # Pass 4: repeated full recovery is strictly idempotent (no duplicate runs/reports).
        repeat_run = await recover_analysis_jobs(session_factory=factory, process=True)
        assert repeat_run == {"recovered": 0, "exhausted": 0, "processed": 0}

        async with factory() as session:
            stale_row = await session.get(Exam, stale_id)
            assert stale_row.analysis_status == "completed"
            assert stale_row.analysis_attempts == 2
            assert stale_row.analysis_error is None
            runs = list(await session.scalars(select(AnalysisRun).where(AnalysisRun.exam_id == stale_id)))
            reports = list(await session.scalars(select(StudentReport).where(StudentReport.exam_id == stale_id)))
            assert len(runs) == 1
            assert len(reports) == 1

        await engine.dispose()

    asyncio.run(scenario())


def test_revision_race_prevents_stale_worker_from_overwriting_new_revision(tmp_path, monkeypatch):
    async def scenario():
        engine, factory = _isolated_session_factory(tmp_path, "revision_race.db")
        await _init_isolated_db(engine, factory)
        owner = f"rev-race-{uuid4().hex}"
        async with factory() as session:
            svc = StudentService(session)
            await svc.update_profile(
                owner, StudentProfileUpdate(student_name="版本竞争学生", junior_school="版本竞争初中", cohort_year=2027)
            )
            exam = await svc.create_exam(
                owner, ExamCreate(name="一模", exam_date=date(2027, 3, 22), total_score=500, total_full_mark=640)
            )
            exam_id = exam.id

        # --- Sub-case A: stale rev 1 succeeds AFTER rev 2 already completed ---
        rev1_entered = asyncio.Event()
        rev1_release = asyncio.Event()
        original_analyze = StudentService._analyze_exam

        async def slow_rev1_analyze(self, profile, exam_obj, exams, *, publish_report, record_result=True):
            if publish_report and record_result and exam_obj.revision == 1:
                rev1_entered.set()
                await rev1_release.wait()
            return await original_analyze(self, profile, exam_obj, exams, publish_report=publish_report, record_result=record_result)

        monkeypatch.setattr(StudentService, "_analyze_exam", slow_rev1_analyze)

        async def run_rev1():
            async with factory() as session:
                return await StudentService(session).process_exam(owner, exam_id)

        rev1_task = asyncio.create_task(run_rev1())
        await rev1_entered.wait()

        # Update exam to rev 2 and process rev 2 completely while rev 1 is still in flight.
        async with factory() as session:
            updated = await StudentService(session).update_exam(
                owner,
                exam_id,
                ExamUpdate(name="一模", exam_date=date(2027, 3, 22), total_score=565, total_full_mark=640),
            )
            assert updated.revision == 2
        async with factory() as session:
            assert await StudentService(session).process_exam(owner, exam_id) is True

        # Release rev 1 worker; it MUST NOT overwrite rev 2's status, AnalysisRun, or current report.
        rev1_release.set()
        assert await rev1_task is False

        async with factory() as session:
            stored = await session.get(Exam, exam_id)
            assert stored.revision == 2
            assert stored.total_score == 565
            assert stored.analysis_status == "completed"
            assert stored.analysis_error is None
            runs = list(await session.scalars(select(AnalysisRun).where(AnalysisRun.exam_id == exam_id)))
            reports = list(await session.scalars(select(StudentReport).where(StudentReport.exam_id == exam_id)))
            assert len(runs) == 1
            assert runs[0].input_snapshot["revision"] == 2
            assert runs[0].input_snapshot["total_score"] == 565
            assert len(reports) == 1
            assert reports[0].analysis_run_id == runs[0].id
            assert reports[0].report_json["meta"]["reportedTotal"] == 565

        # --- Sub-case B: stale rev 3 FAILS after rev 4 already completed ---
        async with factory() as session:
            rev3 = await StudentService(session).update_exam(
                owner,
                exam_id,
                ExamUpdate(name="一模", exam_date=date(2027, 3, 22), total_score=570, total_full_mark=640),
            )
            assert rev3.revision == 3

        rev3_entered = asyncio.Event()
        rev3_release = asyncio.Event()

        async def failing_rev3_analyze(self, profile, exam_obj, exams, *, publish_report, record_result=True):
            if publish_report and record_result and exam_obj.revision == 3:
                rev3_entered.set()
                await rev3_release.wait()
                raise RuntimeError("stale rev 3 crash")
            return await original_analyze(self, profile, exam_obj, exams, publish_report=publish_report, record_result=record_result)

        monkeypatch.setattr(StudentService, "_analyze_exam", failing_rev3_analyze)

        async def run_rev3():
            async with factory() as session:
                return await StudentService(session).process_exam(owner, exam_id)

        rev3_task = asyncio.create_task(run_rev3())
        await rev3_entered.wait()

        async with factory() as session:
            rev4 = await StudentService(session).update_exam(
                owner,
                exam_id,
                ExamUpdate(name="一模", exam_date=date(2027, 3, 22), total_score=580, total_full_mark=640),
            )
            assert rev4.revision == 4
        async with factory() as session:
            assert await StudentService(session).process_exam(owner, exam_id) is True

        rev3_release.set()
        assert await rev3_task is False

        async with factory() as session:
            stored = await session.get(Exam, exam_id)
            assert stored.revision == 4
            assert stored.analysis_status == "completed"
            assert stored.analysis_error is None
            latest_report = await session.scalar(
                select(StudentReport)
                .where(StudentReport.exam_id == exam_id, StudentReport.report_type == "exam")
                .order_by(StudentReport.created_at.desc(), StudentReport.id.desc())
                .limit(1)
            )
            assert latest_report.report_json["meta"]["reportedTotal"] == 580

        await engine.dispose()

    asyncio.run(scenario())


def test_dashboard_refresh_idempotency_and_external_billing_protection(tmp_path, monkeypatch):
    ocr_calls: list[int] = []
    llm_calls: list[str] = []

    monkeypatch.setattr(settings, "ocr_daily_call_limit", 1000)
    monkeypatch.setattr(student_service, "ocr_is_configured", lambda: True)
    monkeypatch.setattr(
        student_service,
        "recognize_image",
        lambda content: (
            ocr_calls.append(len(content)),
            SimpleNamespace(text="总分：535\n体育：60", provider="aliyun-general", request_id=f"ocr-{len(ocr_calls)}"),
        )[1],
    )
    monkeypatch.setattr(
        ocr_service,
        "recognize_image",
        lambda content: (
            ocr_calls.append(len(content)),
            SimpleNamespace(text="总分：535\n体育：60", provider="aliyun-general", request_id=f"ocr-{len(ocr_calls)}"),
        )[1],
    )
    if hasattr(model_assisted_collection, "call_model"):
        monkeypatch.setattr(
            model_assisted_collection,
            "call_model",
            lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("LLM must not be called")),
        )

    def _forbidden_httpx(*args, **kwargs):
        llm_calls.append("http")
        raise AssertionError("External HTTP/LLM service must not be called during refresh")

    monkeypatch.setattr(model_assisted_collection.httpx, "post", _forbidden_httpx)

    with TestClient(app) as client:
        headers = _setup_family(client)
        image_bytes = f"unique-score-image-{uuid4().hex}".encode()
        # Upload same image twice -> external OCR called strictly ONCE.
        imp1 = client.post("/api/v1/score-imports", headers=headers, files={"image": ("score.png", image_bytes, "image/png")})
        imp2 = client.post("/api/v1/score-imports", headers=headers, files={"image": ("score.png", image_bytes, "image/png")})
        assert imp1.status_code == 201 and imp2.status_code == 201
        assert imp1.json()["import_id"] == imp2.json()["import_id"]
        assert len(ocr_calls) == 1

        # Create exam (with duplicate submission_key) -> 0 additional external OCR/LLM calls.
        key = f"refresh-sub-{uuid4().hex}"
        body = {"name": "二模", "exam_date": "2027-04-10", "total_score": 535, "total_full_mark": 640, "submission_key": key}
        c1 = client.post("/api/v1/exams", headers=headers, json=body)
        c2 = client.post("/api/v1/exams", headers=headers, json=body)
        assert c1.status_code == 201 and c2.json()["id"] == c1.json()["id"]
        exam_id = c1.json()["id"]
        assert len(ocr_calls) == 1
        assert len(llm_calls) == 0

        before = client.get("/api/v1/dashboard", headers=headers).json()

        # Repeated sequential /dashboard/refresh calls must not duplicate AnalysisRun/StudentReport or call external OCR/LLM.
        for _ in range(3):
            ref = client.post("/api/v1/dashboard/refresh", headers=headers, params={"exam_id": exam_id})
            assert ref.status_code == 200
            assert ref.json()["exam_id"] == exam_id

        after = client.get("/api/v1/dashboard", headers=headers).json()
        assert after["analysis_run_id"] == before["analysis_run_id"]
        assert after["report_id"] == before["report_id"]
        assert len(ocr_calls) == 1
        assert len(llm_calls) == 0

        async def inspect_counts():
            async with SessionLocal() as session:
                run_count = await session.scalar(select(func.count(AnalysisRun.id)).where(AnalysisRun.exam_id == exam_id))
                report_count = await session.scalar(select(func.count(StudentReport.id)).where(StudentReport.exam_id == exam_id))
                external_usage = await session.scalar(
                    select(func.count(UsageEvent.id)).where(
                        UsageEvent.owner_id == headers["X-Demo-User"],
                        UsageEvent.provider != "internal",
                    )
                )
                return run_count, report_count, external_usage

        run_count, report_count, external_usage = asyncio.run(inspect_counts())
        assert run_count == 1
        assert report_count == 1
        assert external_usage == 1  # strictly the single initial OCR import

    # Concurrent request_refresh on completed exam AND refresh while running must only schedule once.
    async def concurrent_refresh_scenario():
        engine, factory = _isolated_session_factory(tmp_path, "concurrent_refresh.db")
        await _init_isolated_db(engine, factory)
        owner = f"refresh-race-{uuid4().hex}"
        async with factory() as session:
            svc = StudentService(session)
            await svc.update_profile(
                owner, StudentProfileUpdate(student_name="刷新学生", junior_school="刷新初中", cohort_year=2027)
            )
            exam = await svc.create_exam(
                owner, ExamCreate(name="一模", exam_date=date(2027, 4, 1), total_score=530, total_full_mark=640)
            )
            assert await svc.process_exam(owner, exam.id) is True
            exam_id = exam.id

        async def trigger_refresh():
            async with factory() as session:
                return await StudentService(session).request_refresh(owner, exam_id)

        res1, res2 = await asyncio.gather(trigger_refresh(), trigger_refresh())
        assert sorted([res1["scheduled"], res2["scheduled"]]) == [False, True]

        # While pending, another refresh must be a no-op (scheduled=False, already_in_progress).
        async with factory() as session:
            res3 = await StudentService(session).request_refresh(owner, exam_id)
            assert res3["scheduled"] is False
            assert res3["reason"] == "already_in_progress"

        # While actively running (not stale), refresh must also be a no-op.
        async with factory() as session:
            await session.execute(
                update(Exam).where(Exam.id == exam_id).values(analysis_status="running", updated_at=datetime.now(timezone.utc))
            )
            await session.commit()
        async with factory() as session:
            res4 = await StudentService(session).request_refresh(owner, exam_id)
            assert res4["scheduled"] is False
            assert res4["reason"] == "already_in_progress"

        await engine.dispose()

    asyncio.run(concurrent_refresh_scenario())


def test_audit_fields_persisted_across_failure_retry_and_success(monkeypatch):
    original_analyze = StudentService._analyze_exam

    with TestClient(app) as client:
        headers = _setup_family(client)
        owner_id = headers["X-Demo-User"]

        # Attempt 1 fails with a specific error reason.
        async def fail_first(self, *args, **kwargs):
            raise RuntimeError("reference_curve_timeout")

        monkeypatch.setattr(StudentService, "_analyze_exam", fail_first)
        created = client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "审计模考", "exam_date": "2027-04-15", "total_score": 528, "total_full_mark": 640},
        )
        assert created.status_code == 201
        exam_id = created.json()["id"]

        failed_exam = client.get(f"/api/v1/exams/{exam_id}", headers=headers).json()
        assert failed_exam["analysis_status"] == "failed"
        assert failed_exam["analysis_attempts"] == 1
        assert "reference_curve_timeout" in (failed_exam["analysis_error"] or "")
        assert failed_exam["analysis_started_at"] is not None
        assert failed_exam["analysis_finished_at"] is not None
        assert failed_exam["analysis_finished_at"] >= failed_exam["analysis_started_at"]
        assert failed_exam["analysis_duration_ms"] is not None and failed_exam["analysis_duration_ms"] >= 0

        # Attempt 2 succeeds on retry.
        monkeypatch.setattr(StudentService, "_analyze_exam", original_analyze)
        retried = client.post(f"/api/v1/exams/{exam_id}/retry", headers=headers)
        assert retried.status_code == 200

        completed_exam = client.get(f"/api/v1/exams/{exam_id}", headers=headers).json()
        assert completed_exam["analysis_status"] == "completed"
        assert completed_exam["analysis_attempts"] == 2
        assert completed_exam["analysis_error"] is None
        assert completed_exam["analysis_started_at"] is not None
        assert completed_exam["analysis_finished_at"] is not None
        assert completed_exam["analysis_finished_at"] >= completed_exam["analysis_started_at"]
        assert completed_exam["analysis_duration_ms"] is not None and completed_exam["analysis_duration_ms"] >= 0

        async def inspect_audit_trail():
            async with SessionLocal() as session:
                exam_row = await session.get(Exam, exam_id)
                events = list(
                    await session.scalars(
                        select(UsageEvent)
                        .where(
                            UsageEvent.owner_id == owner_id,
                            UsageEvent.operation.in_(("analysis_failure", "analysis_complete")),
                        )
                        .order_by(UsageEvent.created_at.asc(), UsageEvent.id.asc())
                    )
                )
                run_row = await session.scalar(select(AnalysisRun).where(AnalysisRun.exam_id == exam_id))
                return exam_row, events, run_row

        exam_row, events, run_row = asyncio.run(inspect_audit_trail())
        assert exam_row.analysis_attempts == 2
        assert exam_row.analysis_cycle_attempts == 0
        assert exam_row.analysis_started_at is not None and exam_row.analysis_finished_at is not None
        assert exam_row.analysis_duration_ms is not None and exam_row.analysis_duration_ms >= 0
        assert run_row is not None

        assert len(events) == 2
        fail_event, ok_event = events[0], events[1]
        assert fail_event.operation == "analysis_failure"
        assert fail_event.status == "failed"
        assert fail_event.provider == "internal"
        assert fail_event.metadata_json["exam_id"] == exam_id
        assert fail_event.metadata_json["attempt"] == 1
        assert fail_event.metadata_json["error_type"] == "RuntimeError"
        assert fail_event.metadata_json["error_message"] == "reference_curve_timeout"
        assert fail_event.metadata_json["started_at"] and fail_event.metadata_json["finished_at"]
        assert fail_event.metadata_json["duration_ms"] >= 0
        assert fail_event.metadata_json["external_calls"] == 0

        assert ok_event.operation == "analysis_complete"
        assert ok_event.status == "succeeded"
        assert ok_event.provider == "internal"
        assert ok_event.metadata_json["exam_id"] == exam_id
        assert ok_event.metadata_json["attempt"] == 2
        assert ok_event.metadata_json["error_type"] is None
        assert ok_event.metadata_json["error_message"] is None
        assert ok_event.metadata_json["analysis_run_id"] == run_row.id
        assert ok_event.metadata_json["started_at"] and ok_event.metadata_json["finished_at"]
        assert ok_event.metadata_json["duration_ms"] >= 0
        assert ok_event.metadata_json["external_calls"] == 0
