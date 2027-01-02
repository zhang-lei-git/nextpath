import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.models import AnalysisRun, Exam, StudentProfile, StudentReport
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
    junior_position: dict | None = None


class StudentReportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = ReportRepository(session)

    async def publish(self, context: ReportContext, *, commit: bool = True) -> StudentReportRead:
        report_json = self._build_input(context)
        record = await self.repository.latest_exam_report(context.profile.id, context.exam.id)
        if record and record.analysis_run_id == context.analysis_run_id:
            return StudentReportRead.model_validate(record)
        if record:
            previous_run = await self.session.get(AnalysisRun, record.analysis_run_id) if record.analysis_run_id else None
            current_run = await self.session.get(AnalysisRun, context.analysis_run_id) if context.analysis_run_id else None
            if previous_run and current_run:
                reference_changed = (previous_run.input_snapshot.get('reference_release_ids') != current_run.input_snapshot.get('reference_release_ids')
                                     or previous_run.input_snapshot.get('junior_position') != current_run.input_snapshot.get('junior_position'))
                model_changed = (previous_run.model_versions != current_run.model_versions
                                 or previous_run.input_snapshot.get('calibration_sample_ids') != current_run.input_snapshot.get('calibration_sample_ids'))
                if (reference_changed or model_changed) and self._visible_result(previous_run.result) != self._visible_result(current_run.result):
                    reason = '招生资料和估算方法有更新' if reference_changed and model_changed else '招生资料有更新' if reference_changed else '估算方法有更新'
                    report_json['report_update'] = f'{reason}，这次的升学报告已更新。'
                    previous_schools = (previous_run.result.get('forecast') or {}).get('reasonable_projection') or {}
                    previous_safe = (previous_schools.get('school_candidates') or previous_schools.get('school_tiers') or {}).get('safe', [])
                    new_scenario = context.forecast.reasonable_projection
                    new_safe = (new_scenario.school_candidates or new_scenario.school_tiers).get('safe', []) if new_scenario else []
                    same_forecast_contract = previous_run.model_versions.get('algorithm') == current_run.model_versions.get('algorithm')
                    if same_forecast_contract and len(new_safe) < len(previous_safe):
                        report_json['parent_analysis']['school_note'] += f' {reason}，同一场成绩的保档从 {len(previous_safe)} 所变为 {len(new_safe)} 所。'
                        report_json['parent_analysis']['actions'] = [
                            {'title':'优先核查保档学校',
                             'text':'家长先核对仍在名单里的学校是否符合招生范围、通勤和费用要求；如果合适的选择太少，再查找其他备选。'},
                            *[action for action in report_json['parent_analysis']['actions'] if action.get('kind') == 'subject'],
                        ][:2]
                        report_json['parent_analysis']['headline'] = '本次优先核查保档学校。'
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
        if commit:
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

    @staticmethod
    def _visible_result(result: dict) -> tuple:
        forecast = result.get('forecast') or {}
        scenarios = [forecast.get(key) or {} for key in ('current_snapshot', 'reasonable_projection')]
        return (forecast.get('target_comparison'), *(
            (scenario.get('total_range'), scenario.get('estimated_rank_range'), scenario.get('school_tiers'), scenario.get('school_candidates'))
            for scenario in scenarios
        ))

    @classmethod
    def legacy_parent_analysis(cls, report: StudentReport, headline: str) -> dict:
        stored = report.report_json
        rows = (stored.get('data') or {}).get('exams') or []
        current = next((row for row in reversed(rows) if row.get('final')), None)
        subjects = [
            dict(name=name, score=(current.get('scores') or {})[key], full_mark=full_mark, trend='本次成绩', change=None)
            for key, name, full_mark in SUBJECTS[:-1] if current and key in (current.get('scores') or {})
        ]
        return dict(headline=headline, history=[dict(row, id=index) for index, row in enumerate(rows)], subjects=subjects,
                    subject_note='' if subjects else '目前没有可用于分析的分科成绩。', actions=[])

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
        content = self._native_content(report.report_json)
        if report.report_type == 'exam':
            latest = await self.repository.latest_exam_report(profile_id, report.exam_id)
            content['is_latest_revision'] = bool(latest and latest.id == report.id)
        return StudentReportDetail(
            id=report.id,
            exam_id=report.exam_id,
            title=report.title,
            status=report.status,
            report_type=report.report_type,
            period_key=report.period_key,
            created_at=report.created_at,
            content=content,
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
                "position_available": item.get("position_available"),
                "safety_anchor_eligible": item.get("safety_anchor_eligible"),
                "safety_guardrail_warning": item.get("safety_guardrail_warning"),
                "school_guardrails": item.get("school_guardrails") or {},
                "safety_intercepted_schools": item.get("safety_intercepted_schools") or [],
                "fallback_safe_schools": item.get("fallback_safe_schools") or [],
                "excluded_unverified_schools": item.get("excluded_unverified_schools") or [],
            }
            for item in (report_json.get("outcomes") or [])
        ]
        confidence_guardrails = report_json.get("confidence_guardrails")
        target_guardrail = (confidence_guardrails or {}).get("target_guardrail")
        guardrail_warnings: list[str] = []
        for candidate_warn in [
            *((confidence_guardrails or {}).get("warnings") or []),
            (confidence_guardrails or {}).get("safety_guardrail_warning"),
            (target_guardrail or {}).get("safety_guardrail_warning"),
            (report_json.get("parent_analysis") or {}).get("safety_guardrail_warning"),
        ]:
            if candidate_warn and candidate_warn not in guardrail_warnings:
                guardrail_warnings.append(candidate_warn)
        return {
            "title": meta.get("title") or "升学分析报告",
            "parent_analysis": report_json.get("parent_analysis"),
            "confidence_guardrails": confidence_guardrails,
            "target_guardrail": target_guardrail,
            "guardrail_warnings": guardrail_warnings,
            "safety_guardrail_warning": guardrail_warnings[0] if guardrail_warnings else None,
            "revisions": report_json.get("revisions") or [],
            "change_summary": report_json.get('change_summary'),
            "projection_basis": (report_json.get("structured_result") or {}).get("projection_basis"),
            "junior_tier_code": (report_json.get("structured_result") or {}).get("junior_tier_code"),
            "has_distinct_views": bool((report_json.get("structured_result") or {}).get("has_distinct_views", False)),
            "description": meta.get("description") or "围绕目标，持续记录成绩变化。",
            "target": meta.get("targetLabel") or "尚未设置目标高中",
            "target_location": report_json.get("target_location"),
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
        parent_analysis = self._parent_analysis(context)
        merged_school_guardrails: dict = {}
        merged_intercepted: list[dict] = []
        seen_intercepted: set[str] = set()
        merged_fallback_safe: list[dict] = []
        seen_fallback_safe: set[str] = set()
        merged_excluded: list[dict] = []
        seen_excluded: set[str] = set()
        for scenario in (current_scenario, reasonable_scenario):
            if not scenario:
                continue
            if scenario.school_guardrails:
                merged_school_guardrails.update(scenario.school_guardrails)
            for item in scenario.safety_intercepted_schools or []:
                school_key = item.get("school")
                if school_key and school_key not in seen_intercepted:
                    seen_intercepted.add(school_key)
                    merged_intercepted.append(item)
            for item in scenario.fallback_safe_schools or []:
                school_key = item.get("school")
                if school_key and school_key not in seen_fallback_safe:
                    seen_fallback_safe.add(school_key)
                    merged_fallback_safe.append(item)
            for item in scenario.excluded_unverified_schools or []:
                school_key = item.get("school")
                if school_key and school_key not in seen_excluded:
                    seen_excluded.add(school_key)
                    merged_excluded.append(item)
        target_comp = context.forecast.target_comparison
        target_guardrail = (
            {
                "school": target_comp.school,
                "confidence_grade": target_comp.confidence_grade,
                "confidence_label": target_comp.confidence_label,
                "display_value_mode": target_comp.display_value_mode,
                "display_score_text": target_comp.display_score_text,
                "display_interval": target_comp.display_interval,
                "display_point_estimate": target_comp.display_point_estimate,
                "caliber_tags": target_comp.caliber_tags,
                "safety_anchor_eligible": target_comp.safety_anchor_eligible,
                "safety_guardrail_warning": target_comp.safety_guardrail_warning,
                "evidence_disclosure": target_comp.evidence_disclosure,
            }
            if target_comp
            else None
        )
        all_warnings: list[str] = []
        for warn in [
            *((context.forecast.confidence_guardrail_summary or {}).get("warnings") or []),
            context.forecast.safety_guardrail_warning,
            (target_guardrail or {}).get("safety_guardrail_warning"),
        ]:
            if warn and warn not in all_warnings:
                all_warnings.append(warn)
        confidence_guardrails = {
            "safety_guardrail_warning": context.forecast.safety_guardrail_warning,
            "warnings": all_warnings,
            "summary": context.forecast.confidence_guardrail_summary,
            "target_guardrail": target_guardrail,
            "school_guardrails": merged_school_guardrails,
            "safety_intercepted_schools": merged_intercepted,
            "fallback_safe_schools": merged_fallback_safe,
            "excluded_unverified_schools": merged_excluded,
        }
        return {
            "parent_analysis": parent_analysis,
            "confidence_guardrails": confidence_guardrails,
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
                    "rank": self._scenario_rank_note(item, context.forecast.reference_year),
                    "position_available": item.position_available,
                    "scope": item.school_scope or "学校范围仍需观察",
                    "target": self._scenario_target(item is current_scenario, context.forecast),
                    "groups": [{"key":key,"label":label,"schools":item.school_tiers.get(key,[])} for key,label in (("reach","冲"),("match","稳"),("safe","保"))],
                    "safety_anchor_eligible": item.safety_anchor_eligible,
                    "safety_guardrail_warning": item.safety_guardrail_warning,
                    "school_guardrails": item.school_guardrails,
                    "safety_intercepted_schools": item.safety_intercepted_schools,
                    "fallback_safe_schools": item.fallback_safe_schools,
                    "excluded_unverified_schools": item.excluded_unverified_schools,
                }
                for item in (context.forecast.current_snapshot,context.forecast.reasonable_projection) if item
            ],
            "structured_result": context.forecast.model_dump(mode='json'),
            "target_location": ({'name': context.profile.target_school, 'region': context.profile.admission_region,
                                 'year': context.profile.cohort_year}
                                if context.profile.target_school and context.forecast.target_comparison
                                and not context.forecast.target_comparison.school_rank_range else None),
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
                "rankNarrativeHtml": parent_analysis['local_note'] or rank_note,
                "inferenceHtml": parent_analysis['position_trend'] or "目前可比考试较少。",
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
                "takeawayHtml": parent_analysis['headline'],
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
                "timeline": [{"time": "这周", "title":item['title'], "text":item['text']} for item in parent_analysis['actions']],
                "observationTitle": "这次重点观察",
                "observationItems": [f"目标：{target}", f"目标差距：{self._gap_value(context.forecast)}", rank_note],
                "courseCheckTitle": "家长需要保存的信息",
                "courseCheckItems": [],
                "courseCheckNote": "",
                "takeawayHtml": parent_analysis['subject_note'],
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

    @classmethod
    def _parent_analysis(cls, context: ReportContext) -> dict:
        exam = context.exam
        prior = sorted(
            (row for row in context.exams if row.id != exam.id
             and (row.exam_date, row.created_at) < (exam.exam_date, exam.created_at)
             and row.comparison_mode == exam.comparison_mode == "standard"
             and row.total_full_mark == exam.total_full_mark and exam.total_full_mark),
            key=lambda row: (row.exam_date, row.created_at),
        )[-2:]
        subjects = []
        for key, name, full_mark in SUBJECTS[:-1]:
            score = exam.scores.get(key)
            if not isinstance(score, (int, float)) or not 0 <= score <= full_mark:
                continue
            history = [row.scores.get(key) for row in prior]
            values = [*history, score]
            valid = lambda value: isinstance(value, (int, float)) and 0 <= value <= full_mark
            change = round(score - history[-1], 1) if history and valid(history[-1]) else None
            trend = "可比成绩还少"
            if change is not None:
                trend = "本次回落" if change <= -full_mark * .05 else "本次上升" if change >= full_mark * .05 else "变化较小"
                if len(history) == 2 and valid(history[0]) and change <= -full_mark * .05 and history[0] - history[1] >= full_mark * .05:
                    trend = "连续回落"
                if len(history) == 2 and valid(history[0]) and change >= full_mark * .05 and history[1] - history[0] >= full_mark * .05:
                    trend = "连续上升"
            subjects.append(dict(name=name, score=score, full_mark=full_mark, trend=trend, change=change,
                                 series=' → '.join(f'{value:g}' if valid(value) else '—' for value in values)))
        change_summary = context.change_summary or {}
        position_note, local_note = cls._position_trend(exam, prior, context.junior_position)
        falling = sorted((row for row in subjects if row['trend'] == '连续回落'),
                         key=lambda row: row['change'] / row['full_mark'])
        subject_action = None
        subject_note = ''
        if falling:
            name = falling[0]['name']
            subject_note = f'{name}近三场得分为 {falling[0]["series"]}，连续回落。'
            if (change_summary.get('total_delta') or 0) > 0:
                subject_note += '本次总分上升，掩盖了这科的回落。'
            subject_action = dict(kind='subject', title=f'这周和{name}老师核实变化',
                                  text='家长问老师近几次日常测验和课堂表现是否也有回落，再确认家里是否需要配合。')
        elif any(row['trend'] == '本次回落' for row in subjects):
            subject_note = '部分科目本次回落。先看下一次可比考试和日常测验是否同向。'
        elif any(row['trend'] == '连续上升' for row in subjects):
            names = '、'.join(row['name'] for row in subjects if row['trend'] == '连续上升')
            subject_note = f'{names}近三场连续上升，可以继续观察改善是否保持。'
        if not subjects:
            subject_note = '目前没有可用于分析的分科成绩。'
        latest_changes = [row for row in subjects if row['change'] is not None]
        if len(latest_changes) == len(SUBJECTS) - 1:
            positive = sorted((row for row in latest_changes if row['change'] > 0), key=lambda row: -row['change'])
            if positive:
                additions = '、'.join(f'{row["name"]}多 {row["change"]:g} 分' for row in positive[:2])
                subject_note += f'与最近一场可比考试相比，分科增量主要来自{additions}。'
        target = context.forecast.target_comparison
        projection = context.forecast.reasonable_projection
        alternatives = (projection.school_candidates or projection.school_tiers) if projection and projection.position_available else {}
        safe_count = len(alternatives.get('safe', []))
        prior_safe_count = change_summary.get('previous_safe_count')
        school_note = ''
        school_action = None
        if projection and projection.position_available:
            school_note = f'按中考预估，有 {len(alternatives.get("match", []))} 所稳档、{safe_count} 所保档。'
            if safe_count == 0 and projection.fallback_safe_schools:
                school_note += f'另有 {len(projection.fallback_safe_schools)} 所参考备选（建议核实当年招生要求）。'
            if prior_safe_count is not None and prior_safe_count != safe_count:
                school_note += f'按同一套资料估算，上次有 {prior_safe_count} 所保档。'
            if safe_count < 2 and (target and target.risk in ('仍有差距', '边界冲刺') or prior_safe_count and prior_safe_count > safe_count):
                school_action = dict(kind='school', title='家长先补查保档学校',
                                     text='先核对招生范围、通勤、住宿和费用。把适合进一步考察的学校单独记下来，留到志愿准备时使用。')
        actions = [action for action in (school_action, subject_action) if action]
        if not actions:
            actions = [dict(title='先维持现有备考安排',
                            text='目前的成绩和位置证据还不足以改变安排。家长可留意学校接下来的常规测验，等出现持续变化再决定是否找老师核实。')]
        previous_gap = change_summary.get('previous_target_gap')
        target_note = ''
        if target and target.projected_gap_rank_range and previous_gap:
            old, new = previous_gap[0], target.projected_gap_rank_range[0]
            if old > 0 and new > 0:
                target_note = f'按同一套资料估算，离目标最近的差距从 {old:,} 名变为 {new:,} 名。'
            elif change_summary.get('previous_target_relation') and change_summary['previous_target_relation'] != target.projected_relation:
                target_note = f'按同一套资料估算，上次的判断是「{change_summary["previous_target_relation"]}」。'
        previous_position = change_summary.get('previous_position_range')
        current = context.forecast.current_snapshot
        if current and current.position_available and previous_position:
            low, high = previous_position
            now_low, now_high = current.estimated_rank_range
            interpretation = '两次范围有重叠，前移或后移仍需更多证据。' if low <= now_high and now_low <= high else (
                '本次估算区间整体前移。' if now_high < low else '本次估算区间整体后移。')
            position_note += f' 按同一套资料估算，城六区位次由 {low:,}–{high:,} 名变为 {now_low:,}–{now_high:,} 名。{interpretation}'
        return {
            'subjects': subjects, 'actions': actions,
            'history': [{**cls._exam_row(row, exam.id), 'id':row.id, 'grade_size':row.grade_size,
                         'score_rate':round(cls._inclusive_total(row) / row.total_full_mark * 100, 1) if row.total_full_mark else None}
                        for row in [*prior, exam]],
            'subject_note': subject_note, 'position_trend': position_note, 'local_note': local_note,
            'school_note': school_note, 'target_note': target_note,
            'headline': (
                f'本次最值得关注的是{falling[0]["name"]}连续回落。' if falling and not school_action
                else '本次优先补查保档学校。' if school_action
                else local_note if local_note and not context.junior_position
                else context.admission_report.headline
            ),
            'position_note': context.forecast.position_note,
            'target': target.model_dump(mode='json') if target else None,
            'safety_guardrail_warning': context.forecast.safety_guardrail_warning,
            'projection_basis': context.forecast.projection_basis,
            'junior_tier_code': context.forecast.junior_tier_code,
            'has_distinct_views': context.forecast.has_distinct_views,
        }

    @classmethod
    def _position_trend(cls, exam, prior, junior_position):
        rows = [*prior, exam]
        totals = [cls._inclusive_total(row) for row in rows]
        score = ''
        if prior:
            score = '近几次可比总分为 ' + ' → '.join(f'{value:g}' for value in totals) + ' 分。'
        local = ''
        if exam.grade_rank and exam.grade_size:
            ranks = [row.grade_rank / row.grade_size * 100 for row in rows
                     if row.grade_rank and row.grade_size and row.participant_scope in (None, '', '年级')
                     and abs(row.grade_size - exam.grade_size) / exam.grade_size <= .05]
            if exam.participant_scope in (None, '', '年级') and len(ranks) == len(rows) and len(ranks) > 1:
                trend = '相对位置变化较小' if max(ranks) - min(ranks) <= 1 else (
                    '最近两场连续前移' if len(ranks) >= 3 and all(a - b > 1 for a, b in zip(ranks, ranks[1:])) else
                    '最近两场连续后移' if len(ranks) >= 3 and all(b - a > 1 for a, b in zip(ranks, ranks[1:])) else '有波动')
                local = '可比年级排名 ' + ' → '.join(f'前 {value:.1f}%' for value in ranks) + f'，{trend}。'
                if trend == '相对位置变化较小' and totals[-1] != totals[-2]:
                    local += '卷面分有变化，目前可以维持对校内位置的判断。'
        if junior_position:
            start, end = junior_position['rank_range']
            rank = str(start) if start == end else f'{start}–{end}'
            local = f'结合该届初中年级和班型资料，本次校内位置约第 {rank} / {junior_position["grade_size"]} 名。'
        elif not local and exam.class_rank:
            local = f'本次班级第 {exam.class_rank} 名。缺少可比年级位置，先看考试分数变化。'
        return score, local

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
            return round(exam.total_score, 2)
        return round(exam.total_score + (exam.physical_score if exam.physical_score is not None else 60), 2)

    @staticmethod
    def _exam_row(exam: Exam, final_id: str) -> dict:
        valid_scores = {}
        max_by_key = {key: full_mark for key, _, full_mark in SUBJECTS}
        for key, score in exam.scores.items():
            if key in max_by_key and isinstance(score, (int, float)) and 0 <= score <= max_by_key[key]:
                valid_scores[key] = score
        return {
            "label": exam.name,
            "exam_date": exam.exam_date.isoformat(),
            "full_mark": exam.total_full_mark,
            "display": f"{exam.exam_date.year}.{exam.exam_date.month:02d} {exam.name}",
            "scores": valid_scores,
            "total_score": StudentReportService._inclusive_total(exam),
            "rank": exam.grade_rank if exam.grade_rank and exam.grade_size else None,
            "class_rank": exam.class_rank,
            "final": exam.id == final_id,
        }

    @staticmethod
    def _rank_size(exams: list[Exam]) -> int:
        sizes = [exam.grade_size for exam in exams if exam.grade_size]
        return max(sizes) if sizes else 1

    @staticmethod
    def _scenario_target(current: bool, forecast: Forecast) -> str:
        target = forecast.target_comparison
        if not target:
            return ''
        relation = target.current_relation if current else target.projected_relation
        return relation or '目标校暂无可比的录取位置。'

    @staticmethod
    def _scenario_rank_note(scenario, reference_year: int) -> str:
        low, high = scenario.estimated_rank_range
        if not scenario.position_available or (low, high) == (0, 0):
            return "区域位次资料不足，暂无法判断冲稳保。"
        reference = f"参照 {reference_year} 年历史资料，" if reference_year else ""
        return f"{reference}估算全区约第 {low:,}–{high:,} 名。"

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
