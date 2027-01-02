import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.tokens import issue_token, verify_token
from app.domain.models import AnalysisRun, Exam, StudentProfile, StudentReport
from app.domain.schemas import AdmissionReport, Forecast, StudentReportDetail, StudentReportRead
from app.repositories.report_repository import ReportRepository
from app.services.commuter_zone import resolve_commuter_zone
from app.services.published_reference_data import PublishedReferenceData


SUBJECTS = (
    ("chinese", "语文", 120),
    ("math", "数学", 120),
    ("english", "英语", 120),
    ("physics", "物理", 80),
    ("politics", "道法", 80),
    ("history", "历史", 60),
    ("pe", "体育", 60),
)
CULTURAL_SUBJECTS = SUBJECTS[:-1]
REPORTING_ROOT = Path(__file__).resolve().parents[1] / "reporting"
REPORT_BUILDER = REPORTING_ROOT / "skill_scripts" / "build-report.js"


def _round_to_hundred(value: int | float | None) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return int(round(num / 100.0) * 100)


def _format_approx_rank(value: int | float | None) -> str:
    rounded = _round_to_hundred(value)
    if rounded is None or rounded <= 0:
        return ""
    return f"约 {max(100, rounded):,} 名"


def _format_approx_rank_range(rank_range: tuple[int, int] | list[int] | None) -> str:
    if not rank_range or len(rank_range) != 2:
        return ""
    raw_lo, raw_hi = rank_range
    if not raw_lo or not raw_hi or raw_lo <= 0 or raw_hi <= 0:
        return ""
    lo = max(100, _round_to_hundred(min(raw_lo, raw_hi)) or 100)
    hi = max(lo, _round_to_hundred(max(raw_lo, raw_hi)) or lo)
    return f"约 {lo:,} 名" if lo == hi else f"约 {lo:,}–{hi:,} 名"


def _format_pct_pill(pct_range: tuple[float, float] | list[float] | None) -> str:
    if not pct_range or len(pct_range) != 2:
        return ""
    lo = max(1, int(round(min(float(pct_range[0]), float(pct_range[1])))))
    hi = max(lo, int(round(max(float(pct_range[0]), float(pct_range[1])))))
    return f"全区前 {lo}%" if lo == hi else f"全区前 {lo}%–{hi}%"


def _format_rounded_score_value(source: dict | None, *, is_c_grade: bool = False) -> str:
    if not source:
        return ""
    interval = source.get("display_interval")
    if isinstance(interval, (list, tuple)) and len(interval) == 2:
        try:
            a, b = float(interval[0]), float(interval[1])
        except (TypeError, ValueError):
            a = b = -1.0
        if a > 0 and b > 0:
            lo, hi = min(a, b), max(a, b)
            lo_r, hi_r = int(round(lo)), int(round(hi))
            if is_c_grade:
                if lo_r == hi_r:
                    return f"{max(0, lo_r - 1)}–{hi_r + 1} 分"
                return f"{lo_r}–{hi_r} 分"
            return f"{lo_r} 分" if lo_r == hi_r else f"{lo_r}–{hi_r} 分"
    point = source.get("display_point_estimate")
    if not is_c_grade and isinstance(point, (int, float)) and not isinstance(point, bool) and point > 0:
        return f"{int(round(float(point)))} 分"
    raw_text = source.get("display_score_text")
    if isinstance(raw_text, str) and raw_text.strip():
        clean = re.sub(r"（[^）]*）", "", raw_text).strip()
        m_range = re.match(r"^(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\s*分$", clean)
        if m_range:
            lo = min(float(m_range.group(1)), float(m_range.group(2)))
            hi = max(float(m_range.group(1)), float(m_range.group(2)))
            lo_r, hi_r = int(round(lo)), int(round(hi))
            if is_c_grade:
                if lo_r == hi_r:
                    return f"{max(0, lo_r - 1)}–{hi_r + 1} 分"
                return f"{lo_r}–{hi_r} 分"
            return f"{lo_r} 分" if lo_r == hi_r else f"{lo_r}–{hi_r} 分"
        m_single = re.match(r"^(\d+(?:\.\d+)?)\s*分$", clean)
        if m_single and not is_c_grade:
            return f"{int(round(float(m_single.group(1))))} 分"
        return clean
    ref_score = source.get("reference_score")
    if not is_c_grade and isinstance(ref_score, (int, float)) and not isinstance(ref_score, bool) and ref_score > 0:
        return f"{int(round(float(ref_score)))} 分"
    return ""


def _class_type_label(profile: StudentProfile, forecast: Forecast | None = None) -> str:
    std = getattr(profile, "class_type_standard", None)
    if std not in ("创新", "重点", "平行") and forecast and forecast.position_channels:
        std = (forecast.position_channels.get("junior_tier_prior") or {}).get("class_type_applied")
    if std in ("创新", "重点", "平行"):
        return f"{std}班"
    return ""


def _sanitize_copy(text: str | None) -> str:
    if not isinstance(text, str) or not text:
        return ""
    replacements = (
        ("多源区间参考校准事实", "多源公开录取参考"),
        ("多源交叉验证校准事实", "多源公开录取参考"),
        ("官方发布校准事实", "官方公开录取参考"),
        ("已校准事实", "公开录取参考"),
        ("校准事实", "公开录取参考"),
        ("较好发挥可以争取", "偏冲 · 接近参考线"),
        ("处于目标边界", "偏冲 · 接近参考线"),
        ("按现在的成绩看", "仅看卷面分"),
        ("按中考预估看", "综合预估"),
    )
    out = text
    for old, new in replacements:
        out = out.replace(old, new)
    return out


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
    exam_rank_history: dict[str, dict] | None = None


