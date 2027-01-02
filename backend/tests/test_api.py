from fastapi.testclient import TestClient
from uuid import uuid4

from app.core.config import settings
from app.main import app


def test_health() -> None:
    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_exam_creation_and_dashboard() -> None:
    headers = {"X-Demo-User": "test-family"}
    with TestClient(app) as client:
        profile = client.put(
            "/api/v1/profile",
            headers=headers,
            json={
                "student_name": "小远", "junior_school": "示例初中", "grade": "初三",
                "class_type_raw": "创新班", "class_type_standard": "创新",
                "target_school": "西安高新第一中学",
            },
        )
        created = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "测试月考",
                "exam_date": "2026-08-03",
                "total_score": 615,
                "class_rank": 28,
                "grade_rank": 28,
                "grade_size": 680,
                "exam_scope": "九年级总复习范围",
                "participant_scope": "年级",
                "participant_count": 680,
                "paper_version": "校内A卷",
                "scores": {},
            },
        )
    dashboard = client.get("/api/v1/dashboard", headers=headers)
    reports = client.get("/api/v1/reports", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["class_type_standard"] == "创新"
    assert created.status_code == 201
    assert dashboard.status_code == 200
    assert dashboard.json()["latest_exam"]["total_score"] == 615
    assert dashboard.json()["latest_exam"]["physical_score"] == 60
    assert dashboard.json()["latest_exam"]["grade_size"] == 680
    assert dashboard.json()["latest_exam"]["participant_scope"] == "年级"
    assert dashboard.json()["forecast"]["target_gap"] is None
    assert dashboard.json()["forecast"]["current_snapshot"]["title"] == "当前现状"
    assert dashboard.json()["forecast"]["reasonable_projection"]["title"] == "合理预测"
    assert dashboard.json()["first_screen"]["score_rate"] == "96.1%"
    assert dashboard.json()["first_screen"]["grade_text"] == "年级第 28 / 680 名"
    trend = client.get("/api/v1/exams/trend", headers=headers)
    assert trend.status_code == 200
    assert trend.json()["points"][0]["exam_name"] == "测试月考"
    point = trend.json()["points"][0]
    assert point["score_rate"] == round(point["total_score"] / point["full_mark"] * 100, 1)
    assert reports.status_code == 200
    assert reports.json()
    assert reports.json()[0]["preview"]
    detail = client.get(f"/api/v1/reports/{reports.json()[0]['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["content"]["target"] == "西安高新第一中学"
    assert detail.json()["content"]["kpis"]
    unauthorized_detail = client.get(
        f"/api/v1/reports/{reports.json()[0]['id']}",
        headers={"X-Demo-User": "another-family"},
    )
    assert unauthorized_detail.status_code == 404
    html = client.get(f"/api/v1/reports/{reports.json()[0]['id']}/html", headers=headers)
    assert html.status_code == 200
    assert "升学分析报告" in html.text
    assert "综合预估" in html.text
    assert "仅看卷面分" in html.text
    assert "政策提示" not in html.text
    assert "数据来源与可信度说明" not in html.text
    assert "已使用" not in html.text


def test_exam_score_uses_a_single_inclusive_total_definition() -> None:
    """Manual totals stay intact; subject totals are recalculated with PE included."""
    headers = {"X-Demo-User": f"inclusive-score-family-{uuid4().hex}"}
    with TestClient(app) as client:
        assert client.put(
            "/api/v1/profile",
            headers=headers,
            json={"student_name": "小宁", "junior_school": "示例初中", "grade": "初三"},
        ).status_code == 200
        manual = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "一模", "exam_date": "2026-03-18", "total_score": 520,
                "scores": {},
            },
        )
        subjects = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "二模", "exam_date": "2026-04-18", "total_score": 999,
                "physical_score": 60,
                "scores": {"chinese": 108, "math": 112, "english": 110, "pe": 57},
            },
        )

    assert manual.status_code == 201
    assert manual.json()["total_score"] == 520
    assert manual.json()["physical_score"] == 60
    assert manual.json()["score_includes_pe"] is True
    assert subjects.status_code == 201
    # Partial subject scores are retained for cross-checking; they do not
    # silently replace the explicitly supplied total.
    assert subjects.json()["total_score"] == 999
    assert subjects.json()["physical_score"] == 57
    assert subjects.json()["scores"] == {"chinese": 108, "math": 112, "english": 110, "pe": 57}
    assert subjects.json()["score_includes_pe"] is True


