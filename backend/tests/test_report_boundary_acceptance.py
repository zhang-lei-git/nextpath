"""P0-4 isolated acceptance tests: report boundary & monthly deferral.

Covers the five P0-4 acceptance criteria against an isolated temporary SQLite DB:
1. Single exam report generation (structure, status, HTML, isolation).
2. Historical report snapshot preservation across multiple exams & revisions.
3. Subsequent analysis failure does not overwrite or clear the last valid report.
4. Pre-existing legacy ``monthly`` snapshots remain readable and untouched.
5. Monthly automation is deferred in Stage 1 (monthly=0, never auto-triggered)
   without blocking the complete Stage 1 parent flow.
"""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.domain.models import StudentProfile, StudentReport
from app.main import app
from app.services.published_reference_data import (
    PublishedReferenceData,
    PublishedReferenceDataService,
    PublishedSchoolReference,
)
from app.services.report_service import StudentReportService
from app.services.student_service import StudentService


def _assert_isolated_sqlite_db() -> None:
    backend_var = (Path(__file__).resolve().parents[1] / "var").resolve()
    assert settings.database_url.startswith("sqlite+aiosqlite:///")
    db_path = Path(settings.database_url.removeprefix("sqlite+aiosqlite:///")).resolve()
    assert backend_var not in (db_path, *db_path.parents)
    assert "nextpath-regression-" in str(db_path)


def _reference_bundle() -> PublishedReferenceData:
    return PublishedReferenceData(
        reference_year=2025,
        rank_full_mark=640,
        candidate_count=60000,
        rank_points=(
            (640, 1),
            (600, 3000),
            (550, 15000),
            (500, 30000),
            (400, 55000),
            (350, 60000),
        ),
        school_references=(
            PublishedSchoolReference("目标高中", 560, "隔离验收证据", 2025, 12000, 60000),
            PublishedSchoolReference("稳档参考高中", 535, "隔离验收证据", 2025, 19500, 60000),
            PublishedSchoolReference("保档参考高中", 510, "隔离验收证据", 2025, 27000, 60000),
            PublishedSchoolReference("保档备选高中", 495, "隔离验收证据", 2025, 31500, 60000),
        ),
    )


def _stub_reference(monkeypatch) -> None:
    async def _historical(self, *args, **kwargs):
        return _reference_bundle()

    monkeypatch.setattr(PublishedReferenceDataService, "load_historical_bundle", _historical)


