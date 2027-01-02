"""P5-4 full report redesign & P0/P1/P2 closure verification tests."""
from datetime import date
import re
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.services.prediction import BaselinePredictionEngine, PredictionInput
from app.services.published_reference_data import (
    PublishedReferenceData,
    PublishedReferenceDataService,
    PublishedSchoolReference,
)
from app.services.report_service import StudentReportService


BANNED_PARENT_TERMS = (
    "脱敏",
    "通勤策略",
    "结合本校层次",
    "校准事实",
    "分段表推算",
    "已预留年际波动",
    "规划通道",
    "波动偏大",
    "公开参考较少",
    "录取线待核实",
    "慎作保底",
    "较好发挥可以争取",
    "处于目标边界",
    "按现在的成绩看",
    "按中考预估看",
    "1 人班",
    "缺少可比年级位置，先看考试分数变化",
)


def _xian_2026_reference_bundle() -> PublishedReferenceData:
    return PublishedReferenceData(
        reference_year=2026,
        rank_full_mark=640,
        candidate_count=80500,
        rank_points=(
            (640, 1),
            (615, 2500),
            (600, 7500),
            (585, 18000),
            (575, 23700),
            (565, 28500),
            (555, 33200),
            (545, 37800),
            (538.25, 40800),
            (525, 46500),
            (500, 56000),
            (460, 70000),
        ),
        school_references=(
            PublishedSchoolReference("高新区第四完全中学", 575.0, "多源区间参考校准事实", 2026, 23700, 80500, plan=425, previous_year_plan=200),
            PublishedSchoolReference("西安市雁塔区第二中学", 580.0, "多源公开录取参考", 2026, 20800, 80500, plan=400),
            PublishedSchoolReference("陕师大陆港中学", 578.0, "多源公开录取参考", 2026, 21900, 80500, plan=450),
            PublishedSchoolReference("西安高新唐南中学", 580.0, "多源公开录取参考", 2026, 20600, 80500, plan=360),
            PublishedSchoolReference("西安市阳光中学", 568.0, "多源公开录取参考", 2026, 27100, 80500, plan=350),
            PublishedSchoolReference("西安市航天中学", 567.0, "多源公开录取参考", 2026, 27800, 80500, plan=400),
            PublishedSchoolReference("西安市第八十二中学", 566.0, "多源公开录取参考", 2026, 28200, 80500, plan=380),
            PublishedSchoolReference("西安庆安高级中学", 570.0, "多源公开录取参考", 2026, 26000, 80500, plan=420),
            PublishedSchoolReference("西安东仪中学", 551.0, "多源公开录取参考", 2026, 35400, 80500, plan=320),
            PublishedSchoolReference("西安电子科技中学", 555.0, "多源公开录取参考", 2026, 33200, 80500, plan=340),
            PublishedSchoolReference("西安经开第二中学", 553.0, "多源公开录取参考", 2026, 34300, 80500, plan=360),
            PublishedSchoolReference("西安市第四十五中学", 539.0, "多源公开录取参考", 2026, 40500, 80500, plan=300),
            PublishedSchoolReference("西安市东方中学", 528.0, "多源公开录取参考", 2026, 45100, 80500, plan=300),
        ),
    )


def test_p0_2_physical_basis_uses_observed_total_not_prior_projected_total():
    """P0-2 & P2-3: _physical_basis reports real observed 538.25 (not 557.3) and sanitizes data_sources."""
    engine = BaselinePredictionEngine(_xian_2026_reference_bundle())
    inp = PredictionInput(
        total_score=478.25,
        physical_score=60,
        score_includes_pe=False,
        total_full_mark=640,
        class_rank=29,
        junior_school="西安市高新一中初级中学",
        class_type_standard="平行",
        target_school="高新区第四完全中学",
        analysis_year=2027,
        analysis_date=date(2026, 12, 7),
        admission_region="西安城六区",
    )
    forecast = engine.predict(inp)
    report = engine.build_report(inp)

    assert forecast.projection_basis == "junior_school_tier_prior"
    assert forecast.projected_total_range is not None
    assert forecast.projected_total_range[0] > 550
    # Must report observed total 538.25, NEVER projected lower bound (e.g. 557.3)
    pe_basis = forecast.basis[1]
    assert "538.25" in pe_basis
    assert f"{forecast.projected_total_range[0]:g}" not in pe_basis
    assert "体育成绩已录入 60/60" in pe_basis
    assert "实考计分总分" in pe_basis
    # P2-3: zero internal calibration jargon in report.data_sources
    joined_sources = " ".join(report.data_sources)
    assert "校准事实" not in joined_sources
    assert "多源公开录取参考" in joined_sources