def test_complete_score_sheet_requires_consistent_total_on_create_and_update():
    headers = {"X-Demo-User": f"entry-total-{uuid4().hex}"}
    body = {"name": "初三适应性训练5", "exam_date": "2026-05-19", "total_full_mark": 640,
            "total_score": 438.5, "physical_score": 54, "score_includes_pe": False, "class_rank": 34,
            "scores": {"chinese": 92, "math": 98, "english": 98.5, "physics": 59, "politics": 69, "history": 22}}
    with TestClient(app) as client:
        assert client.put("/api/v1/profile", headers=headers, json={
            "student_name": "测试", "junior_school": "示例初中", "grade": "初三",
        }).status_code == 200
        assert client.post("/api/v1/exams", headers=headers, json={**body, "total_score": 436.5}).status_code == 422
        saved = client.post("/api/v1/exams", headers=headers, json=body)
        assert saved.status_code == 201, saved.text
        exam = saved.json()
        assert exam["total_score"] == 438.5 and exam["physical_score"] == 54 and exam["class_rank"] == 34
        dashboard = client.get("/api/v1/dashboard", headers=headers, params={"exam_id": exam["id"]}).json()
        assert dashboard["forecast"]["current_snapshot"]["total_range"] == [492.5, 492.5]
        report = client.get("/api/v1/reports/" + dashboard["report_id"], headers=headers).json()
        assert "492.5" in str(report["content"])
        url = "/api/v1/exams/" + exam["id"]
        assert client.put(url, headers=headers, json={**body, "score_includes_pe": True}).status_code == 422
        corrected = client.put(url, headers=headers, json={
            **body, "score_includes_pe": True, "total_score": 492.5,
        })
        assert corrected.status_code == 200, corrected.text
        assert corrected.json()["total_score"] == 492.5


def test_exam_list_and_trend_share_inclusive_totals_and_full_marks():
    headers = {"X-Demo-User": f"score-display-{uuid4().hex}"}
    with TestClient(app) as client:
        assert client.put("/api/v1/profile", headers=headers, json={
            "student_name": "测试", "junior_school": "示例初中", "grade": "初三",
        }).status_code == 200
        cases = [
            ("初三适应性训练6", "2026-05-31", 474.75, 60, False, 640, 534.75),
            ("三模", "2026-04-20", 529.5, 60, True, None, 529.5),
            ("体育零分", "2026-04-21", 520, 0, False, 640, 520),
            ("专项考试", "2026-04-22", 205, 0, False, 240, 205),
        ]
        expected = {}
        for name, date, total, pe, includes_pe, full_mark, inclusive in cases:
            response = client.post("/api/v1/exams", headers=headers, json={
                "name": name, "exam_date": date, "total_score": total, "physical_score": pe,
                "score_includes_pe": includes_pe, "total_full_mark": full_mark,
                "comparison_mode": "special" if name == "专项考试" else "standard",
            })
            assert response.status_code == 201, response.text
            expected[response.json()["id"]] = (total, inclusive, full_mark or 640)
            if name == "初三适应性训练6":
                dashboard = client.get("/api/v1/dashboard", headers=headers, params={"exam_id": response.json()["id"]}).json()
                assert dashboard["first_screen"]["score"] == "534.75"
                assert dashboard["first_screen"]["score_rate"] == "83.6%"
                assert dashboard["parent_analysis"]["history"][-1]["total_score"] == inclusive

        items = client.get("/api/v1/exams", headers=headers).json()
        points = {row["exam_id"]: row for row in client.get("/api/v1/exams/trend", headers=headers).json()["points"]}
        assert len(items) == len(expected) == len(points)
        for item in items:
            total, inclusive, full_mark = expected[item["id"]]
            point = points[item["id"]]
            assert item["total_score"] == total
            assert item["inclusive_total_score"] == point["total_score"] == inclusive
            assert item["analysis_full_mark"] == point["full_mark"] == full_mark