def _setup_family(
    client: TestClient,
    *,
    name: str = "报告验收",
    target_school: str | None = "目标高中",
) -> dict[str, str]:
    headers = {"X-Demo-User": f"p0-4-{uuid4().hex}"}
    payload = {
        "student_name": name,
        "junior_school": "隔离验收初中",
        "grade": "初三",
        "cohort_year": 2027,
    }
    if target_school is not None:
        payload["target_school"] = target_school
    response = client.put("/api/v1/profile", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return headers


def _db_reports_for_owner(owner_id: str) -> list[StudentReport]:
    async def _query() -> list[StudentReport]:
        async with SessionLocal() as session:
            profile = await session.scalar(
                select(StudentProfile).where(StudentProfile.owner_id == owner_id).limit(1)
            )
            if not profile:
                return []
            rows = await session.scalars(
                select(StudentReport)
                .where(StudentReport.profile_id == profile.id)
                .order_by(StudentReport.created_at.asc(), StudentReport.id.asc())
            )
            return list(rows)

    return asyncio.run(_query())


def _seed_legacy_monthly_report(
    owner_id: str,
    *,
    exam_id: str,
    period_key: str,
    title: str,
    report_json: dict,
    html_content: str,
) -> str:
    async def _insert() -> str:
        async with SessionLocal() as session:
            profile = await session.scalar(
                select(StudentProfile).where(StudentProfile.owner_id == owner_id).limit(1)
            )
            assert profile is not None
            record = StudentReport(
                profile_id=profile.id,
                exam_id=exam_id,
                analysis_run_id=None,
                report_type="monthly",
                period_key=period_key,
                title=title,
                status="published",
                report_json=report_json,
                html_content=html_content,
                created_at=datetime.now(timezone.utc),
            )
            session.add(record)
            await session.commit()
            await session.refresh(record)
            return record.id

    return asyncio.run(_insert())


def test_p0_4_1_single_exam_report_generation(monkeypatch):
    """P0-4 #1: Single successful analysis produces a valid current exam report."""
    _assert_isolated_sqlite_db()
    _stub_reference(monkeypatch)

    with TestClient(app) as client:
        headers = _setup_family(client)
        other_headers = _setup_family(client, name="其他家庭")

        created = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "三月一模",
                "exam_date": "2027-03-15",
                "total_score": 540,
                "total_full_mark": 640,
                "grade_rank": 180,
                "grade_size": 720,
                "participant_scope": "年级",
                "scores": {"chinese": 102, "math": 106, "english": 104, "physics": 68, "pe": 60},
                "submission_key": uuid4().hex,
            },
        )
        assert created.status_code == 201, created.text
        exam_id = created.json()["id"]

        exam_row = client.get(f"/api/v1/exams/{exam_id}", headers=headers)
        assert exam_row.status_code == 200
        assert exam_row.json()["analysis_status"] == "completed"

        dashboard = client.get("/api/v1/dashboard", headers=headers).json()
        assert dashboard["report_id"]
        assert dashboard["analysis_run_id"]
        assert dashboard["forecast"] is not None
        assert dashboard["parent_analysis"] is not None

        reports = client.get("/api/v1/reports", headers=headers)
        assert reports.status_code == 200
        report_list = reports.json()
        assert len(report_list) == 1
        item = report_list[0]
        assert item["id"] == dashboard["report_id"]
        assert item["exam_id"] == exam_id
        assert item["report_type"] == "exam"
        assert item["period_key"] is None
        assert item["status"] == "published"
        assert item["title"] == "三月一模升学分析报告"
        assert item["preview"]["target"] == "目标高中"
        assert item["preview"]["verdict"]
        assert item["preview"]["scope"]

        detail_resp = client.get(f"/api/v1/reports/{item['id']}", headers=headers)
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["id"] == item["id"]
        assert detail["status"] == "published"
        assert detail["report_type"] == "exam"
        content = detail["content"]
        assert content["title"] == "三月一模升学分析报告"
        assert content["target"] == "目标高中"
        assert content["reported_total"] == "540"
        assert content["is_latest_revision"] is True
        assert content["revisions"] == []
        assert len(content["outcomes"]) == 2
        assert len(content["kpis"]) == 4
        assert len(content["subjects"]) >= 4
        assert len(content["history"]) == 1
        assert content["parent_analysis"] is not None

        html_resp = client.get(f"/api/v1/reports/{item['id']}/html", headers=headers)
        assert html_resp.status_code == 200
        assert "三月一模升学分析报告" in html_resp.text

        # Cross-family isolation on report endpoints.
        assert client.get(f"/api/v1/reports/{item['id']}", headers=other_headers).status_code == 404
        assert client.get(f"/api/v1/reports/{item['id']}/html", headers=other_headers).status_code == 404