class StudentReportService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = ReportRepository(session)

    async def _load_exam_rank_history(self, context: ReportContext) -> dict[str, dict]:
        if context.exam_rank_history is not None:
            return dict(context.exam_rank_history)
        rank_map: dict[str, dict] = {}
        exam_ids = [item.id for item in context.exams if item.id != context.exam.id and item.exam_date <= context.exam.exam_date]
        if exam_ids:
            runs = list(
                await self.session.scalars(
                    select(AnalysisRun)
                    .where(AnalysisRun.exam_id.in_(exam_ids), AnalysisRun.status == "completed")
                    .order_by(AnalysisRun.created_at.desc(), AnalysisRun.id.desc())
                )
            )
            for run in runs:
                if run.exam_id in rank_map:
                    continue
                fc = (run.result or {}).get("forecast") or {}
                rank_map[run.exam_id] = self._extract_rank_snapshot_from_dict(fc)
        rank_map[context.exam.id] = self._extract_rank_snapshot_from_forecast(context.forecast)
        return rank_map

    @staticmethod
    def _extract_rank_snapshot_from_dict(fc: dict) -> dict:
        cur = (fc.get("current_snapshot") or {}).get("estimated_rank_range")
        proj = (fc.get("reasonable_projection") or {}).get("estimated_rank_range")
        cur_range = [int(cur[0]), int(cur[1])] if isinstance(cur, (list, tuple)) and len(cur) == 2 and cur[0] > 0 else None
        proj_range = [int(proj[0]), int(proj[1])] if isinstance(proj, (list, tuple)) and len(proj) == 2 and proj[0] > 0 else None
        cur_center = int(round((cur_range[0] + cur_range[1]) / 2)) if cur_range else None
        raw_center = fc.get("current_rank")
        if proj_range:
            if isinstance(raw_center, (int, float)) and proj_range[0] <= raw_center <= proj_range[1]:
                proj_center = int(round(raw_center))
            else:
                proj_center = int(round((proj_range[0] + proj_range[1]) / 2))
        else:
            proj_center = None
        return {
            "projected_rank_range": proj_range,
            "projected_rank_center": proj_center,
            "current_rank_range": cur_range,
            "current_rank_center": cur_center,
        }

    @staticmethod
    def _extract_rank_snapshot_from_forecast(forecast: Forecast) -> dict:
        cur = forecast.current_snapshot.estimated_rank_range if forecast.current_snapshot and forecast.current_snapshot.position_available else None
        proj = forecast.reasonable_projection.estimated_rank_range if forecast.reasonable_projection and forecast.reasonable_projection.position_available else None
        cur_range = [int(cur[0]), int(cur[1])] if cur and cur[0] > 0 else None
        proj_range = [int(proj[0]), int(proj[1])] if proj and proj[0] > 0 else None
        cur_center = int(round((cur_range[0] + cur_range[1]) / 2)) if cur_range else None
        if proj_range:
            if forecast.current_rank and proj_range[0] <= forecast.current_rank <= proj_range[1]:
                proj_center = int(forecast.current_rank)
            else:
                proj_center = int(round((proj_range[0] + proj_range[1]) / 2))
        else:
            proj_center = None
        return {
            "projected_rank_range": proj_range,
            "projected_rank_center": proj_center,
            "current_rank_range": cur_range,
            "current_rank_center": cur_center,
        }

    async def publish(self, context: ReportContext, *, commit: bool = True) -> StudentReportRead:
        rank_history = await self._load_exam_rank_history(context)
        enriched_context = ReportContext(
            profile=context.profile,
            exam=context.exam,
            exams=context.exams,
            forecast=context.forecast,
            admission_report=context.admission_report,
            reference_data=context.reference_data,
            analysis_run_id=context.analysis_run_id,
            change_summary=context.change_summary,
            junior_position=context.junior_position,
            exam_rank_history=rank_history,
        )
        report_json = self._build_input(enriched_context)
        record = await self.repository.latest_exam_report(context.profile.id, context.exam.id)
        if record and record.analysis_run_id == context.analysis_run_id:
            return StudentReportRead.model_validate(record)
        if record:
            previous_run = await self.session.get(AnalysisRun, record.analysis_run_id) if record.analysis_run_id else None
            current_run = await self.session.get(AnalysisRun, context.analysis_run_id) if context.analysis_run_id else None
            if previous_run and current_run:
                reference_changed = (
                    previous_run.input_snapshot.get("reference_release_ids") != current_run.input_snapshot.get("reference_release_ids")
                    or previous_run.input_snapshot.get("junior_position") != current_run.input_snapshot.get("junior_position")
                )
                model_changed = (
                    previous_run.model_versions != current_run.model_versions
                    or previous_run.input_snapshot.get("calibration_sample_ids") != current_run.input_snapshot.get("calibration_sample_ids")
                )
                if (reference_changed or model_changed) and self._visible_result(previous_run.result) != self._visible_result(current_run.result):
                    reason = "招生资料和估算方法有更新" if reference_changed and model_changed else "招生资料有更新" if reference_changed else "估算方法有更新"
                    report_json["report_update"] = f"{reason}，这次的升学报告已更新。"
                    previous_schools = (previous_run.result.get("forecast") or {}).get("reasonable_projection") or {}
                    previous_safe = (previous_schools.get("school_candidates") or previous_schools.get("school_tiers") or {}).get("safe", [])
                    new_scenario = context.forecast.reasonable_projection
                    new_safe = (new_scenario.school_candidates or new_scenario.school_tiers).get("safe", []) if new_scenario else []
                    same_forecast_contract = previous_run.model_versions.get("algorithm") == current_run.model_versions.get("algorithm")
                    if same_forecast_contract and len(new_safe) < len(previous_safe):
                        report_json["parent_analysis"]["school_note"] += f" {reason}，同一场成绩的保档从 {len(previous_safe)} 所变为 {len(new_safe)} 所。"
                        report_json["parent_analysis"]["actions"] = [
                            {
                                "title": "优先核查保档学校",
                                "text": "家长先核对仍在名单里的学校是否符合招生范围、通勤和费用要求；如果合适的选择太少，再查找其他备选。",
                            },
                            *[action for action in report_json["parent_analysis"]["actions"] if action.get("kind") == "subject"],
                        ][:3]
                        report_json["parent_analysis"]["headline"] = "本次优先核查保档学校。"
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
        forecast = result.get("forecast") or {}
        scenarios = [forecast.get(key) or {} for key in ("current_snapshot", "reasonable_projection")]
        return (
            forecast.get("target_comparison"),
            *(
                (scenario.get("total_range"), scenario.get("estimated_rank_range"), scenario.get("school_tiers"), scenario.get("school_candidates"))
                for scenario in scenarios
            ),
        )

    @classmethod
    def legacy_parent_analysis(cls, report: StudentReport, headline: str) -> dict:
        stored = report.report_json
        rows = (stored.get("data") or {}).get("exams") or []
        current = next((row for row in reversed(rows) if row.get("final")), None)
        subjects = [
            dict(name=name, key=key, score=(current.get("scores") or {})[key], full_mark=full_mark, trend="本次成绩", change=None)
            for key, name, full_mark in CULTURAL_SUBJECTS if current and key in (current.get("scores") or {})
        ]
        return dict(
            headline=headline,
            history=[dict(row, id=index) for index, row in enumerate(rows)],
            subjects=subjects,
            subject_note="" if subjects else "目前没有可用于分析的分科成绩。",
            actions=[],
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
        content = self._native_content(report.report_json)
        if report.report_type == "exam":
            latest = await self.repository.latest_exam_report(profile_id, report.exam_id)
            content["is_latest_revision"] = bool(latest and latest.id == report.id)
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
        parent_analysis = report_json.get("parent_analysis") or {}
        raw_subjects = report_json.get("subjects") or []
        extracted_pe_status = report_json.get("pe_status") or parent_analysis.get("pe_status")
        if extracted_pe_status is None:
            pe_entry = next(
                (
                    src for src in raw_subjects
                    if (src.get("key") == "pe" or src.get("name") == "体育")
                    and isinstance(src.get("finalScore"), (int, float))
                ),
                None,
            )
            if pe_entry is not None:
                pe_val = round(float(pe_entry["finalScore"]), 2)
                pe_max = int(round(float(pe_entry.get("max") or 60)))
                extracted_pe_status = {
                    "score": pe_val,
                    "full_mark": pe_max,
                    "is_full": pe_val >= pe_max,
                    "label": "满分基线，日常保持" if pe_val >= pe_max else "关注体测提分空间",
                }
        subjects_src = [
            src for src in raw_subjects
            if src.get("table", True)
            and src.get("profile", True)
            and src.get("key") != "pe"
            and src.get("name") != "体育"
            and isinstance(src.get("finalScore"), (int, float))
        ]
        subjects = []
        for src in subjects_src:
            rate = round(float(src["finalScore"]) / float(src["max"]) * 100) if src.get("max") else 0
            raw_role = src.get("role") or ""
            role = ("优势稳分" if rate >= 82 else "重点提分") if (not raw_role or raw_role == "持续观察") else raw_role
            raw_action = src.get("action") or ""
            if not raw_action or "连续记录后再" in raw_action:
                action_txt = f"得分率 {rate}%，结合薄弱题型持续巩固。"
            else:
                action_txt = _sanitize_copy(raw_action)
            subjects.append({
                "key": src.get("key", ""),
                "name": src.get("name", "科目"),
                "score": cls._display_number(src.get("finalScore")),
                "full_mark": cls._display_number(src.get("max")),
                "rate": rate,
                "role": role,
                "action": action_txt,
                "tone": src.get("tone", "high" if rate >= 82 else "mid"),
                "delta_text": src.get("deltaText") or "",
            })
        history = []
        for item in data.get("exams", []):
            scores = item.get("scores") or {}
            total = item.get("total_score", sum(value for value in scores.values() if isinstance(value, (int, float))))
            if item.get("rank"):
                rank_str = f"年级第 {item['rank']} 名"
            elif item.get("class_rank"):
                rank_str = f"班级第 {item['class_rank']} 名"
            else:
                rank_str = "排名待补充"
            history.append({
                "label": item.get("display") or item.get("label") or "一次考试",
                "short_label": item.get("label") or "一次考试",
                "exam_date": item.get("exam_date") or "",
                "total": cls._display_number(total),
                "total_num": total,
                "rank": rank_str,
                "class_rank": item.get("class_rank"),
                "grade_rank": item.get("rank"),
                "is_current": bool(item.get("final")),
            })
        school = report_json.get("school") or {}
        path = report_json.get("path") or {}
        decisions = report_json.get("decisions") or {}
        raw_outcomes = report_json.get("outcomes") or []
        outcomes = []
        for item in raw_outcomes:
            clean_title = _sanitize_copy(item.get("title", ""))
            if clean_title == "合理预测":
                clean_title = "综合预估"
            elif clean_title == "当前现状":
                clean_title = "仅看卷面分"
            key = item.get("key") or (
                "reasonable_projection" if clean_title == "综合预估"
                else "current_snapshot" if clean_title == "仅看卷面分"
                else ""
            )
            is_primary = bool(item.get("is_primary") or key == "reasonable_projection" or clean_title == "综合预估")
            outcomes.append({
                "key": key,
                "title": clean_title,
                "is_primary": is_primary,
                "score": item.get("score") or "待计算",
                "rank": item.get("rank") or "位置仍需观察",
                "pct_label": item.get("pct_label") or "",
                "scope": item.get("scope") or "学校范围仍需观察",
                "target": _sanitize_copy(item.get("target") or ""),
                "groups": item.get("groups") or [],
                "counts": item.get("counts") or {},
                "position_available": item.get("position_available"),
                "safety_anchor_eligible": item.get("safety_anchor_eligible"),
                "safety_guardrail_warning": item.get("safety_guardrail_warning"),
                "school_guardrails": item.get("school_guardrails") or {},
                "safety_intercepted_schools": item.get("safety_intercepted_schools") or [],
                "fallback_safe_schools": item.get("fallback_safe_schools") or [],
                "excluded_unverified_schools": item.get("excluded_unverified_schools") or [],
            })
        # Ensure 综合预估 always precedes 仅看卷面分 even for legacy stored reports (N1)
        if len(outcomes) >= 2:
            outcomes.sort(key=lambda o: 0 if (o.get("key") == "reasonable_projection" or o.get("title") == "综合预估") else 1)
            if any(o.get("is_primary") for o in outcomes):
                primary_seen = False
                for o in outcomes:
                    if o.get("is_primary") and not primary_seen:
                        primary_seen = True
                    else:
                        o["is_primary"] = False
        confidence_guardrails = report_json.get("confidence_guardrails")
        target_guardrail = (confidence_guardrails or {}).get("target_guardrail")
        guardrail_warnings: list[str] = []
        for candidate_warn in [
            *((confidence_guardrails or {}).get("warnings") or []),
            (confidence_guardrails or {}).get("safety_guardrail_warning"),
            (target_guardrail or {}).get("safety_guardrail_warning"),
            parent_analysis.get("safety_guardrail_warning"),
        ]:
            if candidate_warn and candidate_warn not in guardrail_warnings:
                guardrail_warnings.append(candidate_warn)
        return {
            "title": meta.get("title") or "升学分析报告",
            "exam_date": meta.get("examDate") or "",
            "exam_name": meta.get("examName") or "",
            "cohort_year": meta.get("cohortYear"),
            "student_summary": meta.get("studentSummary") or "",
            "parent_analysis": report_json.get("parent_analysis"),
            "pe_status": extracted_pe_status,
            "target_benchmark": report_json.get("target_benchmark") or parent_analysis.get("target_benchmark"),
            "lever_points": parent_analysis.get("lever_points") or [],
            "confidence_guardrails": confidence_guardrails,
            "target_guardrail": target_guardrail,
            "guardrail_warnings": guardrail_warnings,
            "safety_guardrail_warning": guardrail_warnings[0] if guardrail_warnings else None,
            "revisions": report_json.get("revisions") or [],
            "change_summary": report_json.get("change_summary"),
            "projection_basis": (report_json.get("structured_result") or {}).get("projection_basis"),
            "junior_tier_code": (report_json.get("structured_result") or {}).get("junior_tier_code"),
            "has_distinct_views": bool((report_json.get("structured_result") or {}).get("has_distinct_views", False)),
            "description": meta.get("description") or "围绕目标，持续记录成绩变化。",
            "target": meta.get("targetLabel") or "尚未设置目标高中",
            "target_location": report_json.get("target_location"),
            "junior_school": meta.get("admissionLabel") or "初中信息待补充",
            "reported_total": cls._display_number(meta.get("reportedTotal")),
            "verdict": _sanitize_copy(cls._plain_text(conclusion.get("verdictHtml") or glance.get("verdictHtml"))),
            "takeaway": _sanitize_copy(cls._plain_text(conclusion.get("takeawayHtml") or glance.get("verdictHtml"))),
            "preview": cls._list_preview(report_json),
            "kpis": [
                {
                    "label": {"当前水平": "实考卷面分", "合理预测": "综合预估分值", "预测位置": "综合预估全区位次"}.get(
                        item.get("label", ""), _sanitize_copy(item.get("label", ""))
                    ),
                    "value": _sanitize_copy(str(item.get("value", "待计算"))),
                    "note": _sanitize_copy(item.get("note", "")),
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
            "subjects": subjects,
            "history": history,
            "outcomes": outcomes,
            "school": {
                "title": school.get("title") or "目标高中对标",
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
        primary_outcome = (
            next((item for item in outcomes if item.get("key") == "reasonable_projection" or item.get("title") == "综合预估"), None)
            or next((item for item in outcomes if item.get("is_primary")), None)
            or next((item for item in outcomes if item.get("title") == "正常发挥"), None)
            or (outcomes[0] if outcomes else {})
        )
        observations = [str(item) for item in action.get("observationItems", [])]
        return {
            "target": meta.get("targetLabel") or "尚未设置目标高中",
            "verdict": cls._plain_text(conclusion.get("verdictHtml") or glance.get("verdictHtml")),
            "scope": primary_outcome.get("scope") or (kpis[0].get("value") if kpis else "学校范围仍需观察"),
            "rank": primary_outcome.get("rank") or (kpis[0].get("value") if kpis else "位置仍需观察"),
            "target_relation": _sanitize_copy(primary_outcome.get("target") or (observations[1] if len(observations) > 1 else "目标关系仍需观察")),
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

    @classmethod
    def _resolve_target_benchmark(cls, context: ReportContext) -> dict | None:
        target_comp = context.forecast.target_comparison
        school_name = (target_comp.school if target_comp else None) or context.profile.target_school
        if not school_name:
            return None
        ref_year = (target_comp.reference_year if target_comp else None) or context.forecast.reference_year or 2026
        hide_score = bool(
            target_comp
            and (target_comp.confidence_grade == "D_low_lead" or target_comp.display_value_mode == "hidden_unverified")
        )
        is_c_grade = bool(
            target_comp
            and (target_comp.confidence_grade == "C_medium" or target_comp.display_value_mode == "interval_only")
        )
        target_dict = target_comp.model_dump(mode="json") if target_comp else {}
        ref_score_text = "" if hide_score else (_format_rounded_score_value(target_dict, is_c_grade=is_c_grade) or "暂缺分数参考")
        ref_score_mid: float | None = None
        if not hide_score:
            if target_comp and target_comp.reference_score:
                ref_score_mid = round(float(target_comp.reference_score), 1)
            elif target_comp and target_comp.display_interval and len(target_comp.display_interval) == 2:
                ref_score_mid = round((float(target_comp.display_interval[0]) + float(target_comp.display_interval[1])) / 2.0, 1)

        ref_rank: int | None = None
        if not hide_score and target_comp:
            if target_comp.reference_rank and target_comp.reference_rank > 0:
                ref_rank = int(target_comp.reference_rank)
            elif target_comp.school_rank_range and target_comp.school_rank_range[0] > 0:
                ref_rank = int(round((target_comp.school_rank_range[0] + target_comp.school_rank_range[1]) / 2.0))
        has_reference = bool(not hide_score and (ref_score_mid is not None or ref_rank is not None))
        if not has_reference:
            hide_score = True
            ref_score_text = ""
            ref_score_mid = None
            ref_rank = None
        ref_rank_approx = _round_to_hundred(ref_rank) if ref_rank else None
        ref_rank_text = _format_approx_rank(ref_rank) if ref_rank else ("暂缺参考位次" if has_reference else "")

        # Resolve zone & nature from guardrails or commuter_zone helper
        guardrail_entry: dict = {}
        for sc in (context.forecast.reasonable_projection, context.forecast.current_snapshot):
            if sc and sc.school_guardrails and school_name in sc.school_guardrails:
                guardrail_entry = sc.school_guardrails[school_name] or {}
                break
        commuter_zone = (
            guardrail_entry.get("commuter_zone")
            or (target_comp.school_district if target_comp else None)
            or guardrail_entry.get("district")
            or (resolve_commuter_zone(school_name) if context.profile.admission_region in ("西安", "西安城六区") else "")
            or ""
        )
        school_nature = (
            guardrail_entry.get("school_nature")
            or (target_comp.school_nature if target_comp else None)
            or guardrail_entry.get("ownership")
            or ""
        )

        # Objective historical plan rows (strictly factual, no 2026->2027 extrapolation)
        plan_history: list[dict] = []
        plan_2026: int | None = None
        if context.reference_data and context.reference_data.school_references:
            by_year: dict[int, dict] = {}
            for ref in context.reference_data.school_references:
                if ref.name != school_name:
                    continue
                if ref.admission_type and ref.admission_type != "统招":
                    continue
                yr = ref.reference_year
                if yr not in by_year:
                    by_year[yr] = {
                        "year": yr,
                        "full_mark": 640 if yr >= 2026 else 820,
                        "plan": ref.plan,
                        "score_text": ref_score_text if yr == ref_year and ref_score_text else (f"{int(round(ref.score))} 分" if ref.score else "—"),
                        "rank_text": _format_approx_rank(ref.rank) if ref.rank else (ref_rank_text if yr == ref_year else "—"),
                    }
                    if ref.previous_year_plan and (yr - 1) not in by_year:
                        by_year[yr - 1] = {
                            "year": yr - 1,
                            "full_mark": 640 if (yr - 1) >= 2026 else 820,
                            "plan": ref.previous_year_plan,
                            "score_text": "—",
                            "rank_text": "—",
                        }
                if yr == 2026 and ref.plan:
                    plan_2026 = int(ref.plan)
                elif yr == 2025 and ref.target_plan:
                    plan_2026 = int(ref.target_plan)
            for yr in sorted(by_year.keys(), reverse=True)[:3]:
                plan_history.append(by_year[yr])
        if not plan_history and not hide_score and ref_score_text != "暂缺分数参考":
            plan_history.append({
                "year": ref_year,
                "full_mark": 640 if ref_year >= 2026 else 820,
                "plan": plan_2026,
                "score_text": ref_score_text,
                "rank_text": ref_rank_text,
            })

        def _build_side(is_projected: bool) -> dict:
            if hide_score or not target_comp:
                return {
                    "chip": "暂缺公开参考",
                    "chip_tone": "gap",
                    "gap_label": "综合预估差距" if is_projected else "仅看卷面差距",
                    "score_gap_text": "暂缺对比",
                    "rank_gap_text": "暂缺近年公开参考",
                    "bridge_note": "暂缺近年公开分数参考，建议核实当年招生要求。",
                }
            score_gap = target_comp.projected_score_gap if is_projected else target_comp.current_score_gap
            rank_gap = target_comp.projected_rank_gap if is_projected else target_comp.current_rank_gap
            if rank_gap is None:
                legacy = target_comp.projected_gap_rank_range if is_projected else target_comp.current_gap_rank_range
                if legacy and len(legacy) == 2:
                    rank_gap = int(round((legacy[0] + legacy[1]) / 2.0))
            if score_gap is None and rank_gap is None:
                chip, tone = "暂缺对比数据", "gap"
            elif not is_projected and ((rank_gap is not None and rank_gap > 6000) or (score_gap is not None and score_gap >= 15)):
                chip, tone = "仍有差距", "gap"
            elif (score_gap is not None and score_gap <= -3) or (score_gap is None and rank_gap is not None and rank_gap <= -1500):
                chip, tone = "高于参考线", "safe"
            elif (score_gap is not None and score_gap <= 1) or (score_gap is None and rank_gap is not None and rank_gap <= 500):
                chip, tone = "已达参考区间", "match"
            elif (score_gap is not None and score_gap <= 10) or (rank_gap is not None and rank_gap <= 5000):
                chip, tone = "偏冲 · 接近参考线", "reach"
            else:
                chip, tone = "仍有差距", "gap"

            score_gap_text = "暂缺对比"
            rank_gap_text = ""
            if score_gap is not None:
                rg = int(round(float(score_gap)))
                if rg > 0:
                    score_gap_text = f"差约 {rg} 分"
                elif rg < 0:
                    score_gap_text = f"高约 {abs(rg)} 分"
                else:
                    score_gap_text = "基本持平"
                if rank_gap is not None:
                    r100 = _round_to_hundred(rank_gap) or 0
                    if r100 > 0:
                        rank_gap_text = f"中心位次差约 {r100:,} 名"
                    elif r100 < 0:
                        rank_gap_text = f"中心位次领先约 {abs(r100):,} 名"
                    else:
                        rank_gap_text = "中心位次基本持平"
            elif rank_gap is not None:
                r100 = _round_to_hundred(rank_gap) or 0
                if r100 > 0:
                    score_gap_text = f"差约 {r100:,} 名"
                elif r100 < 0:
                    score_gap_text = f"领先约 {abs(r100):,} 名"
                else:
                    score_gap_text = "基本持平"
                rank_gap_text = "按中心位次估算"

            cohort = context.profile.cohort_year or 2027
            cohort_suffix = f"{cohort} 届具体录取走势待当年招生计划公布后复核。"
            if is_projected:
                if tone == "reach":
                    aim_part = ""
                    if context.exam.class_rank and context.exam.class_rank > 5:
                        aim_rank = max(1, ((context.exam.class_rank - 1) // 5) * 5)
                        aim_part = f"，班排推进至前 {aim_rank} 名将切入稳妥带"
                    bridge_note = f"距 {ref_year} 参考线中心{score_gap_text}{aim_part}；{cohort_suffix}"
                elif tone in ("safe", "match"):
                    bridge_note = f"当前综合预估已达到 {ref_year} 参考区间，稳住日常复习节奏即可；{cohort_suffix}"
                else:
                    bridge_note = f"距 {ref_year} 参考线中心{score_gap_text}，建议同步关注稳保梯队并锁定薄弱学科提分；{cohort_suffix}"
            else:
                if rank_gap_text and score_gap is not None:
                    r100 = _round_to_hundred(abs(rank_gap)) if rank_gap is not None else None
                    r_part = f"（约 {r100:,} 名）" if r100 else ""
                    bridge_note = f"按卷面分直接对照，距 {ref_year} 参考线中心{score_gap_text}{r_part}；{cohort_suffix}"
                else:
                    bridge_note = f"按卷面分直接对照结果如上；{cohort_suffix}"

            return {
                "chip": chip,
                "chip_tone": tone,
                "gap_label": "综合预估差距" if is_projected else "仅看卷面差距",
                "score_gap_text": score_gap_text,
                "rank_gap_text": rank_gap_text,
                "score_gap": round(float(score_gap), 1) if score_gap is not None else None,
                "rank_gap": int(rank_gap) if rank_gap is not None else None,
                "bridge_note": bridge_note,
            }

        proj_sc = context.forecast.reasonable_projection
        cur_sc = context.forecast.current_snapshot
        proj_range = proj_sc.total_range if proj_sc and proj_sc.total_range else None
        cur_range = cur_sc.total_range if cur_sc and cur_sc.total_range else None
        proj_mid = int(round((proj_range[0] + proj_range[1]) / 2.0)) if proj_range else None
        cur_mid = int(round((cur_range[0] + cur_range[1]) / 2.0)) if cur_range else int(round(cls._inclusive_total(context.exam)))

        return {
            "school": school_name,
            "commuter_zone": commuter_zone,
            "school_nature": school_nature,
            "reference_year": ref_year,
            "has_reference": has_reference,
            "hide_score": hide_score,
            "reference_score_text": ref_score_text,
            "reference_score_mid": ref_score_mid,
            "reference_rank_approx": ref_rank_approx,
            "reference_rank_text": ref_rank_text,
            "plan_2026": plan_2026,
            "plan_history": plan_history,
            "projected": _build_side(True),
            "current": _build_side(False),
            "scale": {
                "projected_low": int(round(proj_range[0])) if proj_range else None,
                "projected_mid": proj_mid,
                "projected_high": int(round(proj_range[1])) if proj_range else None,
                "current_low": max(0, cur_mid - 10) if cur_mid else None,
                "current_mid": cur_mid,
                "current_high": cur_mid + 10 if cur_mid else None,
                "target_mid": int(round(ref_score_mid)) if (has_reference and ref_score_mid is not None and ref_score_mid > 0) else None,
            },
        }

    @classmethod
    def _build_outcome_groups(cls, scenario, target_school: str | None, ref_year: int, region: str) -> tuple[list[dict], dict]:
        candidates = scenario.school_candidates or scenario.school_tiers or {}
        guardrails = scenario.school_guardrails or {}
        fit_map = scenario.school_fit or {}
        fallback_safe_list = scenario.fallback_safe_schools or []
        fallback_safe_names = [
            entry if isinstance(entry, str) else entry.get("school")
            for entry in fallback_safe_list
            if (isinstance(entry, str) and entry) or (isinstance(entry, dict) and entry.get("school"))
        ]
        groups: list[dict] = []
        total_count = 0
        public_count = 0
        private_count = 0
        seen_names: set[str] = set()

        def _make_row(name: str, *, provisional: bool = False) -> dict | None:
            g = guardrails.get(name) or {}
            if g.get("confidence_grade") == "D_low_lead" or g.get("ranking_excluded") is True:
                return None
            is_c_grade = g.get("confidence_grade") == "C_medium" or g.get("display_value_mode") == "interval_only"
            zone = g.get("commuter_zone") or g.get("district") or (resolve_commuter_zone(name) if region in ("西安", "西安城六区") else "") or ""
            nature = g.get("school_nature") or g.get("ownership") or ""
            score_val = _format_rounded_score_value(g, is_c_grade=is_c_grade)
            ref_rank = g.get("reference_rank")
            if not ref_rank:
                fit_range = (fit_map.get(name) or {}).get("rank_range")
                if isinstance(fit_range, (list, tuple)) and len(fit_range) == 2 and fit_range[0] > 0:
                    ref_rank = int(round((fit_range[0] + fit_range[1]) / 2.0))
            rank_text = _format_approx_rank(ref_rank) if ref_rank else ""
            is_prov = bool(provisional or g.get("is_provisional_safety"))
            return {
                "name": name,
                "commuter_zone": zone,
                "school_nature": nature,
                "score_text": score_val,
                "rank_text": rank_text,
                "is_target": bool(target_school and name == target_school),
                "is_provisional_safety": is_prov,
                "provisional_tip": "建议多备一所分数更稳的学校" if is_prov else "",
            }

        counts_by_tier = {"reach": 0, "match": 0, "safe": 0}
        for key, label in (("reach", "冲"), ("match", "稳"), ("safe", "保")):
            raw_schools = list(candidates.get(key) or [])
            school_rows: list[dict] = []
            clean_names: list[str] = []
            for name in raw_schools:
                if not name or name in seen_names:
                    continue
                row = _make_row(name, provisional=False)
                if row is None:
                    continue
                seen_names.add(name)
                clean_names.append(name)
                school_rows.append(row)
                if row["school_nature"] == "民办":
                    private_count += 1
                elif row["school_nature"] == "公办":
                    public_count += 1
            provisional_rows: list[dict] = []
            if key == "safe" and not school_rows and fallback_safe_names:
                for name in fallback_safe_names:
                    if not name or name in seen_names:
                        continue
                    row = _make_row(name, provisional=True)
                    if row is None:
                        continue
                    seen_names.add(name)
                    provisional_rows.append(row)
            counts_by_tier[key] = len(clean_names)
            total_count += len(clean_names)
            groups.append({
                "key": key,
                "label": label,
                "count": len(clean_names),
                "schools": clean_names,
                "school_rows": school_rows,
                "provisional_rows": provisional_rows,
            })

        return groups, {
            "total": total_count,
            "reach": counts_by_tier["reach"],
            "match": counts_by_tier["match"],
            "safe": counts_by_tier["safe"],
            "public_count": public_count,
            "private_count": private_count,
        }

    def _build_input(self, context: ReportContext) -> dict:
        parent_analysis = self._parent_analysis(context)
        subjects = self._subjects(context.exam, parent_analysis.get("subjects") or [])
        exams = [
            self._exam_row(item, context.exam.id, (context.exam_rank_history or {}).get(item.id))
            for item in sorted(context.exams, key=lambda item: (item.exam_date, item.created_at))
            if item.exam_date <= context.exam.exam_date
        ]
        class_size = self._rank_size(context.exams)
        target = context.profile.target_school or "尚未设置目标高中"
        position = self._position_text(context.forecast)
        current_scenario = context.forecast.current_snapshot
        reasonable_scenario = context.forecast.reasonable_projection
        inclusive_total = self._inclusive_total(context.exam)
        culture_total = round(
            sum(
                float(context.exam.scores[key])
                for key, _, full_mark in CULTURAL_SUBJECTS
                if isinstance(context.exam.scores.get(key), (int, float)) and 0 <= context.exam.scores[key] <= full_mark
            ),
            2,
        )
        pe_status = parent_analysis.get("pe_status")
        target_benchmark = parent_analysis.get("target_benchmark")
        ref_year = context.forecast.reference_year or 2026
        class_label = _class_type_label(context.profile, context.forecast)
        prior_school = (
            (context.forecast.position_channels or {}).get("junior_tier_prior", {}).get("canonical_school")
            or context.profile.junior_school
            or "初中信息待补充"
        )
        local_pos_parts = [part for part in (class_label, f"年排第 {context.exam.grade_rank} 名" if context.exam.grade_rank else (f"班排第 {context.exam.class_rank} 名" if context.exam.class_rank else "")) if part]
        student_summary_parts = [f"{context.profile.cohort_year} 届", prior_school]
        if local_pos_parts:
            student_summary_parts[-1] = f"{prior_school}（{' · '.join(local_pos_parts)}）"
        student_summary = " · ".join(student_summary_parts)

        sum_table = sum(item["finalScore"] for item in subjects if item.get("table", True))
        score_note = "" if abs(sum_table - inclusive_total) <= 0.01 else "科目分数未完整录入，总分以本次确认记录为准。"
        rank_note = parent_analysis.get("local_note") or (
            f"本次年级第 {context.exam.grade_rank}/{context.exam.grade_size} 名。"
            if context.exam.grade_rank and context.exam.grade_size
            else f"本次班级第 {context.exam.class_rank} 名。"
            if context.exam.class_rank
            else "下次可补全年级排名或区统考名次。"
        )

        merged_school_guardrails: dict = {}
        merged_intercepted: list[dict] = []
        seen_intercepted: set[str] = set()
        merged_fallback_safe: list[dict] = []
        seen_fallback_safe: set[str] = set()
        merged_excluded: list[dict] = []
        seen_excluded: set[str] = set()
        for scenario in (reasonable_scenario, current_scenario):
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

        # Build outcomes: 综合预估 FIRST, 仅看卷面分 SECOND
        ordered_scenarios: list[tuple[str, str, object, bool]] = []
        if reasonable_scenario:
            ordered_scenarios.append(("reasonable_projection", "综合预估", reasonable_scenario, True))
        if current_scenario:
            ordered_scenarios.append(("current_snapshot", "仅看卷面分", current_scenario, not bool(reasonable_scenario)))

        outcomes_payload = []
        for key, title, scenario, is_primary in ordered_scenarios:
            is_cur = key == "current_snapshot"
            groups, counts = self._build_outcome_groups(
                scenario, context.profile.target_school, ref_year, context.profile.admission_region
            )
            side_key = "current" if is_cur else "projected"
            side_bench = (target_benchmark or {}).get(side_key) if target_benchmark else None
            if side_bench:
                target_str = (
                    f"{side_bench['chip']} · {side_bench['score_gap_text']}"
                    + (f"（{side_bench['rank_gap_text']}）" if side_bench.get("rank_gap_text") else "")
                )
            else:
                target_str = self._scenario_target(is_cur, context.forecast)
            outcomes_payload.append({
                "key": key,
                "title": title,
                "is_primary": is_primary,
                "score": f"{inclusive_total:g} 分" if is_cur else self._scenario_total_int(scenario, ref_year),
                "rank": self._scenario_rank_note(scenario, ref_year),
                "pct_label": _format_pct_pill(scenario.estimated_percentile_range) if scenario.position_available else "",
                "position_available": scenario.position_available,
                "scope": scenario.school_scope or "学校范围仍需观察",
                "target": target_str,
                "groups": groups,
                "counts": counts,
                "safety_anchor_eligible": scenario.safety_anchor_eligible,
                "safety_guardrail_warning": scenario.safety_guardrail_warning,
                "school_guardrails": scenario.school_guardrails,
                "safety_intercepted_schools": scenario.safety_intercepted_schools,
                "fallback_safe_schools": scenario.fallback_safe_schools,
                "excluded_unverified_schools": scenario.excluded_unverified_schools,
            })

        primary_sc = reasonable_scenario or current_scenario
        primary_rank_text = _format_approx_rank_range(primary_sc.estimated_rank_range) if primary_sc and primary_sc.position_available else "待补数据"
        primary_pct_text = _format_pct_pill(primary_sc.estimated_percentile_range) if primary_sc and primary_sc.position_available else ""
        primary_center_rank = (
            _format_approx_rank(context.forecast.current_rank)
            if context.forecast.current_rank
            else (_format_approx_rank(round(sum(primary_sc.estimated_rank_range) / 2.0)) if primary_sc and primary_sc.position_available and primary_sc.estimated_rank_range[0] > 0 else "")
        )
        proj_score_display = self._scenario_total_int(reasonable_scenario, ref_year) if reasonable_scenario else f"{inclusive_total:g} 分"
        proj_center_score = (
            int(round((reasonable_scenario.total_range[0] + reasonable_scenario.total_range[1]) / 2.0))
            if reasonable_scenario and reasonable_scenario.total_range
            else int(round(inclusive_total))
        )
        gap_summary_val = self._gap_value(context.forecast, target_benchmark)
        target_ref_sub = (
            f"{ref_year} 参考 {target_benchmark['reference_score_text']} · {target_benchmark['reference_rank_text']}"
            if target_benchmark and not target_benchmark.get("hide_score")
            else target
        )

        # Environment HTML with class type and class rank (P2-3)
        env_parts = [f"<strong>目标高中：</strong>{target}", f"<strong>所在初中：</strong>{prior_school}"]
        if local_pos_parts:
            env_parts.append(f"<strong>校内位置：</strong>{' · '.join(local_pos_parts)}")

        entrance_school_line = (
            target_benchmark["reference_score_mid"]
            if target_benchmark and not target_benchmark.get("hide_score")
            else None
        )

        return {
            "parent_analysis": parent_analysis,
            "pe_status": pe_status,
            "target_benchmark": target_benchmark,
            "confidence_guardrails": confidence_guardrails,
            "meta": {
                "year": ref_year,
                "cohortYear": context.profile.cohort_year,
                "examDate": context.exam.exam_date.isoformat(),
                "examName": context.exam.name,
                "eyebrow": "西安中考升学诊断简报（分享版）",
                "title": f"{context.exam.name}升学分析报告",
                "description": f"{student_summary} · 实考卷面 {inclusive_total:g} / {int(round(context.exam.total_full_mark or 640))} 分",
                "studentLabel": "已隐藏姓名",
                "studentSummary": student_summary,
                "admissionLabel": prior_school,
                "targetLabel": target,
                "reportedTotal": inclusive_total,
                "cultureTotal": culture_total,
                "fullMark": context.exam.total_full_mark or 640,
                "totalNote": score_note,
                "outputTitle": f"nextpath-{context.exam.id}",
                "scoreLabel": "实考总分",
            },
            "outcomes": outcomes_payload,
            "structured_result": context.forecast.model_dump(mode="json"),
            "target_location": (
                {"name": context.profile.target_school, "region": context.profile.admission_region, "year": context.profile.cohort_year}
                if context.profile.target_school and context.forecast.target_comparison and not context.forecast.target_comparison.school_rank_range
                else None
            ),
            "change_summary": context.change_summary,
            "validation": {"allowTotalMismatch": True, "totalTolerance": 0.01},
            "glance": {
                "verdictHtml": f"<strong>综合预估全区 {primary_rank_text}</strong> · 目标：{target}",
                "kpis": [
                    {
                        "label": "综合预估全区位次",
                        "value": primary_rank_text,
                        "note": " · ".join(part for part in (primary_pct_text, f"中心{primary_center_rank}" if primary_center_rank else "") if part) or "城六区位次参考",
                        "tone": "teal",
                    },
                    {
                        "label": f"对应 {ref_year} 中考分值",
                        "value": proj_score_display,
                        "note": f"中心约 {proj_center_score} 分 · 实考 {inclusive_total:g} 分",
                        "tone": "blue",
                    },
                    {
                        "label": f"目标校 · {target}",
                        "value": gap_summary_val,
                        "note": target_ref_sub,
                        "tone": "green",
                    },
                ],
                "conditions": [
                    {"label": "已记录考试", "text": f"已保存 {len(exams)} 次成绩。", "tone": "good"},
                    {"label": "下一步", "text": "下一次成绩保存后将更新预估。", "tone": "good"},
                ],
            },
            "subjects": subjects,
            "data": {
                "classSize": class_size,
                "sectionTitle": "历次成绩与位次走势",
                "sectionLead": parent_analysis.get("trend_summary") or "持续记录每次成绩和排名，观察变化。",
                "exams": exams,
                "auxiliaryNote": score_note or None,
                "rankNarrativeHtml": rank_note,
                "inferenceHtml": parent_analysis.get("position_trend") or "目前可比考试较少。",
                "takeawayHtml": parent_analysis.get("trend_summary") or "持续记录成绩，预估会随最新情况更新。",
            },
            "conclusion": {
                "title": "核心结论总览",
                "verdictHtml": f"<strong>{context.forecast.tier}</strong><br>目标：{target}",
                "cards": [
                    {"title": "综合预估", "text": f"{proj_score_display} · {primary_rank_text}", "tone": "teal", "icon": "1"},
                    {
                        "title": "仅看卷面分",
                        "text": f"实考 {inclusive_total:g} 分 · {_format_approx_rank_range(current_scenario.estimated_rank_range) if current_scenario and current_scenario.position_available else '待补数据'}",
                        "tone": "blue",
                        "icon": "2",
                    },
                    {"title": "目标差距", "text": gap_summary_val, "tone": "green", "icon": "3"},
                ],
                "takeawayHtml": parent_analysis["headline"],
            },
            "school": {
                "title": "目标高中对标",
                "lead": "对照往年统招参考与双视角差距，看清冲线路径。",
                "entrance": {
                    "cityLine": None,
                    "cityLabel": "",
                    "schoolLine": entrance_school_line,
                    "schoolLabel": f"{ref_year} 统招参考" if entrance_school_line else "",
                    "studentScore": proj_center_score if reasonable_scenario and reasonable_scenario.total_range else inclusive_total,
                    "studentLabel": "综合预估中心" if reasonable_scenario and reasonable_scenario.total_range else "实考成绩",
                    "cityGapLabel": "",
                    "schoolGapLabel": gap_summary_val if target_benchmark else "",
                    "note": (target_benchmark["projected"]["bridge_note"] if target_benchmark else ""),
                },
                "environmentTitle": "学生档案概要",
                "environmentHtml": "<br>".join(env_parts),
                "evidence": [],
                "interpretationTitle": "综合预估对标",
                "interpretationHtml": (
                    target_benchmark["projected"]["bridge_note"]
                    if target_benchmark
                    else f"综合预估下，目标差距为 {gap_summary_val}。"
                ),
                "takeawayHtml": "持续跟进学科短板与校内位置变化。",
            },
            "path": {
                "title": "后续模考观察路径",
                "milestones": [
                    {"time": "本次", "goalHtml": position, "tone": "now"},
                    {"time": "下一次模考", "goalHtml": "结合学科提分重点与校内名次，观察区间上移。", "tone": "next"},
                    {"time": "志愿阶段", "goalHtml": "待当年招生计划公布后，结合冲稳保梯度敲定志愿。", "tone": "mid"},
                ],
                "scenarios": [
                    {"title": "位置前移", "text": "目标高中可切入更稳妥的参考范围。", "tone": "good"},
                    {"title": "位置波动", "text": "关注试卷难度与失分学科，区分波动原因。", "tone": "watch"},
                    {"title": "继续记录", "text": "持续保存模考与区统考名次。", "tone": "monitor"},
                ],
                "takeawayHtml": "每次新成绩都会形成新的快照，便于比较而不覆盖历史结论。",
            },
            "action": {
                "title": "下阶段备考与志愿行动清单",
                "timeline": [{"time": f"行动 {idx + 1}", "title": item["title"], "text": item["text"]} for idx, item in enumerate(parent_analysis["actions"])],
                "observationTitle": "这次重点观察",
                "observationItems": [f"目标：{target}", f"综合预估差距：{gap_summary_val}", rank_note],
                "courseCheckTitle": "家长需要保存的信息",
                "courseCheckItems": [],
                "courseCheckNote": "",
                "takeawayHtml": parent_analysis["subject_note"],
            },
            "decisions": {
                "title": "家长决策原则",
                "cards": [
                    {"title": "看目标", "text": "以目标高中历年参考位次为基准，持续跟踪量化差距。", "icon": "1"},
                    {"title": "看双视角", "text": "综合预估看升学定位，仅看卷面分看分数底线。", "icon": "2"},
                    {"title": "持续记录", "text": "每次模考与区统考录入后都会自动收窄区间。", "icon": "3"},
                ],
                "finalVerdictHtml": "围绕目标，持续记录成绩与名次变化。",
            },
            "sources": [],
            "footer": "NextPath · 西安中考升学规划 ｜ 分享版 · 已隐藏姓名 · 分数与位次仅供参考。",
        }

    @classmethod
    def _parent_analysis(cls, context: ReportContext) -> dict:
        exam = context.exam
        # Full comparable history (up to recent 10 standard exams with same full mark, covering all 6+ exams)
        prior_all = sorted(
            (
                row for row in context.exams
                if row.id != exam.id
                and (row.exam_date, row.created_at) < (exam.exam_date, exam.created_at)
                and row.comparison_mode == exam.comparison_mode == "standard"
                and row.total_full_mark == exam.total_full_mark and exam.total_full_mark
            ),
            key=lambda row: (row.exam_date, row.created_at),
        )[-9:]
        recent_prior = prior_all[-2:]

        # Separate PE baseline status (P2-2)
        pe_raw = exam.scores.get("pe")
        pe_score = pe_raw if isinstance(pe_raw, (int, float)) and 0 <= pe_raw <= 60 else (
            exam.physical_score if isinstance(exam.physical_score, (int, float)) and 0 <= exam.physical_score <= 60 else None
        )
        pe_status = (
            {
                "score": round(float(pe_score), 2),
                "full_mark": 60,
                "is_full": float(pe_score) >= 60.0,
                "label": "满分基线，日常保持" if float(pe_score) >= 60.0 else "关注体测提分空间",
            }
            if pe_score is not None
            else None
        )

        # Cultural 6-subject deep diagnosis (P2-2)
        subjects = []
        for key, name, full_mark in CULTURAL_SUBJECTS:
            score = exam.scores.get(key)
            if not isinstance(score, (int, float)) or not 0 <= score <= full_mark:
                continue
            valid = lambda value, fm=full_mark: isinstance(value, (int, float)) and 0 <= value <= fm
            recent_hist = [row.scores.get(key) for row in recent_prior]
            all_hist = [row.scores.get(key) for row in prior_all]
            values = [*recent_hist, score]
            prev_valid = next((v for v in reversed(all_hist) if valid(v)), None)
            change = round(float(score) - float(prev_valid), 2) if prev_valid is not None else None
            trend = "可比成绩还少"
            if change is not None:
                trend = "本次回落" if change <= -full_mark * 0.05 else "本次上升" if change >= full_mark * 0.05 else "变化较小"
                if len(recent_hist) == 2 and valid(recent_hist[0]) and valid(recent_hist[1]):
                    if change <= -full_mark * 0.05 and float(recent_hist[0]) - float(recent_hist[1]) >= full_mark * 0.05:
                        trend = "连续回落"
                    elif float(score) > float(recent_hist[1]) > float(recent_hist[0]):
                        trend = "连续上升"
            rate = round(float(score) / float(full_mark) * 100.0, 1)
            lost = round(float(full_mark) - float(score), 2)

            if trend == "连续回落" or (change is not None and change <= -max(5.0, full_mark * 0.08)):
                role, role_key, tone = "波动预警", "watch", "risk"
            elif trend == "连续上升":
                role, role_key, tone = "连续上升", "strong", "high"
            elif rate >= 82.0:
                role, role_key, tone = "优势稳分", "strong", "high"
            else:
                role, role_key, tone = "重点提分", "lever", "mid"

            series_str = " → ".join(f"{value:g}" if valid(value) else "—" for value in values)
            if role_key == "watch":
                delta_text = f"较上次 {change:+g}" if change is not None else "关注波动"
                action_text = f"本场较上次变动 {change:+g} 分（失分 {lost:g} 分），优先复盘本场失分题型，查漏补缺避免继续失分。" if change is not None else f"当前失分 {lost:g} 分，建议复盘薄弱题型稳定发挥。"
            elif role == "连续上升":
                delta_text = "近3场连涨"
                action_text = f"近期得分连续上升（{series_str}），保持当前复习节奏并巩固中档题正确率。"
            elif role_key == "strong":
                delta_text = f"较上次 +{change:g}" if change is not None and change > 0 else "发挥平稳"
                action_text = f"得分率 {rate:.0f}% 处于优势区间，控制选填失误、守住压轴题得分率。"
            else:
                delta_text = f"失分 {lost:g} 分"
                action_text = f"当前失分 {lost:g} 分（得分率 {rate:.0f}%），属直接提分突破口，优先针对中高频失分板块专项训练。"

            subjects.append(dict(
                key=key,
                name=name,
                score=round(float(score), 2),
                full_mark=full_mark,
                rate=rate,
                lost=lost,
                trend=trend,
                change=change,
                role=role,
                role_key=role_key,
                tone=tone,
                delta_text=delta_text,
                action=action_text,
                series=series_str,
            ))

        # Sort cultural subjects by score rate descending (preserve high->low readability)
        subjects.sort(key=lambda row: (-row["rate"], -row["full_mark"]))

        # Build concise lever insights
        lever_points: list[str] = []
        watch_or_lever = [row for row in subjects if row["role_key"] in ("watch", "lever")]
        strong_subs = [row for row in subjects if row["role_key"] == "strong"]
        if watch_or_lever:
            # Prioritize largest lost points + biggest drop
            watch_sorted = sorted(watch_or_lever, key=lambda r: (0 if r["role_key"] == "watch" else 1, -r["lost"]))
            top_parts = []
            for row in watch_sorted[:2]:
                if row["role_key"] == "watch" and row["change"] is not None:
                    top_parts.append(f"{row['name']}（单场变动 {row['change']:+g} 分）")
                else:
                    top_parts.append(f"{row['name']}（失分 {row['lost']:g} 分）")
            lever_points.append(f"提分优先：{' + '.join(top_parts)}，针对薄弱题型拿回 6–8 分即可明显上移区间。")
        if strong_subs:
            strong_names = "、".join(row["name"] for row in strong_subs[:2])
            lever_points.append(f"稳分底盘：{strong_names}保持当前节奏，控制选填用时、守住压轴题得分率。")

        change_summary = context.change_summary or {}
        position_note, local_note, trend_summary = cls._position_trend(
            exam, prior_all, context.junior_position, context.profile, context.forecast
        )

        falling = sorted(
            (row for row in subjects if row["trend"] == "连续回落"),
            key=lambda row: (row["change"] or 0) / row["full_mark"],
        )
        subject_action = None
        subject_note = ""
        if falling:
            name = falling[0]["name"]
            subject_note = f"{name}近三场得分为 {falling[0]['series']}，连续回落。"
            if (change_summary.get("total_delta") or 0) > 0:
                subject_note += "本次总分上升，掩盖了这科的回落。"
            subject_action = dict(
                kind="subject",
                title=f"这周和{name}老师核实变化",
                text="家长问老师近几次日常测验和课堂表现是否也有回落，再确认家里是否需要配合。",
            )
        elif any(row["role_key"] == "watch" for row in subjects):
            watch_names = "、".join(row["name"] for row in subjects if row["role_key"] == "watch")
            subject_note = f"{watch_names}本场出现回落，优先复盘失分题型并观察下一次测验表现。"
        elif any(row["trend"] == "连续上升" for row in subjects):
            names = "、".join(row["name"] for row in subjects if row["trend"] == "连续上升")
            subject_note = f"{names}近三场连续上升，可以继续观察改善是否保持。"
        if not subjects:
            subject_note = "目前没有可用于分析的分科成绩。"
        latest_changes = [row for row in subjects if row["change"] is not None]
        if len(latest_changes) == len(CULTURAL_SUBJECTS):
            positive = sorted((row for row in latest_changes if row["change"] > 0), key=lambda row: -row["change"])
            if positive:
                additions = "、".join(f"{row['name']}多 {row['change']:g} 分" for row in positive[:2])
                subject_note += f"与最近一场可比考试相比，分科增量主要来自{additions}。"

        target = context.forecast.target_comparison
        projection = context.forecast.reasonable_projection
        target_benchmark = cls._resolve_target_benchmark(context)
        alternatives = (projection.school_candidates or projection.school_tiers) if projection and projection.position_available else {}
        safe_count = len(alternatives.get("safe", []))
        prior_safe_count = change_summary.get("previous_safe_count")
        school_note = ""
        school_action = None
        if projection and projection.position_available:
            school_note = f"综合预估下，有 {len(alternatives.get('match', []))} 所稳档、{safe_count} 所保档。"
            if safe_count == 0 and projection.fallback_safe_schools:
                school_note += f"另有 {len(projection.fallback_safe_schools)} 所备选保底（建议多备一所分数更稳的学校）。"
            if prior_safe_count is not None and prior_safe_count != safe_count:
                school_note += f"按同一套资料估算，上次有 {prior_safe_count} 所保档。"
            if safe_count < 2 and (target and target.risk in ("仍有差距", "边界冲刺") or (prior_safe_count and prior_safe_count > safe_count)):
                school_action = dict(
                    kind="school",
                    title="家长先补查保档学校",
                    text="先核对招生范围、通勤、住宿和费用。把适合进一步考察的学校单独记下来，留到志愿准备时使用。",
                )

        # Build 3 concrete actions for Chapter 6 (preserving priority of school_action / subject_action for existing tests!)
        actions: list[dict] = [action for action in (school_action, subject_action) if action]
        if not subject_action and watch_or_lever:
            culture_now = round(sum(row["score"] for row in subjects), 2)
            culture_goal = int(round((culture_now + 7) / 5.0) * 5)
            top_names = "、".join(row["name"] for row in watch_or_lever[:2])
            actions.append(dict(
                kind="subject",
                title="锁定 2 科提分重点",
                text=f"重点复盘{top_names}的失分板块，针对中档题专项突破，争取下次模考文化课上 {culture_goal}+ 分。",
            ))
        if target_benchmark and not target_benchmark.get("hide_score"):
            cohort = context.profile.cohort_year or 2027
            aim_text = ""
            if exam.class_rank and exam.class_rank > 5:
                aim_rank = max(1, ((exam.class_rank - 1) // 5) * 5)
                aim_text = f"，班排向前 {aim_rank} 名推进即可切入稳妥带"
            actions.append(dict(
                kind="target",
                title="盯住目标校冲刺线",
                text=f"{target_benchmark['school']} {target_benchmark['reference_year']} 参考 {target_benchmark['reference_score_text']}（{target_benchmark['reference_rank_text']}）{aim_text}；待 {cohort} 年招生计划公布后再复核当年名额变化。",
            ))
        if not exam.district_rank:
            actions.append(dict(
                kind="rank",
                title="区统考补录全区名次",
                text="下一次参加区/市统考后录入全区名次，可进一步收窄预估区间。",
            ))
        elif len(actions) < 3:
            actions.append(dict(
                kind="record",
                title="持续跟踪后续模考稳定性",
                text="继续记录后续常规模考成绩与位次变化，观察目标差距是否持续收窄。",
            ))
        actions = actions[:3]

        previous_gap = change_summary.get("previous_target_gap")
        target_note = ""
        if target and target.projected_gap_rank_range and previous_gap:
            old, new = previous_gap[0], target.projected_gap_rank_range[0]
            if old > 0 and new > 0:
                old_r, new_r = _round_to_hundred(old) or old, _round_to_hundred(new) or new
                target_note = f"按同一套资料估算，离目标最近的差距从约 {old_r:,} 名变为约 {new_r:,} 名。"
            elif change_summary.get("previous_target_relation") and change_summary["previous_target_relation"] != target.projected_relation:
                target_note = f"按同一套资料估算，上次的判断是「{_sanitize_copy(change_summary['previous_target_relation'])}」。"

        # Align historical position comparison with primary view (P0-4)
        previous_position = change_summary.get("previous_position_range")
        use_projected_primary = bool(context.forecast.has_distinct_views and projection and projection.position_available)
        primary_sc = projection if use_projected_primary else context.forecast.current_snapshot
        if primary_sc and primary_sc.position_available and previous_position and not use_projected_primary:
            low, high = previous_position
            now_low, now_high = primary_sc.estimated_rank_range
            interpretation = (
                "两次范围有重叠，前移或后移仍需更多证据。"
                if low <= now_high and now_low <= high
                else ("本次估算区间整体前移。" if now_high < low else "本次估算区间整体后移。")
            )
            position_note += f" 按卷面分同一套资料估算，城六区位次由 {_format_approx_rank_range((low, high))} 变为 {_format_approx_rank_range((now_low, now_high))}。{interpretation}"
        elif use_projected_primary and projection and projection.position_available:
            position_note += f" 综合预估城六区位次为 {_format_approx_rank_range(projection.estimated_rank_range)}。"

        rank_history = context.exam_rank_history or {}
        history_rows = []
        for row in [*prior_all, exam]:
            row_dict = cls._exam_row(row, exam.id, rank_history.get(row.id))
            history_rows.append({
                **row_dict,
                "id": row.id,
                "grade_size": row.grade_size,
                "score_rate": round(cls._inclusive_total(row) / row.total_full_mark * 100, 1) if row.total_full_mark else None,
            })

        # Determine headline cleanly without denying junior_school_tier_prior
        if falling and not school_action:
            headline = f"本次最值得关注的是{falling[0]['name']}连续回落。"
        elif school_action:
            headline = "本次优先补查保档学校。"
        elif context.forecast.projection_basis == "junior_school_tier_prior" and projection and projection.position_available:
            headline = f"综合预估全区 {_format_approx_rank_range(projection.estimated_rank_range)}" + (
                f" · {target_benchmark['school']}{target_benchmark['projected']['chip']}" if target_benchmark else ""
            )
        elif context.forecast.projection_basis == "district_rank" and exam.district_rank:
            headline = f"全区统考第 {exam.district_rank:,} 名 · {context.forecast.tier}"
        elif local_note and not context.junior_position:
            headline = local_note
        else:
            headline = _sanitize_copy(context.admission_report.headline)

        return {
            "subjects": subjects,
            "pe_status": pe_status,
            "lever_points": lever_points,
            "target_benchmark": target_benchmark,
            "actions": actions,
            "history": history_rows,
            "trend_summary": trend_summary,
            "subject_note": subject_note,
            "position_trend": position_note,
            "local_note": local_note,
            "school_note": school_note,
            "target_note": target_note,
            "headline": headline,
            "position_note": _sanitize_copy(context.forecast.position_note),
            "target": target.model_dump(mode="json") if target else None,
            "safety_guardrail_warning": context.forecast.safety_guardrail_warning,
            "projection_basis": context.forecast.projection_basis,
            "junior_tier_code": context.forecast.junior_tier_code,
            "has_distinct_views": context.forecast.has_distinct_views,
        }

    @classmethod
    def _position_trend(
        cls,
        exam: Exam,
        prior: list[Exam],
        junior_position: dict | None,
        profile: StudentProfile | None = None,
        forecast: Forecast | None = None,
    ) -> tuple[str, str, str]:
        rows = [*prior, exam]
        totals = [cls._inclusive_total(row) for row in rows]
        score = ""
        if prior:
            score = "近几次可比总分为 " + " → ".join(f"{value:g}" for value in totals) + " 分。"

        # Full-cycle realistic trend summary (P2-1)
        trend_summary = ""
        if len(rows) >= 2:
            first_row, last_row = rows[0], rows[-1]
            delta_all = round(totals[-1] - totals[0], 2)
            sign = "+" if delta_all > 0 else ""
            # Check for mid-way dip
            dip_idx = None
            for idx in range(1, len(totals) - 1):
                if totals[idx] - totals[idx - 1] <= -10:
                    dip_idx = idx
            class_ranks = [r.class_rank for r in rows if r.class_rank]
            class_stable = len(class_ranks) >= 2 and (max(class_ranks) - min(class_ranks)) <= 6
            if dip_idx is not None and totals[-1] > totals[dip_idx]:
                dip_row = rows[dip_idx]
                if class_stable:
                    trend_summary = (
                        f"{len(rows)} 场趋势：总分自{first_row.name} {round(totals[0]):g} 分升至{last_row.name} {totals[-1]:g} 分（{sign}{round(delta_all):g} 分）。"
                        f"{dip_row.name}卷面回落至 {round(totals[dip_idx]):g} 分但班排稳定在 {min(class_ranks)}–{max(class_ranks)} 名，属试卷难度波动，近期已回升。"
                    )
                else:
                    trend_summary = (
                        f"{len(rows)} 场趋势：总分自{first_row.name} {round(totals[0]):g} 分变化至{last_row.name} {totals[-1]:g} 分（{sign}{round(delta_all):g} 分），"
                        f"中间{dip_row.name}曾有阶段回落，近期已回升。"
                    )
            elif all(b > a for a, b in zip(totals, totals[1:])):
                trend_summary = f"{len(rows)} 场趋势：总分由 {round(totals[0]):g} 分连续升至 {totals[-1]:g} 分（+{round(delta_all):g} 分），整体保持稳步上行。"
            elif delta_all > 0:
                trend_summary = f"{len(rows)} 场趋势：总分由 {round(totals[0]):g} 分升至 {totals[-1]:g} 分（+{round(delta_all):g} 分），整体震荡上行。"
            elif delta_all < 0:
                trend_summary = f"{len(rows)} 场趋势：总分由 {round(totals[0]):g} 分回落至 {totals[-1]:g} 分（{round(delta_all):g} 分），建议结合学科失分与校内位次定位原因。"
            else:
                trend_summary = f"{len(rows)} 场趋势：总分整体维持在 {totals[-1]:g} 分附近，发挥相对平稳。"
        else:
            trend_summary = f"本次实考总分 {totals[-1]:g} 分，后续继续记录模考成绩后即可呈现多场走势。"

        local = ""
        if exam.grade_rank and exam.grade_size:
            ranks = [
                row.grade_rank / row.grade_size * 100
                for row in rows
                if row.grade_rank and row.grade_size and row.participant_scope in (None, "", "年级")
                and abs(row.grade_size - exam.grade_size) / exam.grade_size <= 0.05
            ]
            if exam.participant_scope in (None, "", "年级") and len(ranks) == len(rows) and len(ranks) > 1:
                trend = (
                    "相对位置变化较小" if max(ranks) - min(ranks) <= 1 else
                    "最近两场连续前移" if len(ranks) >= 3 and all(a - b > 1 for a, b in zip(ranks[-3:], ranks[-2:])) else
                    "最近两场连续后移" if len(ranks) >= 3 and all(b - a > 1 for a, b in zip(ranks[-3:], ranks[-2:])) else
                    "有波动"
                )
                local = "可比年级排名 " + " → ".join(f"前 {value:.1f}%" for value in ranks[-3:]) + f"，{trend}。"
                if trend == "相对位置变化较小" and totals[-1] != totals[-2]:
                    local += "卷面分有变化，目前可以维持对校内位置的判断。"
        if junior_position:
            start, end = junior_position["rank_range"]
            rank = str(start) if start == end else f"{start}–{end}"
            local = f"结合该届初中年级和班型资料，本次校内位置约第 {rank} / {junior_position['grade_size']} 名。"
        elif forecast and forecast.projection_basis == "district_rank" and exam.district_rank:
            local = f"本次已录入全区统考第 {exam.district_rank:,} 名，直接按全区位次定位参考范围。"
        elif forecast and forecast.projection_basis == "junior_school_tier_prior":
            prior_school = (
                (forecast.position_channels or {}).get("junior_tier_prior", {}).get("canonical_school")
                or (profile.junior_school if profile else None)
                or "所在初中"
            )
            cls_lbl = _class_type_label(profile, forecast) if profile else ""
            if exam.grade_rank:
                pos_desc = f"年级第 {exam.grade_rank} 名"
            elif exam.class_rank:
                pos_desc = f"{cls_lbl or '班级'}第 {exam.class_rank} 名"
            else:
                pos_desc = "校内位置"
            local = f"已结合{prior_school}往年升学水平与{pos_desc}综合预估城六区位置。"
        elif not local and exam.class_rank:
            local = f"本次班级第 {exam.class_rank} 名，可结合近期分数与校内位次持续观察。"
        return score, local, trend_summary

    @staticmethod
    def _subjects(exam: Exam, diagnosed_subjects: list[dict] | None = None) -> list[dict]:
        by_key = {row["key"]: row for row in (diagnosed_subjects or []) if row.get("key")}
        rows = []
        for key, name, full_mark in SUBJECTS:
            score = exam.scores.get(key)
            if isinstance(score, (int, float)) and 0 <= score <= full_mark:
                is_pe = key == "pe"
                diag = by_key.get(key) or {}
                rows.append({
                    "key": key,
                    "name": name,
                    "max": full_mark,
                    "finalScore": round(float(score), 2),
                    "countInTotal": True,
                    "trend": not is_pe,
                    "profile": not is_pe,
                    "tone": "high" if is_pe else (diag.get("tone") or "mid"),
                    "role": "满分基线" if (is_pe and score >= full_mark) else ("体育基线" if is_pe else (diag.get("role") or "重点提分")),
                    "deltaText": diag.get("delta_text") or "",
                    "action": (
                        "满分基线，日常保持。" if (is_pe and score >= full_mark)
                        else ("关注体测提分空间。" if is_pe else (diag.get("action") or "结合薄弱题型专项巩固。"))
                    ),
                })
        while len(rows) < 3:
            index = len(rows) + 1
            rows.append({
                "key": f"pending_{index}",
                "name": "科目成绩待补充",
                "max": 1,
                "finalScore": 0,
                "countInTotal": False,
                "trend": False,
                "tone": "mid",
                "role": "",
                "action": "",
                "table": False,
                "profile": False,
            })
        return rows

    @staticmethod
    def _inclusive_total(exam: Exam) -> float:
        if exam.score_includes_pe:
            return round(exam.total_score, 2)
        return round(exam.total_score + (exam.physical_score if exam.physical_score is not None else 60), 2)

    @staticmethod
    def _exam_row(exam: Exam, final_id: str, rank_snapshot: dict | None = None) -> dict:
        valid_scores = {}
        max_by_key = {key: full_mark for key, _, full_mark in SUBJECTS}
        for key, score in exam.scores.items():
            if key in max_by_key and isinstance(score, (int, float)) and 0 <= score <= max_by_key[key]:
                valid_scores[key] = score
        snap = rank_snapshot or {}
        return {
            "label": exam.name,
            "exam_date": exam.exam_date.isoformat(),
            "full_mark": exam.total_full_mark,
            "display": f"{exam.exam_date.year}.{exam.exam_date.month:02d} {exam.name}",
            "scores": valid_scores,
            "total_score": StudentReportService._inclusive_total(exam),
            "rank": exam.grade_rank if exam.grade_rank and exam.grade_size else None,
            "class_rank": exam.class_rank,
            "projected_rank_range": snap.get("projected_rank_range"),
            "projected_rank_center": snap.get("projected_rank_center"),
            "current_rank_range": snap.get("current_rank_range"),
            "current_rank_center": snap.get("current_rank_center"),
            "final": exam.id == final_id,
        }

    @staticmethod
    def _rank_size(exams: list[Exam]) -> int | None:
        sizes = [exam.grade_size for exam in exams if exam.grade_size and exam.grade_size > 0]
        return max(sizes) if sizes else None

    @staticmethod
    def _scenario_target(current: bool, forecast: Forecast) -> str:
        target = forecast.target_comparison
        if not target:
            return ""
        relation = target.current_relation if current else target.projected_relation
        return _sanitize_copy(relation) or "目标校暂无可比的录取位置。"

    @staticmethod
    def _scenario_rank_note(scenario, reference_year: int) -> str:
        low, high = scenario.estimated_rank_range
        if not scenario.position_available or (low, high) == (0, 0):
            return "区域位次资料不足，暂无法判断冲稳保。"
        approx = _format_approx_rank_range((low, high))
        return f"城六区 {approx}"

    @staticmethod
    def _rank_value(forecast: Forecast) -> str:
        scenario = forecast.reasonable_projection
        if scenario and scenario.estimated_rank_range != (0, 0):
            return _format_approx_rank_range(scenario.estimated_rank_range)
        return "待补数据"

    @staticmethod
    def _scenario_total_int(scenario, ref_year: int = 2026) -> str:
        if not scenario or not scenario.total_range:
            return "待计算"
        lo = int(round(float(scenario.total_range[0])))
        hi = int(round(float(scenario.total_range[1])))
        return f"约 {lo} 分" if lo == hi else f"约 {lo}–{hi} 分"

    @staticmethod
    def _scenario_total(scenario) -> str:
        if not scenario or not scenario.total_range or scenario.total_full_mark is None:
            return "待计算"
        lo = int(round(float(scenario.total_range[0])))
        hi = int(round(float(scenario.total_range[1])))
        value = f"{lo}" if lo == hi else f"{lo}–{hi}"
        return f"{value}/{scenario.total_full_mark:g}"

    @staticmethod
    def _gap_value(forecast: Forecast, target_benchmark: dict | None = None) -> str:
        if target_benchmark:
            if target_benchmark.get("hide_score"):
                return "暂缺公开参考"
            proj = target_benchmark.get("projected") or {}
            score_gap_text = proj.get("score_gap_text") or ""
            chip = proj.get("chip") or ""
            if score_gap_text and score_gap_text != "暂缺对比":
                short_chip = "偏冲" if "偏冲" in chip else chip
                return f"{score_gap_text}（{short_chip}）" if short_chip else score_gap_text
        comparison = forecast.target_comparison
        if comparison:
            if comparison.projected_score_gap is not None:
                rg = int(round(float(comparison.projected_score_gap)))
                if rg > 0:
                    return f"差约 {rg} 分"
                if rg < 0:
                    return f"高约 {abs(rg)} 分"
                return "基本持平"
            if comparison.projected_rank_gap is not None:
                r100 = _round_to_hundred(comparison.projected_rank_gap) or 0
                if r100 > 0:
                    return f"差约 {r100:,} 名"
                if r100 < 0:
                    return f"领先约 {abs(r100):,} 名"
                return "基本持平"
            gap = comparison.projected_gap_rank_range
            if not gap:
                return comparison.risk
            if gap[1] <= 0:
                return "高于参考线"
            if gap[0] <= 0:
                return "偏冲 · 接近参考线"
            from app.services.prediction import BaselinePredictionEngine
            return _sanitize_copy(BaselinePredictionEngine._gap_relation(gap))
        if forecast.candidate_count_confidence == "rank_coordinate_only":
            return f"预估相差约 {(_round_to_hundred(forecast.target_rank_gap) or 0):,} 名" if forecast.target_rank_gap is not None else "目标关系仍需观察"
        if forecast.target_percentile_gap is not None:
            return f"{forecast.target_percentile_gap:.1f} 个百分点"
        if forecast.target_rank_gap is not None:
            return f"约 {(_round_to_hundred(forecast.target_rank_gap) or 0):,} 名"
        if forecast.target_gap is not None:
            return f"{forecast.target_gap:g} 分"
        return "待设目标"

    @staticmethod
    def _position_text(forecast: Forecast) -> str:
        if forecast.candidate_count_confidence == "rank_coordinate_only":
            return _sanitize_copy(forecast.position_note) or "结合已录入成绩和往年中考情况预估全区排名，后续随模考成绩和招生信息更新。"
        if forecast.current_percentile is not None and forecast.estimated_percentile_range:
            lower, upper = forecast.estimated_percentile_range
            return f"综合预估处于全区前 {int(round(lower))}%–{int(round(upper))}%。"
        return "信息还不足以形成稳定的位置分析，下次补全校内位置或区统考名次。"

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