def test_family_can_delete_profile_scores_and_reports() -> None:
    headers = {"X-Demo-User": f"delete-family-{uuid4().hex}"}
    with TestClient(app) as client:
        assert client.put(
            "/api/v1/profile", headers=headers,
            json={"student_name": "待删除", "junior_school": "示例初中", "grade": "初三"},
        ).status_code == 200
        assert client.post(
            "/api/v1/exams", headers=headers,
            json={"name": "一模", "exam_date": "2026-03-10", "total_score": 490.5},
        ).status_code == 201
        assert client.delete("/api/v1/profile", headers=headers).status_code == 204
        profile = client.get("/api/v1/profile", headers=headers)
        assert profile.status_code == 200
        assert profile.json()["student_name"] == ""


def test_deleting_one_exam_removes_its_reports_and_rebuilds_later_history(monkeypatch):
    monkeypatch.setattr(settings, "report_signing_secret", "report-delete-test")
    headers = {"X-Demo-User": f"delete-exam-{uuid4().hex}"}
    with TestClient(app) as client:
        assert client.put("/api/v1/profile", headers=headers, json={
            "student_name": "测试", "junior_school": "示例初中", "cohort_year": 2026,
        }).status_code == 200
        exam_ids = []
        for date, name, total in [("2026-03-10", "一模", 510), ("2026-04-10", "二模", 520), ("2026-05-10", "三模", 530)]:
            response = client.post("/api/v1/exams", headers=headers, json={
                "name": name, "exam_date": date, "total_score": total, "total_full_mark": 640,
            })
            assert response.status_code == 201
            exam_ids.append(response.json()["id"])
        first, middle, last = exam_ids
        reports = {row["exam_id"]: row["id"] for row in client.get("/api/v1/reports", headers=headers).json()}
        middle_url = f"/api/v1/exams/{middle}"
        assert client.delete(middle_url, headers={"X-Demo-User": f"other-{uuid4().hex}"}).status_code == 404
        outcome = client.put("/api/v1/profile/outcome", headers=headers, json={
            "exam_id": middle, "final_total_score": 545, "consent": True,
        })
        assert outcome.status_code == 200, outcome.text

        assert client.delete(middle_url, headers=headers).status_code == 204
        assert client.get(middle_url, headers=headers).status_code == 404
        assert client.delete(middle_url, headers=headers).status_code == 404
        assert [row["id"] for row in client.get("/api/v1/exams", headers=headers).json()] == [last, first]
        assert client.get("/api/v1/profile/outcome", headers=headers).json()["submission"] is None
        trend = client.get("/api/v1/exams/trend", headers=headers).json()
        assert [row["exam_id"] for row in trend["points"]] == [first, last]
        dashboard = client.get("/api/v1/dashboard", headers=headers).json()
        assert dashboard["latest_exam"]["id"] == last
        assert dashboard["latest_exam"]["analysis_status"] == "completed"
        assert [row["id"] for row in dashboard["parent_analysis"]["history"]] == [first, last]
        for removed_report in (reports[middle], reports[last]):
            assert client.get(f"/api/v1/reports/{removed_report}", headers=headers).status_code == 404
        assert client.get(f"/api/v1/reports/{reports[first]}", headers=headers).status_code == 200

        assert client.delete(f"/api/v1/exams/{last}", headers=headers).status_code == 204
        assert client.get("/api/v1/dashboard", headers=headers).json()["latest_exam"]["id"] == first
        assert client.delete(f"/api/v1/exams/{first}", headers=headers).status_code == 204
        assert client.get("/api/v1/dashboard", headers=headers).json()["latest_exam"] is None


def test_unsupported_admission_region_does_not_use_xian_scheme() -> None:
    headers = {"X-Demo-User": f"region-family-{uuid4().hex}"}
    with TestClient(app) as client:
        profile = client.put(
            "/api/v1/profile", headers=headers,
            json={"student_name": "区域测试", "junior_school": "示例初中", "grade": "初三", "admission_region": "西咸新区"},
        )
        assert profile.status_code == 200
        assert profile.json()["admission_region"] == "西咸新区"
        scheme = client.get("/api/v1/profile/scoring-scheme", headers=headers)
        assert scheme.status_code == 404