def test_p0_4_2_historical_report_snapshots_preserved(monkeypatch):
    """P0-4 #2: Multiple consecutive analyses preserve every historical snapshot."""
    _assert_isolated_sqlite_db()
    _stub_reference(monkeypatch)

    with TestClient(app) as client:
        headers = _setup_family(client)
        owner_id = headers["X-Demo-User"]

        exam1 = client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "一模", "exam_date": "2027-03-01", "total_score": 510, "total_full_mark": 640},
        ).json()
        r1_id = client.get("/api/v1/dashboard", headers=headers).json()["report_id"]
        r1_html = client.get(f"/api/v1/reports/{r1_id}/html", headers=headers).text

        exam2 = client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "二模", "exam_date": "2027-04-01", "total_score": 525, "total_full_mark": 640},
        ).json()
        r2_id = client.get("/api/v1/dashboard", headers=headers).json()["report_id"]
        r2_html = client.get(f"/api/v1/reports/{r2_id}/html", headers=headers).text

        exam3 = client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "三模", "exam_date": "2027-05-01", "total_score": 540, "total_full_mark": 640},
        ).json()
        r3_v1_id = client.get("/api/v1/dashboard", headers=headers).json()["report_id"]
        r3_v1_html = client.get(f"/api/v1/reports/{r3_v1_id}/html", headers=headers).text

        # Revise exam3 twice so same-exam snapshots accumulate without overwriting.
        upd1 = client.put(
            f"/api/v1/exams/{exam3['id']}",
            headers=headers,
            json={"name": "三模", "exam_date": "2027-05-01", "total_score": 548, "total_full_mark": 640},
        )
        assert upd1.status_code == 200
        r3_v2_id = client.get("/api/v1/dashboard", headers=headers).json()["report_id"]
        r3_v2_html = client.get(f"/api/v1/reports/{r3_v2_id}/html", headers=headers).text
        assert r3_v2_id != r3_v1_id

        upd2 = client.put(
            f"/api/v1/exams/{exam3['id']}",
            headers=headers,
            json={"name": "三模", "exam_date": "2027-05-01", "total_score": 555, "total_full_mark": 640},
        )
        assert upd2.status_code == 200
        r3_v3_id = client.get("/api/v1/dashboard", headers=headers).json()["report_id"]
        assert r3_v3_id not in {r3_v1_id, r3_v2_id}

        # Every snapshot row exists in the isolated DB without overwrite.
        all_rows = _db_reports_for_owner(owner_id)
        assert len(all_rows) == 5
        assert {row.id for row in all_rows} == {r1_id, r2_id, r3_v1_id, r3_v2_id, r3_v3_id}
        assert all(row.report_type == "exam" for row in all_rows)

        # Report list shows latest revision per exam (3 distinct exams).
        listed = client.get("/api/v1/reports", headers=headers).json()
        assert len(listed) == 3
        assert {row["id"] for row in listed} == {r1_id, r2_id, r3_v3_id}
        assert {row["exam_id"] for row in listed} == {exam1["id"], exam2["id"], exam3["id"]}

        # Earlier exam snapshots remain byte-for-byte unchanged and readable.
        assert client.get(f"/api/v1/reports/{r1_id}/html", headers=headers).text == r1_html
        assert client.get(f"/api/v1/reports/{r2_id}/html", headers=headers).text == r2_html
        assert client.get(f"/api/v1/reports/{r1_id}", headers=headers).json()["content"]["is_latest_revision"] is True
        assert client.get(f"/api/v1/reports/{r2_id}", headers=headers).json()["content"]["is_latest_revision"] is True

        # Earlier revisions of exam3 remain byte-for-byte intact and marked historical.
        assert client.get(f"/api/v1/reports/{r3_v1_id}/html", headers=headers).text == r3_v1_html
        assert client.get(f"/api/v1/reports/{r3_v2_id}/html", headers=headers).text == r3_v2_html
        assert client.get(f"/api/v1/reports/{r3_v1_id}", headers=headers).json()["content"]["is_latest_revision"] is False
        assert client.get(f"/api/v1/reports/{r3_v2_id}", headers=headers).json()["content"]["is_latest_revision"] is False

        # Latest revision preserves full revision chain.
        r3_v3_detail = client.get(f"/api/v1/reports/{r3_v3_id}", headers=headers).json()
        assert r3_v3_detail["content"]["is_latest_revision"] is True
        assert [rev["id"] for rev in r3_v3_detail["content"]["revisions"]] == [r3_v1_id, r3_v2_id]