def test_p5_4_six_exam_cloud_simulation_trend_report_and_static_svg_html(monkeypatch):
    """End-to-end 6-exam cloud-profile simulation (高新一中初中平行班第 29 名, 538.25 分) in isolated DB."""
    async def _historical(self, *args, **kwargs):
        return _xian_2026_reference_bundle()

    monkeypatch.setattr(PublishedReferenceDataService, "load_historical_bundle", _historical)

    headers = {"X-Demo-User": f"p5-4-cloud-sim-{uuid4().hex}"}
    with TestClient(app) as client:
        assert client.put(
            "/api/v1/profile",
            headers=headers,
            json={
                "student_name": "张小远",
                "junior_school": "西安市高新一中初级中学",
                "grade": "初三",
                "cohort_year": 2027,
                "admission_region": "西安城六区",
                "class_type_raw": "平行班",
                "class_type_standard": "平行",
                "target_school": "高新区第四完全中学",
            },
        ).status_code == 200

        exams_payload = [
            {
                "name": "模考一", "exam_date": "2026-09-20", "total_score": 430.5, "physical_score": 60,
                "score_includes_pe": False, "total_full_mark": 640, "class_rank": 30,
                "scores": {"chinese": 90, "math": 92, "english": 91, "physics": 60, "politics": 57.5, "history": 40, "pe": 60},
            },
            {
                "name": "二模", "exam_date": "2026-10-12", "total_score": 455.0, "physical_score": 60,
                "score_includes_pe": False, "total_full_mark": 640, "class_rank": 29,
                "scores": {"chinese": 94, "math": 98, "english": 94, "physics": 63, "politics": 60, "history": 46, "pe": 60},
            },
            {
                "name": "三模", "exam_date": "2026-10-28", "total_score": 469.5, "physical_score": 60,
                "score_includes_pe": False, "total_full_mark": 640, "class_rank": 28,
                "scores": {"chinese": 97, "math": 102, "english": 96, "physics": 65, "politics": 62.5, "history": 47, "pe": 60},
            },
            {
                "name": "初三适应性训练5", "exam_date": "2026-11-12", "total_score": 436.5, "physical_score": 60,
                "score_includes_pe": False, "total_full_mark": 640, "class_rank": 29,
                "scores": {"chinese": 95, "math": 90, "english": 93, "physics": 59, "politics": 58.5, "history": 41, "pe": 60},
            },
            {
                "name": "初三适应性训练6", "exam_date": "2026-11-25", "total_score": 474.75, "physical_score": 60,
                "score_includes_pe": False, "total_full_mark": 640, "class_rank": 27,
                "scores": {"chinese": 98, "math": 93, "english": 95, "physics": 65, "politics": 64.75, "history": 59, "pe": 60},
            },
            {
                "name": "初三适应性训练7", "exam_date": "2026-12-07", "total_score": 478.25, "physical_score": 60,
                "score_includes_pe": False, "total_full_mark": 640, "class_rank": 29,
                "scores": {"chinese": 101, "math": 106, "english": 96, "physics": 66, "politics": 63.25, "history": 46, "pe": 60},
            },
        ]
        for row in exams_payload:
            resp = client.post("/api/v1/exams", headers=headers, json={**row, "submission_key": uuid4().hex})
            assert resp.status_code == 201, resp.text

        # P0-5: /exams/trend returns dual-view rank ranges & centers
        trend = client.get("/api/v1/exams/trend", headers=headers).json()
        assert len(trend["points"]) == 6
        latest_pt = trend["points"][-1]
        assert latest_pt["has_distinct_views"] is True
        assert latest_pt["projection_basis"] == "junior_school_tier_prior"
        assert latest_pt["projected_rank_range"] is not None
        assert latest_pt["current_rank_range"] is not None
        assert latest_pt["projected_rank_center"] < latest_pt["current_rank_center"]
        # Default estimated_rank_range aligns with projected view
        assert latest_pt["estimated_rank_range"] == latest_pt["projected_rank_range"]

        # Dashboard & parent_analysis checks
        dash = client.get("/api/v1/dashboard", headers=headers).json()
        assert dash["forecast"]["basis"][1].startswith("体育成绩已录入 60/60，本次实考计分总分 538.25 分")
        pa = dash["parent_analysis"]
        # P2-1: Full 6-exam history (not truncated to 3) + dip attribution
        assert len(pa["history"]) == 6
        assert [row["total_score"] for row in pa["history"]] == [490.5, 515.0, 529.5, 496.5, 534.75, 538.25]
        assert "试卷难度波动" in pa["trend_summary"]
        assert "总分连续上涨" not in pa["trend_summary"]

        # P2-2: PE separated from cultural 6 subjects; cultural 6 subjects sorted by rate with dynamic roles
        assert pa["pe_status"]["score"] == 60.0
        assert pa["pe_status"]["is_full"] is True
        assert len(pa["subjects"]) == 6
        assert all(s["key"] != "pe" for s in pa["subjects"])
        rates = [s["rate"] for s in pa["subjects"]]
        assert rates == sorted(rates, reverse=True)
        assert pa["subjects"][0]["key"] == "math"
        hist_sub = next(s for s in pa["subjects"] if s["key"] == "history")
        assert hist_sub["role"] == "波动预警"
        assert all(s["role"] != "持续观察" for s in pa["subjects"])
        assert len(pa["lever_points"]) == 2

        # P0-4: strong-school prior narrative aligned (zero contradiction)
        assert "缺少可比年级位置" not in pa["local_note"]
        assert "高新一中" in pa["local_note"]
        assert "平行班第 29 名" in pa["local_note"]

        # P1-3: symmetric target benchmark with objective 2026 plan
        tb = pa["target_benchmark"]
        assert tb["school"] == "高新区第四完全中学"
        assert tb["plan_2026"] == 425
        assert tb["projected"]["score_gap_text"]
        assert tb["current"]["score_gap_text"]
        assert "2027 届具体录取走势待当年招生计划公布后复核" in tb["projected"]["bridge_note"]

        # P1-6: report list preview prioritizes 综合预估
        reports = client.get("/api/v1/reports", headers=headers).json()
        latest_report = reports[0]
        assert "约" in latest_report["preview"]["rank"]

        detail = client.get(f"/api/v1/reports/{latest_report['id']}", headers=headers).json()
        outcomes = detail["content"]["outcomes"]
        assert [o["title"] for o in outcomes] == ["综合预估", "仅看卷面分"]
        assert outcomes[0]["is_primary"] is True

        # Real HTML built by build-report.js: 3 non-empty static SVGs, anonymized name, zero banned words
        html = client.get(f"/api/v1/reports/{latest_report['id']}/html", headers=headers).text
        rendered_body = html.split("<script")[0]
        assert "张小远" not in rendered_body  # student real name hidden in shareable HTML
        assert "分享版 · 已隐藏姓名 · 分数与位次仅供参考" in rendered_body
        assert "完整冲稳保梯度" in rendered_body

        # Assert all 3 static inline SVGs exist and have real drawn primitives
        for svg_id in ("trendSvg", "subjectBarsSvg", "targetScaleSvg"):
            m = re.search(rf'<svg[^>]*id="{svg_id}"[^>]*>([\s\S]*?)</svg>', rendered_body)
            assert m is not None, f"Missing static SVG #{svg_id}"
            inner = m.group(1)
            assert any(tag in inner for tag in ("<polyline", "<rect", "<circle", "<line")), f"Empty SVG #{svg_id}"

        # No banned terms in rendered HTML body
        for term in BANNED_PARENT_TERMS:
            assert term not in rendered_body, f"Banned term '{term}' found in rendered HTML body"