def test_seven_mock_exams_generate_saved_reports_and_support_correction(monkeypatch) -> None:
    monkeypatch.setattr(settings, "report_signing_secret", "report-test-secret")
    headers = {"X-Demo-User": f"seven-exam-family-{uuid4().hex}"}
    score_rows = {}
    with TestClient(app) as client:
        assert client.put(
            "/api/v1/profile",
            headers=headers,
            json={"student_name": "小航", "junior_school": "示例初中", "grade": "初三", "target_school": "西安高新第一中学"},
        ).status_code == 200
        exam_ids = []
        for year, month, score, rank in ((2025, 9, 586, 240), (2025, 10, 590, 216), (2025, 11, 593, 196), (2025, 12, 596, 176), (2026, 1, 600, 152), (2026, 3, 604, 130), (2026, 4, 608, 108)):
            payload = {
                "name": f"{month}月模考",
                "exam_date": f"{year}-{month:02d}-15",
                "total_score": score,
                "grade_rank": rank,
                "grade_size": 680,
                "scores": score_rows,
            }
            response = client.post("/api/v1/exams", headers=headers, json=payload)
            assert response.status_code == 201, response.text
            exam_ids.append(response.json()["id"])
        reports = client.get("/api/v1/reports", headers=headers)
        assert reports.status_code == 200
        assert len([item for item in reports.json() if item["report_type"] == "exam"]) == 7
        assert len([item for item in reports.json() if item["report_type"] == "monthly"]) == 0
        corrected = client.put(
            f"/api/v1/exams/{exam_ids[0]}",
            headers=headers,
            json={
                "name": "9月模考（已核对）", "exam_date": "2025-09-15", "total_score": 588,
                "grade_rank": 230, "grade_size": 680, "scores": score_rows,
            },
        )
        assert corrected.status_code == 200
        updated_reports = client.get("/api/v1/reports", headers=headers)
        assert len([item for item in updated_reports.json() if item["report_type"] == "exam"]) == 7
        monthly = [item for item in updated_reports.json() if item["report_type"] == "monthly"]
        assert len(monthly) == 0
        report_id = updated_reports.json()[0]["id"]
        unsigned = client.get(f"/api/v1/reports/published/{report_id}")
        assert unsigned.status_code == 422
        access = client.post(f"/api/v1/reports/{report_id}/access", headers=headers)
        assert access.status_code == 200
        denied = client.post(
            f"/api/v1/reports/{report_id}/access",
            headers={"X-Demo-User": f"other-family-{uuid4().hex}"},
        )
        assert denied.status_code == 404
        published = client.get(access.json()["url"])
        assert published.status_code == 200
        assert "总分走势" in published.text
        assert "历次成绩与位次走势" in published.text
        assert client.get(access.json()["url"] + "x").status_code == 401


def test_analysis_records_missing_data_as_idempotent_gap(monkeypatch) -> None:
    monkeypatch.setattr(settings, "data_admin_key", "analysis-gap-test-key")
    owner = f"gap-family-{uuid4().hex}"
    target = f"待补边界高中-{uuid4().hex}"
    family_headers = {"X-Demo-User": owner}
    admin_headers = {"X-Data-Admin-Key": "analysis-gap-test-key"}
    with TestClient(app) as client:
        assert client.put(
            "/api/v1/profile",
            headers=family_headers,
            json={
                "student_name": "小策",
                "junior_school": "待补映射初中",
                "grade": "初三",
                "class_type_standard": "未知",
                "target_school": target,
            },
        ).status_code == 200
        assert client.post(
            "/api/v1/exams",
            headers=family_headers,
            json={
                "name": "一模",
                "exam_date": "2026-03-20",
                "total_score": 520,
                "grade_rank": 180,
                "grade_size": 900,
            },
        ).status_code == 201
        assert client.get("/api/v1/dashboard", headers=family_headers).status_code == 200
        assert client.get("/api/v1/dashboard", headers=family_headers).status_code == 200
        gaps = client.get(
            "/api/v1/data/gaps", headers=admin_headers, params={"status": "open"}
        )
        assert gaps.status_code == 200
        target_gap = next(
            item for item in gaps.json()
            if item["gap_type"] == "school_boundary"
            and item["details"].get("target_school") == target
        )
        assert target_gap["affected_users"] == 1