def test_p0_4_3_subsequent_analysis_failure_preserves_valid_report(monkeypatch):
    """P0-4 #3: Subsequent analysis failures never overwrite or clear the last valid report."""
    _assert_isolated_sqlite_db()
    _stub_reference(monkeypatch)
    original_analyze = StudentService._analyze_exam
    original_render = StudentReportService._render_html

    with TestClient(app) as client:
        headers = _setup_family(client)
        owner_id = headers["X-Demo-User"]

        exam1 = client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "一模", "exam_date": "2027-03-10", "total_score": 530, "total_full_mark": 640},
        ).json()
        before_dash = client.get("/api/v1/dashboard", headers=headers).json()
        r1_id = before_dash["report_id"]
        assert r1_id and before_dash["parent_analysis"]
        r1_html = client.get(f"/api/v1/reports/{r1_id}/html", headers=headers).text

        # (a) Failure during re-analysis (refresh + score edit) preserves r1.
        async def fail_analyze(*args, **kwargs):
            raise RuntimeError("injected analysis failure")

        monkeypatch.setattr(StudentService, "_analyze_exam", fail_analyze)
        refresh = client.post("/api/v1/dashboard/refresh", headers=headers)
        assert refresh.status_code == 200
        after_refresh = client.get("/api/v1/dashboard", headers=headers).json()
        assert after_refresh["latest_exam"]["analysis_status"] == "failed"
        assert after_refresh["report_id"] == r1_id
        assert after_refresh["parent_analysis"] == before_dash["parent_analysis"]
        assert client.get(f"/api/v1/reports/{r1_id}/html", headers=headers).text == r1_html

        edited = client.put(
            f"/api/v1/exams/{exam1['id']}",
            headers=headers,
            json={"name": "一模", "exam_date": "2027-03-10", "total_score": 536, "total_full_mark": 640},
        )
        assert edited.status_code == 200
        after_edit = client.get("/api/v1/dashboard", headers=headers).json()
        assert after_edit["latest_exam"]["analysis_status"] == "failed"
        assert after_edit["report_id"] == r1_id
        assert [row["id"] for row in client.get("/api/v1/reports", headers=headers).json()] == [r1_id]

        # (b) Failure inside report HTML rendering rolls back atomically and preserves r1.
        monkeypatch.setattr(StudentService, "_analyze_exam", original_analyze)

        def fail_render(report_json: dict) -> str:
            raise RuntimeError("injected html render failure")

        monkeypatch.setattr(StudentReportService, "_render_html", staticmethod(fail_render))
        retry_render_fail = client.post(f"/api/v1/exams/{exam1['id']}/retry", headers=headers)
        assert retry_render_fail.status_code == 200
        after_render_fail = client.get("/api/v1/dashboard", headers=headers).json()
        assert after_render_fail["latest_exam"]["analysis_status"] == "failed"
        assert after_render_fail["report_id"] == r1_id
        assert client.get(f"/api/v1/reports/{r1_id}/html", headers=headers).text == r1_html
        assert len(_db_reports_for_owner(owner_id)) == 1

        # Recover exam1 so r1_v2 becomes valid, then fail on a NEW subsequent exam2.
        monkeypatch.setattr(StudentReportService, "_render_html", staticmethod(original_render))
        assert client.post(f"/api/v1/exams/{exam1['id']}/retry", headers=headers).status_code == 200
        recovered_dash = client.get("/api/v1/dashboard", headers=headers).json()
        assert recovered_dash["latest_exam"]["analysis_status"] == "completed"
        r1_v2_id = recovered_dash["report_id"]
        assert r1_v2_id != r1_id
        r1_v2_html = client.get(f"/api/v1/reports/{r1_v2_id}/html", headers=headers).text

        # (c) New exam2 analysis fails: exam1's last valid report stays intact & readable.
        monkeypatch.setattr(StudentService, "_analyze_exam", fail_analyze)
        exam2 = client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "二模", "exam_date": "2027-04-15", "total_score": 545, "total_full_mark": 640},
        )
        assert exam2.status_code == 201
        exam2_id = exam2.json()["id"]
        assert client.get(f"/api/v1/exams/{exam2_id}", headers=headers).json()["analysis_status"] == "failed"

        reports_after_exam2_fail = client.get("/api/v1/reports", headers=headers).json()
        assert [row["id"] for row in reports_after_exam2_fail] == [r1_v2_id]
        assert client.get(f"/api/v1/reports/{r1_v2_id}", headers=headers).status_code == 200
        assert client.get(f"/api/v1/reports/{r1_v2_id}/html", headers=headers).text == r1_v2_html

        # Viewing exam1 dashboard still serves its valid report; default dashboard shows exam2 failed without spoofing.
        exam1_dash = client.get("/api/v1/dashboard", headers=headers, params={"exam_id": exam1["id"]}).json()
        assert exam1_dash["report_id"] == r1_v2_id
        latest_dash = client.get("/api/v1/dashboard", headers=headers).json()
        assert latest_dash["latest_exam"]["id"] == exam2_id
        assert latest_dash["latest_exam"]["analysis_status"] == "failed"
        assert latest_dash["report_id"] is None

        # Retrying exam2 after restoring analysis succeeds while keeping r1_v2 intact.
        monkeypatch.setattr(StudentService, "_analyze_exam", original_analyze)
        assert client.post(f"/api/v1/exams/{exam2_id}/retry", headers=headers).status_code == 200
        final_reports = client.get("/api/v1/reports", headers=headers).json()
        assert len(final_reports) == 2
        assert r1_v2_id in {row["id"] for row in final_reports}
        assert client.get(f"/api/v1/reports/{r1_v2_id}/html", headers=headers).text == r1_v2_html


