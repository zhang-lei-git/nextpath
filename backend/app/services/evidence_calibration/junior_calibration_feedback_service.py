"""Anonymous parent feedback service for junior-school reference calibration (P5-1).

Guarantees:
  1. Authenticated WeChat family identity only; stores irreversible HMAC-SHA256
     `author_hash` (never stores raw OpenID, phone number, or student name).
  2. Automatic PII redaction on optional free-text `note`.
  3. SQLite `BEGIN IMMEDIATE` / PostgreSQL advisory lock + in-process per-author lock
     for concurrency-safe hourly/daily rate limiting (429).
  4. Idempotent upsert on `(author_hash, exam_id)` so repeated submissions update
     the same row instead of inflating sample counts.
  5. Strictly append/upsert ONLY `junior_calibration_feedback`; NEVER calls
     `queue_reference_refresh`, NEVER recomputes or alters `exams`, `analysis_runs`,
     or `student_reports`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.models import Exam, JuniorCalibrationFeedback, StudentProfile
from app.services.evidence_calibration.parent_feedback_service import (
    DEFAULT_DAILY_RATE_LIMIT,
    DEFAULT_HOURLY_RATE_LIMIT,
    ParentFeedbackError,
    ParentFeedbackRateLimitError,
    _MAX_LOCK_RETRIES,
    _acquire_db_write_lock,
    _author_process_lock,
    _is_sqlite_busy_error,
    _to_utc,
    hash_parent_owner_id,
    sanitize_parent_note,
)
from app.services.junior_school_tier_prior import resolve_junior_school_tier

JUNIOR_FEEDBACK_SUCCESS_MESSAGE = (
    "已记录反馈，将汇总用于持续改进本校参考（不影响本次报告结果）"
)

ALLOWED_JUNIOR_VERDICTS = ("aligned", "too_conservative", "too_optimistic")


class JuniorCalibrationFeedbackRequest(BaseModel):
    exam_id: str = Field(..., min_length=1, max_length=64)
    verdict: Literal["aligned", "too_conservative", "too_optimistic"]
    note: str | None = Field(default=None, max_length=300)

    @field_validator("exam_id", "note", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None


class JuniorCalibrationFeedbackResponse(BaseModel):
    recorded: bool = True
    updated: bool = False
    message: str = JUNIOR_FEEDBACK_SUCCESS_MESSAGE


def _extract_recent_timestamps(
    row: JuniorCalibrationFeedback,
    cutoff_24h: datetime,
) -> list[datetime]:
    raw_list = row.submission_timestamps_json if isinstance(row.submission_timestamps_json, list) else []
    parsed: list[datetime] = []
    for item in raw_list:
        if not isinstance(item, str):
            continue
        try:
            dt = _to_utc(datetime.fromisoformat(item))
        except ValueError:
            continue
        if dt >= cutoff_24h:
            parsed.append(dt)
    if not parsed and row.updated_at is not None:
        upd = _to_utc(row.updated_at)
        if upd >= cutoff_24h:
            parsed.append(upd)
    return parsed


async def _enforce_rate_limits(
    session: AsyncSession,
    author_hash: str,
    now: datetime,
    *,
    hourly_limit: int,
    daily_limit: int,
) -> None:
    cutoff_24h = now - timedelta(hours=24)
    cutoff_1h = now - timedelta(hours=1)
    stmt = select(JuniorCalibrationFeedback).where(
        JuniorCalibrationFeedback.author_hash == author_hash
    )
    rows = list((await session.execute(stmt)).scalars().all())
    hourly_count = 0
    daily_count = 0
    for row in rows:
        for ts in _extract_recent_timestamps(row, cutoff_24h):
            daily_count += 1
            if ts >= cutoff_1h:
                hourly_count += 1
    if hourly_count >= hourly_limit:
        raise ParentFeedbackRateLimitError("您提交过于频繁，请稍后再试")
    if daily_count >= daily_limit:
        raise ParentFeedbackRateLimitError("今日提交次数已达上限，请明天再试")


async def submit_junior_calibration_feedback(
    session: AsyncSession,
    owner_id: str,
    payload: JuniorCalibrationFeedbackRequest,
    *,
    hourly_limit: int = DEFAULT_HOURLY_RATE_LIMIT,
    daily_limit: int = DEFAULT_DAILY_RATE_LIMIT,
    now: datetime | None = None,
    commit: bool = True,
) -> JuniorCalibrationFeedbackResponse:
    """Validate, redact, rate-limit, and idempotently persist junior-school calibration feedback."""
    current_time = _to_utc(now or datetime.now(timezone.utc))
    author_hash = hash_parent_owner_id(owner_id)
    note_redacted, _ = sanitize_parent_note(payload.note)

    # Verify exam exists and belongs to the authenticated family owner (read-only lookup).
    profile = await session.scalar(
        select(StudentProfile).where(StudentProfile.owner_id == owner_id).limit(1)
    )
    if profile is None:
        raise ParentFeedbackError("未找到对应的孩子档案", status_code=404)
    exam = await session.scalar(
        select(Exam)
        .where(Exam.id == payload.exam_id, Exam.profile_id == profile.id)
        .limit(1)
    )
    if exam is None:
        raise ParentFeedbackError("未找到对应的考试记录", status_code=404)

    junior_school = profile.junior_school
    school_tier = resolve_junior_school_tier(junior_school)
    class_type = profile.class_type_standard
    class_rank = exam.class_rank
    grade_rank = exam.grade_rank
    grade_size = exam.grade_size

    # Release the read transaction before BEGIN IMMEDIATE write lock on SQLite.
    if commit and session.in_transaction():
        await session.commit()

    cutoff_24h = current_time - timedelta(hours=24)
    timestamp_cap = max(20, int(daily_limit) + 5)

    async def _find_existing() -> JuniorCalibrationFeedback | None:
        stmt = (
            select(JuniorCalibrationFeedback)
            .where(
                JuniorCalibrationFeedback.author_hash == author_hash,
                JuniorCalibrationFeedback.exam_id == payload.exam_id,
            )
            .limit(1)
        )
        return (await session.execute(stmt)).scalars().first()

    was_updated = False
    async with _author_process_lock(f"jcf:{author_hash}"):
        for attempt in range(_MAX_LOCK_RETRIES):
            was_in_tx = session.in_transaction()
            try:
                await _acquire_db_write_lock(
                    session,
                    f"jcf:{author_hash}",
                    was_in_tx=was_in_tx,
                )
                await _enforce_rate_limits(
                    session,
                    author_hash,
                    current_time,
                    hourly_limit=hourly_limit,
                    daily_limit=daily_limit,
                )

                existing = await _find_existing()
                prior_ts = (
                    _extract_recent_timestamps(existing, cutoff_24h)
                    if existing is not None
                    else []
                )
                updated_ts = [
                    ts.isoformat() for ts in [*prior_ts, current_time][-timestamp_cap:]
                ]

                if existing is not None:
                    was_updated = True
                    existing.junior_school = junior_school
                    existing.school_tier = school_tier
                    existing.class_type = class_type
                    existing.class_rank = class_rank
                    existing.grade_rank = grade_rank
                    existing.grade_size = grade_size
                    existing.verdict = payload.verdict
                    existing.note_redacted = note_redacted
                    existing.submission_timestamps_json = updated_ts
                    existing.updated_at = current_time
                    await session.flush()
                else:
                    try:
                        async with session.begin_nested():
                            session.add(
                                JuniorCalibrationFeedback(
                                    id=str(uuid4()),
                                    author_hash=author_hash,
                                    exam_id=payload.exam_id,
                                    junior_school=junior_school,
                                    school_tier=school_tier,
                                    class_type=class_type,
                                    class_rank=class_rank,
                                    grade_rank=grade_rank,
                                    grade_size=grade_size,
                                    verdict=payload.verdict,
                                    note_redacted=note_redacted,
                                    submission_timestamps_json=updated_ts,
                                    created_at=current_time,
                                    updated_at=current_time,
                                )
                            )
                            await session.flush()
                        was_updated = False
                    except IntegrityError:
                        existing = await _find_existing()
                        if existing is None:
                            raise
                        was_updated = True
                        prior_ts = _extract_recent_timestamps(existing, cutoff_24h)
                        updated_ts = [
                            ts.isoformat()
                            for ts in [*prior_ts, current_time][-timestamp_cap:]
                        ]
                        existing.junior_school = junior_school
                        existing.school_tier = school_tier
                        existing.class_type = class_type
                        existing.class_rank = class_rank
                        existing.grade_rank = grade_rank
                        existing.grade_size = grade_size
                        existing.verdict = payload.verdict
                        existing.note_redacted = note_redacted
                        existing.submission_timestamps_json = updated_ts
                        existing.updated_at = current_time
                        await session.flush()

                if commit:
                    await session.commit()
                break
            except OperationalError as exc:
                await session.rollback()
                if not was_in_tx and _is_sqlite_busy_error(exc) and attempt < _MAX_LOCK_RETRIES - 1:
                    await asyncio.sleep(0.02 * (attempt + 1))
                    continue
                raise
            except Exception:
                await session.rollback()
                raise

    return JuniorCalibrationFeedbackResponse(
        recorded=True,
        updated=was_updated,
        message=JUNIOR_FEEDBACK_SUCCESS_MESSAGE,
    )


__all__ = [
    "ALLOWED_JUNIOR_VERDICTS",
    "JUNIOR_FEEDBACK_SUCCESS_MESSAGE",
    "JuniorCalibrationFeedbackRequest",
    "JuniorCalibrationFeedbackResponse",
    "submit_junior_calibration_feedback",
]