def test_exam_read_and_input_snapshot_expose_inclusive_total_score() -> None:
    import asyncio
    from datetime import date
    from sqlalchemy import select
    from app.core.database import SessionLocal
    from app.domain.models import AnalysisRun
    from app.domain.schemas import ExamRead

    # Direct schema validation for backward compatibility & edge cases.
    excluded_pe = ExamRead(
        id="exam-excl",
        name="初三适应性训练7",
        exam_date=date(2026, 12, 7),
        total_score=478.25,
        total_full_mark=640,
        physical_score=60,
        score_includes_pe=False,
    )
    assert excluded_pe.total_score == 478.25
    assert excluded_pe.inclusive_total_score == 538.25

    included_pe = ExamRead(
        id="exam-incl",
        name="三模",
        exam_date=date(2026, 4, 20),
        total_score=529.5,
        total_full_mark=640,
        physical_score=60,
        score_includes_pe=True,
    )
    assert included_pe.total_score == 529.5
    assert included_pe.inclusive_total_score == 529.5

    zero_pe = ExamRead(
        id="exam-zero-pe",
        name="体育零分",
        exam_date=date(2026, 4, 21),
        total_score=520,
        total_full_mark=640,
        physical_score=0,
        score_includes_pe=False,
    )
    assert zero_pe.inclusive_total_score == 520

    default_pe = ExamRead(
        id="exam-default-pe",
        name="默认体育分",
        exam_date=date(2026, 4, 22),
        total_score=478.1,
        total_full_mark=640,
        physical_score=59.2,
        score_includes_pe=False,
    )
    assert default_pe.inclusive_total_score == 537.3

    # End-to-end API & AnalysisRun.input_snapshot verification.
    headers = {"X-Demo-User": f"inclusive-snapshot-{uuid4().hex}"}
    with TestClient(app) as client:
        assert client.put(
            "/api/v1/profile",
            headers=headers,
            json={"student_name": "小测", "junior_school": "示例初中", "grade": "初三"},
        ).status_code == 200

        pe_included = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "三模",
                "exam_date": "2026-04-20",
                "total_score": 529.5,
                "total_full_mark": 640,
                "physical_score": 60,
                "score_includes_pe": True,
            },
        )
        assert pe_included.status_code == 201, pe_included.text
        assert pe_included.json()["total_score"] == 529.5
        assert pe_included.json()["inclusive_total_score"] == 529.5

        pe_excluded = client.post(
            "/api/v1/exams",
            headers=headers,
            json={
                "name": "初三适应性训练7",
                "exam_date": "2026-12-07",
                "total_score": 478.25,
                "total_full_mark": 640,
                "physical_score": 60,
                "score_includes_pe": False,
                "scores": {
                    "chinese": 97.5, "math": 106, "english": 107.75,
                    "physics": 59, "politics": 66, "history": 42, "pe": 60,
                },
            },
        )
        assert pe_excluded.status_code == 201, pe_excluded.text
        exam_id = pe_excluded.json()["id"]
        assert pe_excluded.json()["total_score"] == 478.25
        assert pe_excluded.json()["inclusive_total_score"] == 538.25

        fetched = client.get(f"/api/v1/exams/{exam_id}", headers=headers)
        assert fetched.status_code == 200
        assert fetched.json()["total_score"] == 478.25
        assert fetched.json()["inclusive_total_score"] == 538.25

        dashboard = client.get("/api/v1/dashboard", headers=headers, params={"exam_id": exam_id})
        assert dashboard.status_code == 200
        body = dashboard.json()
        assert body["latest_exam"]["total_score"] == 478.25
        assert body["latest_exam"]["inclusive_total_score"] == 538.25
        trend_by_id = {row["id"]: row for row in body["trend"]}
        assert trend_by_id[pe_included.json()["id"]]["inclusive_total_score"] == 529.5
        assert trend_by_id[exam_id]["inclusive_total_score"] == 538.25

        run_id = body["analysis_run_id"]
        assert run_id

        async def _load_snapshot() -> dict:
            async with SessionLocal() as session:
                run = await session.scalar(select(AnalysisRun).where(AnalysisRun.id == run_id))
                assert run is not None
                return run.input_snapshot

        snapshot = asyncio.run(_load_snapshot())
        assert snapshot["total_score"] == 478.25
        assert snapshot["inclusive_total_score"] == 538.25
        history_by_id = {row["id"]: row for row in snapshot["history"]}
        assert history_by_id[pe_included.json()["id"]]["total"] == 529.5
        assert history_by_id[pe_included.json()["id"]]["inclusive_total"] == 529.5
        assert history_by_id[exam_id]["total"] == 478.25
        assert history_by_id[exam_id]["inclusive_total"] == 538.25