def test_p0_4_4_existing_monthly_snapshot_remains_readable(monkeypatch):
    """P0-4 #4: Pre-existing monthly snapshots stay readable via list/detail/HTML/access APIs and are never rewritten."""
    _assert_isolated_sqlite_db()
    _stub_reference(monkeypatch)
    monkeypatch.setattr(settings, "report_signing_secret", "p0-4-monthly-read-secret")

    with TestClient(app) as client:
        headers = _setup_family(client)
        other_headers = _setup_family(client, name="其他家庭")
        owner_id = headers["X-Demo-User"]

        exam1 = client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "三月一模", "exam_date": "2027-03-10", "total_score": 520, "total_full_mark": 640},
        ).json()
        exam_report_id = client.get("/api/v1/dashboard", headers=headers).json()["report_id"]
        assert exam_report_id

        # Seed two pre-existing legacy monthly snapshots directly in the isolated SQLite DB:
        # one rich snapshot for 2027-03 (same exam_id as exam1) and one minimal legacy snapshot for 2027-02.
        rich_html = "<!doctype html><html><body><h1>2027年3月升学月报</h1><p>历史月报快照</p></body></html>"
        rich_json = {
            "meta": {
                "year": 2025,
                "title": "2027年3月升学月报",
                "description": "本月已记录 1 次成绩，关注位置和目标变化。",
                "targetLabel": "目标高中",
                "admissionLabel": "隔离验收初中",
                "reportedTotal": 520,
            },
            "glance": {
                "verdictHtml": "<strong>稳步推进</strong><br>目标：目标高中",
                "kpis": [
                    {"label": "当前水平", "value": "520", "note": "本次实考分数", "tone": "blue"},
                    {"label": "合理预测", "value": "525–545/640", "note": "预计中考总分", "tone": "teal"},
                    {"label": "预测位置", "value": "第 18,000–24,000 名", "note": "预估全区排名", "tone": "teal"},
                ],
            },
            "conclusion": {"verdictHtml": "<strong>稳步推进</strong>", "takeawayHtml": "持续观察月度变化。"},
            "outcomes": [
                {
                    "title": "按现在的成绩看",
                    "score": "520 分",
                    "rank": "估算全区约第 22,000–26,000 名。",
                    "scope": "稳档参考高中范围",
                    "target": "仍有差距",
                    "groups": [],
                }
            ],
            "action": {
                "observationItems": ["目标：目标高中", "月度持续观察"],
                "timeline": [{"time": "本月", "title": "核对保档范围", "text": "保持节奏并核对备选校"}],
            },
            "footer": "NextPath · 历史月报快照。",
        }
        monthly_mar_id = _seed_legacy_monthly_report(
            owner_id,
            exam_id=exam1["id"],
            period_key="2027-03",
            title="2027年3月升学月报",
            report_json=rich_json,
            html_content=rich_html,
        )

        minimal_html = "<!doctype html><html><body><h1>2027年2月升学月报</h1></body></html>"
        monthly_feb_id = _seed_legacy_monthly_report(
            owner_id,
            exam_id=exam1["id"],
            period_key="2027-02",
            title="2027年2月升学月报",
            report_json={"meta": {"title": "2027年2月升学月报"}},
            html_content=minimal_html,
        )

        # 1. List endpoint returns both monthly snapshots alongside the exam report (none hidden or collided).
        listed = client.get("/api/v1/reports", headers=headers)
        assert listed.status_code == 200
        by_id = {row["id"]: row for row in listed.json()}
        assert {exam_report_id, monthly_mar_id, monthly_feb_id} == set(by_id.keys())
        assert by_id[monthly_mar_id]["report_type"] == "monthly"
        assert by_id[monthly_mar_id]["period_key"] == "2027-03"
        assert by_id[monthly_mar_id]["title"] == "2027年3月升学月报"
        assert by_id[monthly_mar_id]["status"] == "published"
        assert by_id[monthly_mar_id]["preview"]["target"] == "目标高中"
        assert by_id[monthly_feb_id]["report_type"] == "monthly"
        assert by_id[monthly_feb_id]["period_key"] == "2027-02"

        # 2. Detail endpoint reads both rich and minimal monthly snapshots cleanly.
        mar_detail = client.get(f"/api/v1/reports/{monthly_mar_id}", headers=headers)
        assert mar_detail.status_code == 200
        assert mar_detail.json()["report_type"] == "monthly"
        assert mar_detail.json()["period_key"] == "2027-03"
        assert mar_detail.json()["content"]["title"] == "2027年3月升学月报"
        assert mar_detail.json()["content"]["target"] == "目标高中"
        assert len(mar_detail.json()["content"]["outcomes"]) == 1

        feb_detail = client.get(f"/api/v1/reports/{monthly_feb_id}", headers=headers)
        assert feb_detail.status_code == 200
        assert feb_detail.json()["report_type"] == "monthly"
        assert feb_detail.json()["period_key"] == "2027-02"
        assert feb_detail.json()["content"]["title"] == "2027年2月升学月报"

        # 3. HTML & signed access endpoints serve the exact legacy monthly HTML, enforcing family isolation.
        assert client.get(f"/api/v1/reports/{monthly_mar_id}/html", headers=headers).text == rich_html
        assert client.get(f"/api/v1/reports/{monthly_feb_id}/html", headers=headers).text == minimal_html
        access = client.post(f"/api/v1/reports/{monthly_mar_id}/access", headers=headers)
        assert access.status_code == 200
        assert client.get(access.json()["url"]).text == rich_html

        assert client.get(f"/api/v1/reports/{monthly_mar_id}", headers=other_headers).status_code == 404
        assert client.get(f"/api/v1/reports/{monthly_mar_id}/html", headers=other_headers).status_code == 404
        assert client.post(f"/api/v1/reports/{monthly_mar_id}/access", headers=other_headers).status_code == 404

        # 4. Dashboard continues to bind to the exam report, never hijacked by monthly snapshots.
        assert client.get("/api/v1/dashboard", headers=headers).json()["report_id"] == exam_report_id

        # 5. Subsequent exams in the same month (2027-03) and a new month (2027-04) do NOT rewrite
        #    existing monthly snapshots or generate new monthly snapshots.
        assert client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "三月二模", "exam_date": "2027-03-25", "total_score": 532, "total_full_mark": 640},
        ).status_code == 201
        assert client.post(
            "/api/v1/exams",
            headers=headers,
            json={"name": "四月模考", "exam_date": "2027-04-12", "total_score": 544, "total_full_mark": 640},
        ).status_code == 201

        after_rows = _db_reports_for_owner(owner_id)
        monthly_rows = [row for row in after_rows if row.report_type == "monthly"]
        assert len(monthly_rows) == 2
        assert {row.id for row in monthly_rows} == {monthly_mar_id, monthly_feb_id}
        assert client.get(f"/api/v1/reports/{monthly_mar_id}/html", headers=headers).text == rich_html
        assert client.get(f"/api/v1/reports/{monthly_feb_id}/html", headers=headers).text == minimal_html


