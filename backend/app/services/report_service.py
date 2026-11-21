import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.models import Exam, StudentProfile, StudentReport
from app.domain.schemas import AdmissionReport, Forecast, StudentReportDetail, StudentReportRead
from app.core.config import settings
from app.core.tokens import issue_token, verify_token
from app.repositories.report_repository import ReportRepository
from app.services.published_reference_data import PublishedReferenceData


SUBJECTS = (
    ("chinese", "语文", 120),
    ("math", "数学", 120),
    ("english", "英语", 120),
    ("physics", "物理", 80),
    ("history", "历史", 60),
    ("politics", "道法", 80),
    ("pe", "体育", 60),
)
REPORTING_ROOT = Path(__file__).resolve().parents[1] / "reporting"
REPORT_BUILDER = REPORTING_ROOT / "skill_scripts" / "build-report.js"


@dataclass(frozen=True)
class ReportContext:
    profile: StudentProfile
    exam: Exam
    exams: list[Exam]
    forecast: Forecast
    admission_report: AdmissionReport
    reference_data: PublishedReferenceData | None
    analysis_run_id: str | None
    change_summary: dict | None = None


class StudentReportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = ReportRepository(session)

    async def publish(self, context: ReportContext) -> StudentReportRead:
        report_json = self._build_input(context)
        record = await self.repository.latest_exam_report(context.profile.id, context.exam.id)
        if record and record.analysis_run_id == context.analysis_run_id:
            return StudentReportRead.model_validate(record)
        if record:
            report_json["revisions"] = [
                *(record.report_json.get("revisions") or []),
                {"id": record.id, "at": str(record.created_at), "title": record.title},
            ]
        html_content = self._render_html(report_json)
        record = await self.repository.add(StudentReport(
            profile_id=context.profile.id,
            exam_id=context.exam.id,
            analysis_run_id=context.analysis_run_id,
            report_type="exam",
            created_at=datetime.now(timezone.utc),
            title=f"{context.exam.name}升学分析报告",
            report_json=report_json,
            html_content=html_content,
        ))
        # Monthly automation is outside the first-stage publication path.
        # Existing monthly snapshots remain readable and are not rewritten.
        await self.session.commit()
        return StudentReportRead(
            id=record.id,
            exam_id=record.exam_id,
            title=record.title,
            status=record.status,
            report_type=record.report_type,
            period_key=record.period_key,
            created_at=record.created_at,
            preview=self._list_preview(record.report_json),
        )

    async def _publish_monthly(self, context: ReportContext) -> None:
        period_key = context.exam.exam_date.strftime("%Y-%m")
        report_json = self._build_input(context)
        title = f"{context.exam.exam_date.year}年{context.exam.exam_date.month}月升学月报"
        monthly_count = sum(1 for item in context.exams if item.exam_date.strftime("%Y-%m") == period_key)
        report_json["meta"]["title"] = title
        report_json["meta"]["description"] = f"本月已记录 {monthly_count} 次成绩，关注位置和目标变化。"
        report_json["meta"]["outputTitle"] = f"nextpath-monthly-{context.profile.id}-{period_key}"
        html_content = self._render_html(report_json)
        existing = await self.repository.monthly_for_period(context.profile.id, period_key)
        if existing:
            existing.exam_id = context.exam.id
            existing.analysis_run_id = context.analysis_run_id
            existing.title = title
            existing.report_json = report_json
            existing.html_content = html_content
            existing.status = "published"
            await self.session.flush()
            return
        await self.repository.add(StudentReport(
            profile_id=context.profile.id,
            exam_id=context.exam.id,
            analysis_run_id=context.analysis_run_id,
            report_type="monthly",
            period_key=period_key,
            title=title,
            report_json=report_json,
            html_content=html_content,
        ))

    async def list_for_profile(self, profile_id: str) -> list[StudentReportRead]:
        reports = await self.repository.list_for_profile(profile_id)
        seen = set()
        grouped = []
        for item in reports:
            key = (item.report_type, item.exam_id) if item.report_type == "exam" else (item.report_type, item.period_key)
            if key not in seen:
                seen.add(key)
                grouped.append(item)
        return [
            StudentReportRead(
                id=item.id,
                exam_id=item.exam_id,
                title=item.title,
                status=item.status,
                report_type=item.report_type,
                period_key=item.period_key,
                created_at=item.created_at,
                preview=self._list_preview(item.report_json),
            )
            for item in grouped
        ]

    async def get_for_profile(self, profile_id: str, report_id: str) -> StudentReport:
        report = await self.repository.get_for_profile(profile_id, report_id)
        if not report:
            raise HTTPException(status_code=404, detail="未找到这份报告")
        return report

    async def detail_for_profile(self, profile_id: str, report_id: str) -> StudentReportDetail:
        report = await self.get_for_profile(profile_id, report_id)
        return StudentReportDetail(
            id=report.id,
            exam_id=report.exam_id,
            title=report.title,
            status=report.status,
            report_type=report.report_type,
            period_key=report.period_key,
            created_at=report.created_at,
            content=self._native_content(report.report_json),
        )

    async def get_public_html(self, report_id: str) -> StudentReport:
        report = await self.repository.get(report_id)
        if not report:
            raise HTTPException(status_code=404, detail="未找到这份报告")
        return report

    def create_access_url(self, report_id: str) -> str:
        if not settings.report_signing_secret:
            raise HTTPException(status_code=503, detail="报告访问签名尚未配置")
        token = issue_token(
            {"type": "report", "report_id": report_id},
            settings.report_signing_secret,
            settings.report_token_ttl_seconds,
        )
        return f"{settings.public_api_base_url}/reports/published/{report_id}?token={token}"

    def verify_access_token(self, report_id: str, token: str) -> None:
        if not settings.report_signing_secret:
            raise HTTPException(status_code=503, detail="报告访问签名尚未配置")
        payload = verify_token(token, settings.report_signing_secret, expected_type="report")
        if payload.get("report_id") != report_id:
            raise HTTPException(status_code=401, detail="报告链接已失效，请重新打开")

    @classmethod
    def _native_content(cls, report_json: dict) -> dict:
        """Stable, parent-facing payload for the mini program without web-view."""
        meta = report_json.get("meta") or {}
        glance = report_json.get("glance") or {}
        conclusion = report_json.get("conclusion") or {}
        data = report_json.get("data") or {}
        action = report_json.get("action") or {}
        subjects = [
            {
                "name": item.get("name", "科目"),
                "score": cls._display_number(item.get("finalScore")),
                "full_mark": cls._display_number(item.get("max")),
            }
            for item in report_json.get("subjects", [])
            if item.get("table", True) and isinstance(item.get("finalScore"), (int, float))
        ]
        history = []
        for item in data.get("exams", []):
            scores = item.get("scores") or {}
            total = item.get('total_score', sum(value for value in scores.values() if isinstance(value, (int, float))))
            history.append({
                "label": item.get("display") or item.get("label") or "一次考试",
                "total": cls._display_number(total),
                "rank": f"年级第 {item['rank']} 名" if item.get("rank") else "排名待补充",
                "is_current": bool(item.get("final")),
            })
        school = report_json.get("school") or {}
        path = report_json.get("path") or {}
        decisions = report_json.get("decisions") or {}
        outcomes = [
            {
                "title": item.get("title", ""),
                "score": item.get("score") or "待计算",
                "rank": item.get("rank") or "位置仍需观察",
                "scope": item.get("scope") or "学校范围仍需观察",
                "target": item.get("target") or "",
                "groups": item.get("groups") or [],
            }
            for item in (report_json.get("outcomes") or [])
        ]
        return {
            "title": meta.get("title") or "升学分析报告",
            "revisions": report_json.get("revisions") or [],
            "change_summary": report_json.get('change_summary'),
            "description": meta.get("description") or "围绕目标，持续记录成绩变化。",
            "target": meta.get("targetLabel") or "尚未设置目标高中",
            "junior_school": meta.get("admissionLabel") or "初中信息待补充",
            "reported_total": cls._display_number(meta.get("reportedTotal")),
            "verdict": cls._plain_text(conclusion.get("verdictHtml") or glance.get("verdictHtml")),
            "takeaway": cls._plain_text(conclusion.get("takeawayHtml") or glance.get("verdictHtml")),
            "preview": cls._list_preview(report_json),
            "kpis": [
                {
                    "label": item.get("label", ""),
                    "value": str(item.get("value", "待计算")),
                    "note": item.get("note", ""),
                    "tone": item.get("tone", "teal"),
                }
                for item in glance.get("kpis", [])
            ],
            "conditions": [
                {"label": item.get("label", ""), "text": item.get("text", ""), "tone": item.get("tone", "good")}
                for item in glance.get("conditions", [])
            ],
            "decision_cards": [
                {"title": item.get("title", ""), "text": item.get("text", ""), "icon": item.get("icon", "")}
                for item in decisions.get("cards", [])
            ],
            "final_verdict": cls._plain_text(decisions.get("finalVerdictHtml")),
            "subjects": [
                {
                    **item,
                    "role": src.get("role") or "持续观察",
                    "action": src.get("action") or "连续记录后再判断该科变化。",
                    "tone": src.get("tone", "mid"),
                }
                for item, src in zip(subjects, [src for src in report_json.get("subjects", []) if src.get("table", True) and isinstance(src.get("finalScore"), (int, float))])
            ],
            "history": history,
            "outcomes": outcomes,
            "school": {
                "title": school.get("title") or "学校层次判断",
                "lead": school.get("lead") or "围绕目标持续观察当前位置和差距。",
                "environment_title": school.get("environmentTitle") or "参考信息",
                "environment": cls._plain_text(school.get("environmentHtml")),
                "interpretation_title": school.get("interpretationTitle") or "当前判断",
                "interpretation": cls._plain_text(school.get("interpretationHtml")),
                "takeaway": cls._plain_text(school.get("takeawayHtml")),
                "tiers": (school.get("position") or {}).get("tiers", []),
                "evidence": [
                    {
                        "level": item.get("level", "third_party"),
                        "metric": item.get("metric", "参考"),
                        "title": item.get("title", ""),
                        "detail": item.get("detail", ""),
                    }
                    for item in school.get("evidence", [])
                ],
            },
            "path": {
                "title": path.get("title") or "后续观察路径",
                "milestones": [
                    {
                        "time": item.get("time", ""),
                        "goal": cls._plain_text(item.get("goalHtml") or item.get("goal") or ""),
                        "tone": item.get("tone", "next"),
                    }
                    for item in path.get("milestones", [])
                ],
                "scenarios": path.get("scenarios", []),
                "takeaway": cls._plain_text(path.get("takeawayHtml")),
            },
            "reference_year": meta.get("year"),
            "observation_title": action.get("observationTitle") or "这次重点观察",
            "observations": [str(item) for item in action.get("observationItems", [])],
            "steps": [
                {"time": item.get("time", ""), "title": item.get("title", ""), "text": item.get("text", "")}
                for item in action.get("timeline", [])
            ],
            "course_check_title": action.get("courseCheckTitle") or "还需要补充的信息",
            "course_check_items": [str(item) for item in action.get("courseCheckItems", [])],
            "course_check_note": action.get("courseCheckNote") or "",
            "data_boundary": cls._plain_text(report_json.get("footer")),
        }

    @classmethod
    def _list_preview(cls, report_json: dict) -> dict:
        meta = report_json.get("meta") or {}
        glance = report_json.get("glance") or {}
        action = report_json.get("action") or {}
        conclusion = report_json.get("conclusion") or {}
        kpis = glance.get("kpis") or []
        outcomes = report_json.get("outcomes") or []
        primary_outcome = next((item for item in outcomes if item.get("title") == "正常发挥"), outcomes[0] if outcomes else {})
        observations = [str(item) for item in action.get("observationItems", [])]
        return {
            "target": meta.get("targetLabel") or "尚未设置目标高中",
            "verdict": cls._plain_text(conclusion.get("verdictHtml") or glance.get("verdictHtml")),
            "scope": primary_outcome.get("scope") or (kpis[0].get("value") if kpis else "学校范围仍需观察"),
            "rank": primary_outcome.get("rank") or (kpis[2].get("value") if len(kpis) > 2 else "位置仍需观察"),
            "target_relation": primary_outcome.get("target") or (observations[1] if len(observations) > 1 else "目标关系仍需观察"),
            "next_step": (action.get("timeline") or [{}])[0].get("title", "查看详情"),
        }

    @staticmethod
    def _display_number(value: object) -> str:
        if not isinstance(value, (int, float)):
            return "待补充"
        return f"{value:g}"

    @staticmethod
    def _plain_text(value: object) -> str:
        if not isinstance(value, str):
            return ""
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", value)).strip()

    def _build_input(self, context: ReportContext) -> dict:
        subjects = self._subjects(context.exam)
        exams = [self._exam_row(item, context.exam.id) for item in sorted(context.exams, key=lambda item: item.exam_date) if item.exam_date <= context.exam.exam_date]
        class_size = self._rank_size(context.exams)
        target = context.profile.target_school or "尚未设置目标高中"
        position = self._position_text(context.forecast)
        current_scenario = context.forecast.current_snapshot
        reasonable_scenario = context.forecast.reasonable_projection
        inclusive_total = self._inclusive_total(context.exam)
        score_note = "" if sum(item["finalScore"] for item in subjects if item.get("table", True)) == inclusive_total else "科目分数未完整录入，总分以本次确认记录为准。"
        rank_note = (
            f"本次年级第 {context.exam.grade_rank}/{context.exam.grade_size} 名。"
            if context.exam.grade_rank and context.exam.grade_size else "下次可补全年级排名和年级人数。"
        )
        return {
            "meta": {
                "year": context.forecast.reference_year,
                "eyebrow": "中考升学位置分析",
                "title": f"{context.exam.name}升学分析报告",
                "description": "围绕目标高中，持续记录成绩与位置变化。",
                "studentLabel": "孩子",
                "admissionLabel": context.profile.junior_school or "初中信息待补充",
                "targetLabel": target,
                "reportedTotal": inclusive_total,
                "totalNote": score_note,
                "outputTitle": f"nextpath-{context.exam.id}",
                "scoreLabel": "本次总分",
            },
            "outcomes": [
                {
                    "title": "按现在的成绩看" if item is current_scenario else "按中考预估看",
                    "score": f"{inclusive_total:g} 分" if item is current_scenario else self._scenario_total(item),
                    "rank": f"预估全区排名：约第 {item.estimated_rank_range[0]:,}–{item.estimated_rank_range[1]:,} 名" if item.estimated_rank_range != (0, 0) else "位置仍需观察",
                    "scope": item.school_scope or "学校范围仍需观察",
                    "target": "",
                    "groups": [{"key":key,"label":label,"schools":item.school_tiers.get(key,[])} for key,label in (("match","稳"),("reach","冲"),("safe","保"))],
                }
                for item in (context.forecast.current_snapshot,context.forecast.reasonable_projection) if item
            ],
            "structured_result": context.forecast.model_dump(mode='json'),
            "change_summary": context.change_summary,
            "validation": {"allowTotalMismatch": True, "totalTolerance": 0.01},
            "glance": {
                "verdictHtml": f"<strong>{context.forecast.tier}</strong><br>目标：{target}",
                "kpis": [
                    {"label": "当前水平", "value": f"{inclusive_total:g}", "note": "本次实考分数", "tone": "blue"},
                    {"label": "合理预测", "value": self._scenario_total(reasonable_scenario), "note": "预计中考总分", "tone": "teal"},
                    {"label": "预测位置", "value": self._rank_value(context.forecast), "note": "预估全区排名", "tone": "teal"},
                    {"label": "目标差距", "value": self._gap_value(context.forecast), "note": target, "tone": "green"},
                ],
                "conditions": [
                    {"label": "已记录考试", "text": f"已保存 {len(exams)} 次成绩。", "tone": "good"},
                    {"label": "下一步", "text": "下一次成绩保存后将更新预测。", "tone": "good"},
                ],
            },
            "subjects": subjects,
            "data": {
                "classSize": class_size,
                "sectionTitle": "历次模考成绩与位置变化",
                "sectionLead": "持续记录每次成绩和排名，观察变化。",
                "exams": exams,
                "auxiliaryNote": score_note or None,
                "rankNarrativeHtml": rank_note,
                "inferenceHtml": "每一次成绩都会形成独立记录，方便比较变化。",
                "takeawayHtml": "持续记录成绩，预测会随最新情况更新。",
            },
            "conclusion": {
                "title": "当前升学分析",
                "verdictHtml": f"<strong>{context.forecast.tier}</strong><br>目标：{target}",
                "cards": [
                    {"title": "当前现状", "text": self._scenario_total(current_scenario), "tone": "blue", "icon": "1"},
                    {"title": "合理预测", "text": self._scenario_total(reasonable_scenario), "tone": "amber", "icon": "2"},
                    {"title": "目标差距", "text": self._gap_value(context.forecast), "tone": "green", "icon": "3"},
                ],
                "takeawayHtml": "下一次成绩保存后，预测将自动更新。",
            },
            "school": {
                "title": "目标高中",
                "lead": "围绕目标持续观察当前位置和差距。",
                "entrance": {
                    "cityLine": None, "cityLabel": "", "schoolLine": None, "schoolLabel": "",
                    "studentScore": inclusive_total, "studentLabel": "本次成绩",
                    "cityGapLabel": "", "schoolGapLabel": "", "note": "",
                },
                "environmentTitle": "孩子当前信息",
                "environmentHtml": f"<strong>目标：</strong>{target}<br><strong>初中：</strong>{context.profile.junior_school or '待补充'}",
                "evidence": [],
                "interpretationTitle": "当前关注",
                "interpretationHtml": f"合理预测下，目标差距为 {self._gap_value(context.forecast)}。",
                "takeawayHtml": "下一次成绩后继续关注差距变化。",
            },
            "path": {
                "title": "后续模考观察路径",
                "milestones": [
                    {"time": "本次", "goalHtml": position, "tone": "now"},
                    {"time": "下一次模考", "goalHtml": "补全<strong>年级排名与年级人数</strong>，观察位置变化。", "tone": "next"},
                    {"time": "志愿阶段", "goalHtml": "根据孩子成绩和目标，确定志愿组合。", "tone": "mid"},
                ],
                "scenarios": [
                    {"title": "位置前移", "text": "目标高中可进入更积极的观察范围。", "tone": "good"},
                    {"title": "位置波动", "text": "关注下一次成绩带来的变化。", "tone": "watch"},
                    {"title": "继续记录", "text": "保存成绩和年级排名。", "tone": "monitor"},
                ],
                "takeawayHtml": "每次新成绩都会形成新的快照，便于比较而不覆盖历史结论。",
            },
            "action": {
                "title": "下一阶段行动",
                "timeline": [
                    {"time": "现在", "title": "确认成绩记录", "text": "核对本次总分、年级排名和年级人数。"},
                    {"time": "下次考试前", "title": "聚焦科目结构", "text": "补录科目成绩，观察持续失分的学科。"},
                    {"time": "下一次考试后", "title": "更新预测", "text": "保存最新成绩，查看目标差距变化。"},
                ],
                "observationTitle": "这次重点观察",
                "observationItems": [f"目标：{target}", f"目标差距：{self._gap_value(context.forecast)}", rank_note],
                "courseCheckTitle": "家长需要保存的信息",
                "courseCheckItems": ["学校通知的成绩截图", "年级排名与年级人数"],
                "courseCheckNote": "成绩保存后可直接查看更新结果。",
                "takeawayHtml": "建议每次考试当天完成录入，保证分析基于完整、可核对的信息。",
            },
            "decisions": {
                "title": "家长决策原则",
                "cards": [
                    {"title": "看目标", "text": "目标高中是所有分析的参照。", "icon": "1"},
                    {"title": "看差距", "text": "关注当前现状和合理预测下的差距。", "icon": "2"},
                    {"title": "持续记录", "text": "每次成绩都会带来新的预测。", "icon": "3"},
                ],
                "finalVerdictHtml": "围绕目标，持续记录成绩，及时查看变化。",
            },
            "sources": [],
            "footer": "NextPath · 升学分析。",
        }

    @staticmethod
    def _subjects(exam: Exam) -> list[dict]:
        rows = []
        for key, name, full_mark in SUBJECTS:
            score = exam.scores.get(key)
            if isinstance(score, (int, float)) and 0 <= score <= full_mark:
                rows.append({
                    "key": key, "name": name, "max": full_mark, "finalScore": score,
                    "countInTotal": True, "tone": "mid", "role": "持续观察",
                    "action": "连续记录后再分析该科对总分位置的影响。",
                })
        while len(rows) < 3:
            index = len(rows) + 1
            rows.append({
                "key": f"pending_{index}", "name": "科目成绩待补充", "max": 1, "finalScore": 0,
                "countInTotal": False, "tone": "mid", "role": "", "action": "", "table": False, "profile": False,
            })
        return rows

    @staticmethod
    def _inclusive_total(exam: Exam) -> float:
        if exam.score_includes_pe:
            return exam.total_score
        return exam.total_score + (exam.physical_score if exam.physical_score is not None else 60)

    @staticmethod
    def _exam_row(exam: Exam, final_id: str) -> dict:
        valid_scores = {}
        max_by_key = {key: full_mark for key, _, full_mark in SUBJECTS}
        for key, score in exam.scores.items():
            if key in max_by_key and isinstance(score, (int, float)) and 0 <= score <= max_by_key[key]:
                valid_scores[key] = score
        return {
            "label": exam.name,
            "display": f"{exam.exam_date.year}.{exam.exam_date.month:02d} {exam.name}",
            "scores": valid_scores,
            "total_score": StudentReportService._inclusive_total(exam),
            "rank": exam.grade_rank if exam.grade_rank and exam.grade_size else None,
            "final": exam.id == final_id,
        }

    @staticmethod
    def _rank_size(exams: list[Exam]) -> int:
        sizes = [exam.grade_size for exam in exams if exam.grade_size]
        return max(sizes) if sizes else 1

    @staticmethod
    def _rank_value(forecast: Forecast) -> str:
        scenario = forecast.reasonable_projection
        if scenario and scenario.estimated_rank_range != (0, 0):
            return f"第 {scenario.estimated_rank_range[0]:,}–{scenario.estimated_rank_range[1]:,} 名"
        return "待补数据"

    @staticmethod
    def _scenario_total(scenario) -> str:
        if not scenario or not scenario.total_range or scenario.total_full_mark is None:
            return "待计算"
        low, high = scenario.total_range
        value = f"{low:g}" if low == high else f"{low:g}–{high:g}"
        return f"{value}/{scenario.total_full_mark:g}"

    @staticmethod
    def _gap_value(forecast: Forecast) -> str:
        comparison = forecast.target_comparison
        if comparison:
            gap = comparison.projected_gap_rank_range
            if not gap:
                return comparison.risk
            if gap[1] <= 0:
                return "已进入目标边界"
            if gap[0] <= 0:
                return "处于目标边界"
            from app.services.prediction import BaselinePredictionEngine
            return BaselinePredictionEngine._gap_relation(gap)
        if forecast.candidate_count_confidence == 'rank_coordinate_only':
            return f"预估相差约 {forecast.target_rank_gap:,} 名" if forecast.target_rank_gap is not None else "目标关系仍需观察"
        if forecast.target_percentile_gap is not None:
            return f"{forecast.target_percentile_gap:.1f} 个百分点"
        if forecast.target_rank_gap is not None:
            return f"{forecast.target_rank_gap:,} 名"
        if forecast.target_gap is not None:
            return f"{forecast.target_gap:g} 分"
        return "待设目标"

    @staticmethod
    def _position_text(forecast: Forecast) -> str:
        if forecast.candidate_count_confidence == 'rank_coordinate_only':
            return forecast.position_note or "结合已录入成绩和往年中考情况预估全区排名，后续随模考成绩和招生信息更新。"
        if forecast.current_percentile is not None and forecast.estimated_percentile_range:
            lower, upper = forecast.estimated_percentile_range
            return f"当前预估处于全区前 {forecast.current_percentile:.1f}%，区间前 {lower:.1f}%–{upper:.1f}%。"
        return "信息还不足以形成稳定的位置分析，下次补全年级排名和年级人数。"

    @staticmethod
    def _render_html(report_json: dict) -> str:
        if not REPORT_BUILDER.exists():
            raise RuntimeError("报告模板未安装")
        with tempfile.TemporaryDirectory(prefix="nextpath-report-") as directory:
            input_path = Path(directory) / "input.json"
            output_path = Path(directory) / "report.html"
            input_path.write_text(json.dumps(report_json, ensure_ascii=False), encoding="utf-8")
            result = subprocess.run(
                ["node", str(REPORT_BUILDER), str(input_path), str(output_path)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            if result.returncode:
                raise RuntimeError(f"报告生成失败：{result.stderr or result.stdout}")
            return output_path.read_text(encoding="utf-8")