def test_p5_4_single_exam_graceful_svg_and_rank_size_none():
    """Single-exam HTML still renders non-empty SVGs and _rank_size returns None without grade_size."""
    from types import SimpleNamespace

    assert StudentReportService._rank_size([SimpleNamespace(grade_size=None)]) is None
    assert StudentReportService._rank_size([SimpleNamespace(grade_size=680)]) == 680

    minimal_input = {
        "meta": {
            "year": 2026,
            "cohortYear": 2027,
            "examDate": "2026-12-07",
            "examName": "单场测验",
            "title": "单场测验升学分析报告",
            "studentSummary": "2027 届 · 西安高新一中初级中学（平行班 · 班排第 29 名）",
            "admissionLabel": "西安高新一中初级中学",
            "targetLabel": "高新区第四完全中学",
            "reportedTotal": 538.25,
            "fullMark": 640,
        },
        "glance": {"verdictHtml": "<strong>综合预估</strong>", "kpis": [{"label": "综合预估全区位次", "value": "约 18,800–32,300 名", "note": "全区前 23%–40%"}]},
        "subjects": [
            {"key": "math", "name": "数学", "max": 120, "finalScore": 106, "countInTotal": True, "tone": "high", "role": "优势稳分", "action": "稳健保持"},
            {"key": "chinese", "name": "语文", "max": 120, "finalScore": 101, "countInTotal": True, "tone": "high", "role": "优势稳分", "action": "稳健保持"},
            {"key": "english", "name": "英语", "max": 120, "finalScore": 96, "countInTotal": True, "tone": "mid", "role": "重点提分", "action": "专项突破"},
        ],
        "data": {
            "classSize": None,
            "exams": [{"label": "单场测验", "display": "2026.12 单场测验", "scores": {"math": 106, "chinese": 101, "english": 96}, "total_score": 538.25, "rank": None, "class_rank": 29, "final": True}],
        },
        "conclusion": {"title": "核心结论", "verdictHtml": "<strong>综合预估</strong>", "cards": [], "takeawayHtml": ""},
        "school": {"title": "目标高中对标", "entrance": {"studentScore": 538.25}, "evidence": []},
        "path": {"title": "路径", "milestones": [], "scenarios": []},
        "action": {"title": "行动", "timeline": [{"time": "行动 1", "title": "保持节奏", "text": "继续记录模考"}], "observationItems": [], "courseCheckItems": []},
        "decisions": {"title": "原则", "cards": []},
        "outcomes": [{"key": "reasonable_projection", "title": "综合预估", "score": "约 557–584 分", "rank": "城六区 约 18,800–32,300 名", "groups": [{"key": "reach", "label": "冲", "schools": ["高新区第四完全中学"]}]}],
        "validation": {"allowTotalMismatch": True},
        "sources": [],
        "footer": "NextPath · 西安中考升学规划 ｜ 分享版 · 已隐藏姓名 · 分数与位次仅供参考。",
    }
    html = StudentReportService._render_html(minimal_input)
    body = html.split("<script")[0]
    for svg_id in ("trendSvg", "subjectBarsSvg", "targetScaleSvg"):
        m = re.search(rf'<svg[^>]*id="{svg_id}"[^>]*>([\s\S]*?)</svg>', body)
        assert m is not None
        assert "<rect" in m.group(1) or "<circle" in m.group(1)
    for term in BANNED_PARENT_TERMS:
        assert term not in body