def test_p0_4_5_monthly_automation_deferred_does_not_trigger_or_block_stage_one(monkeypatch):
    """P0-4 #5: Stage 1 publication path never auto-triggers monthly reports (monthly=0) and completes end-to-end."""
    _assert_isolated_sqlite_db()
    _stub_reference(monkeypatch)

    monthly_calls: list[str] = []

    async def spy_publish_monthly(self, context):
        monthly_calls.append(context.exam.id)
        raise AssertionError("Monthly automation must remain deferred in Stage 1")

    monkeypatch.setattr(StudentReportService, "_publish_monthly", spy_publish_monthly)

    with TestClient(app) as client:
        headers = _setup_family(client, target_school=None)
        owner_id = headers["X-Demo-User"]

        # Submit multiple exams within the same month and across multiple months.
        exam_specs = [
            ("三月一模", "2027-03-05", 505, 260),
            ("三月二模", "2027-03-22", 518, 220),
            ("四月模考", "2027-04-12", 530, 190),
            ("五月冲刺", "2027-05-10", 545, 150),
        ]
        exam_ids = []
        for name, exam_date, total, rank in exam_specs:
            res = client.post(
                "/api/v1/exams",
                headers=headers,
                json={
                    "name": name,
                    "exam_date": exam_date,
                    "total_score": total,
                    "total_full_mark": 640,
                    "grade_rank": rank,
                    "grade_size": 720,
                    "participant_scope": "年级",
                    "submission_key": uuid4().hex,
                },
            )
            assert res.status_code == 201, res.text
            exam_ids.append(res.json()["id"])

        # Trigger exam correction, profile target update, and explicit refresh.
        assert client.put(
            f"/api/v1/exams/{exam_ids[1]}",
            headers=headers,
            json={
                "name": "三月二模",
                "exam_date": "2027-03-22",
                "total_score": 522,
                "total_full_mark": 640,
                "grade_rank": 210,
                "grade_size": 720,
                "participant_scope": "年级",
            },
        ).status_code == 200
        assert client.put(
            "/api/v1/profile",
            headers=headers,
            json={
                "student_name": "报告验收",
                "junior_school": "隔离验收初中",
                "grade": "初三",
                "cohort_year": 2027,
                "target_school": "目标高中",
            },
        ).status_code == 200
        assert client.post("/api/v1/dashboard/refresh", headers=headers).status_code == 200

        # Assert complete Stage 1 flow succeeds end-to-end.
        dashboard = client.get("/api/v1/dashboard", headers=headers)
        assert dashboard.status_code == 200
        dash_body = dashboard.json()
        assert dash_body["latest_exam"]["id"] == exam_ids[-1]
        assert dash_body["latest_exam"]["analysis_status"] == "completed"
        assert dash_body["report_id"]
        assert dash_body["forecast"] is not None
        assert dash_body["first_screen"] is not None
        assert dash_body["parent_analysis"] is not None
        assert dash_body["target_school"] == "目标高中"

        trend = client.get("/api/v1/exams/trend", headers=headers)
        assert trend.status_code == 200
        assert len(trend.json()["points"]) == 4

        reports_resp = client.get("/api/v1/reports", headers=headers)
        assert reports_resp.status_code == 200
        reports = reports_resp.json()
        exam_reports = [item for item in reports if item["report_type"] == "exam"]
        monthly_reports = [item for item in reports if item["report_type"] == "monthly"]
        assert len(exam_reports) == 4
        assert len(monthly_reports) == 0

        # Confirm zero monthly records in DB and zero calls to _publish_monthly.
        db_rows = _db_reports_for_owner(owner_id)
        assert len([row for row in db_rows if row.report_type == "monthly"]) == 0
        assert len([row for row in db_rows if row.report_type == "exam"]) >= 4
        assert monthly_calls == []

        # Latest exam report detail and HTML both load cleanly.
        detail = client.get(f"/api/v1/reports/{dash_body['report_id']}", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["content"]["is_latest_revision"] is True
        assert client.get(f"/api/v1/reports/{dash_body['report_id']}/html", headers=headers).status_code == 200
