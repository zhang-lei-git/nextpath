"""Mini-program parent anonymous admission/mock feedback ingestion service (P3-C).

Guarantees:
  1. Strict Xi'an 116-school entity disambiguation via `XianSchoolResolver`.
  2. Year-aware score-scale validation (2026/2027: 640 scale 300-640; 2025: 820 scale 400-820).
  3. Automatic PII desensitization for free-text notes (phone, WeChat, ID card, exam ticket, QQ, email).
  4. Irreversible HMAC-SHA256 hashing of authenticated user ID (`author_id_hash`); never stores
     raw OpenID, phone number, or user name.
  5. Idempotent per-user upsert on `(author_id_hash, school_id, reference_year, admission_type)` so
     repeated submissions never inflate `N_eff`, combined with DB-backed hourly/daily rate limiting.
  6. Single-transaction write to `raw_admission_evidence` (`source_tier='L2'`,
     `source_platform='nextpath_miniprogram'`, `author_type='parent_student'`) + automatic P1-1
     5-step cross-validation recalibration (`supersede_previous=True`), touching ONLY
     `raw_admission_evidence` and `calibrated_admission_fact`.
  7. Parent-facing response contains strictly zero internal engineering jargon.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import math
from pathlib import Path
import re
from typing import Any, AsyncIterator, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5
import weakref

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.services.evidence_calibration.cross_validation_engine import CalibrationConfig
from app.services.evidence_calibration.ingestion_pipeline import (
    _build_context_for_scope,
    _cached_citywide_contexts,
)
from app.services.evidence_calibration.pilot_loader import (
    ADMISSION_UNIT_XIAN_SIX,
    CITY_XIAN,
    default_repo_root,
)
from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    CalibrationScope,
    EvidenceTier,
    MetricType,
    ScoreBasis,
)
from app.services.evidence_calibration.school_resolver import (
    SchoolResolutionResult,
    XianSchoolResolver,
    get_xian_school_resolver,
)
from app.services.evidence_calibration.service import EvidenceCalibrationService

PARENT_FEEDBACK_PLATFORM = "nextpath_miniprogram"
DEFAULT_HOURLY_RATE_LIMIT = 5
DEFAULT_DAILY_RATE_LIMIT = 10
DEFAULT_SUCCESS_MESSAGE = "感谢匿名分享，已脱敏收录用于帮助更多西安家长参考"
DEFAULT_PRIVACY_NOTICE = "全程匿名脱敏，仅用于统计参考"

ALLOWED_ADMISSION_TYPES = ("统招", "定转统", "定向", "实验班")
YEAR_SCORE_SCALES: dict[int, tuple[float, float, float]] = {
    # reference_year -> (full_mark, min_score, max_score)
    2025: (820.0, 400.0, 820.0),
    2026: (640.0, 300.0, 640.0),
    2027: (640.0, 300.0, 640.0),
}

_FALLBACK_HASH_PEPPER = "nextpath-parent-feedback-v1-irreversible-salt"

# Ordered PII desensitization patterns (specific -> generic to prevent partial overlaps).
_ID_CARD_18_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_ID_CARD_15_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}(?!\d)"
)
_EXAM_TICKET_LABELED_RE = re.compile(
    r"(?:准考证号?|准考证|考号|报名号|学籍号)\s*[:：#是为]?\s*[A-Za-z0-9\-]{6,24}",
    re.IGNORECASE,
)
_MOBILE_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?86[\s\-]?)?1[3-9]\d[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)"
)
_LANDLINE_PHONE_RE = re.compile(r"(?<!\d)0\d{2,3}[\s\-]\d{7,8}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_WECHAT_ID_RE = re.compile(
    r"(?:微信号?|微信|vx号?|wx号?|wechat|V信|加我[vV微])\s*[:：是为加]?\s*[A-Za-z0-9_\-]{5,24}",
    re.IGNORECASE,
)
_QQ_ID_RE = re.compile(r"(?:QQ号?|扣扣)\s*[:：是为]?\s*\d{5,15}", re.IGNORECASE)
_LONG_NUMERIC_ID_RE = re.compile(r"(?<!\d)\d{9,19}(?!\d)")

_SQLITE_BUSY_TIMEOUT_MS = 10000
_MAX_LOCK_RETRIES = 6
_AUTHOR_LOCKS_BY_LOOP: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, asyncio.Lock]
] = weakref.WeakKeyDictionary()


@asynccontextmanager
async def _author_process_lock(author_hash: str) -> AsyncIterator[None]:
    """Serialize concurrent requests from the same user within the current event loop."""
    loop = asyncio.get_running_loop()
    locks = _AUTHOR_LOCKS_BY_LOOP.get(loop)
    if locks is None:
        locks = {}
        _AUTHOR_LOCKS_BY_LOOP[loop] = locks
    lock = locks.get(author_hash)
    if lock is None:
        lock = asyncio.Lock()
        locks[author_hash] = lock
    async with lock:
        yield


def _is_sqlite_busy_error(exc: OperationalError) -> bool:
    msg = str(exc).lower()
    return "database is locked" in msg or "database table is locked" in msg or "busy" in msg


async def _acquire_db_write_lock(
    session: AsyncSession,
    author_hash: str,
    *,
    was_in_tx: bool,
) -> None:
    """Acquire a DB-level write serialization lock before reading rate-limit state.

    - SQLite: sets `busy_timeout` and starts `BEGIN IMMEDIATE` when not already in a
      caller-managed transaction so concurrent connections/processes cannot read stale
      rate-limit counts or race on first-submit primary keys.
    - PostgreSQL: acquires a transaction-scoped advisory lock keyed by `author_hash`.
    """
    conn = await session.connection()
    dialect = conn.dialect.name
    if dialect == "sqlite":
        await conn.exec_driver_sql(f"PRAGMA busy_timeout = {_SQLITE_BUSY_TIMEOUT_MS}")
        if not was_in_tx:
            raw = await conn.get_raw_connection()
            driver_conn = getattr(raw, "driver_connection", None)
            if not getattr(driver_conn, "in_transaction", False):
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
    elif dialect == "postgresql":
        lock_key = int.from_bytes(
            hashlib.sha256(f"parent_fb:{author_hash}".encode("utf-8")).digest()[:8],
            "big",
            signed=True,
        )
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key})


class ParentFeedbackError(Exception):
    """Base error with HTTP status code and parent-safe message."""

    def __init__(self, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class ParentFeedbackValidationError(ParentFeedbackError):
    """Input validation error (422)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=422)


class ParentFeedbackRateLimitError(ParentFeedbackError):
    """Per-user rate limit exceeded (429)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=429)


class ParentFeedbackRequest(BaseModel):
    """Minimal, parent-friendly payload submitted from the mini-program."""

    school_code: str | None = Field(default=None, max_length=32)
    school_name: str | None = Field(default=None, max_length=120)
    campus: str | None = Field(default=None, max_length=64)
    reference_year: int = Field(..., ge=2025, le=2027)
    admission_type: Literal["统招", "定转统", "定向", "实验班"] = "统招"
    outcome: Literal["admitted", "rejected"]
    score: float
    reported_rank: int | None = Field(default=None, ge=1, le=200000)
    note: str | None = Field(default=None, max_length=300)

    @field_validator("school_code", "school_name", "campus", mode="before")
    @classmethod
    def _strip_optional_text(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("note", mode="before")
    @classmethod
    def _strip_note(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("score")
    @classmethod
    def _validate_finite_score(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("请填写有效的数字分数")
        return round(float(value), 1)


class ParentFeedbackResponse(BaseModel):
    """Parent-facing response with strictly zero internal engineering jargon."""

    accepted: bool = True
    updated: bool = False
    school_name: str
    reference_year: int
    admission_type: str
    outcome_label: str
    score: float
    score_full_mark: float
    message: str = DEFAULT_SUCCESS_MESSAGE
    privacy_notice: str = DEFAULT_PRIVACY_NOTICE


def hash_parent_owner_id(owner_id: str) -> str:
    """Compute an irreversible HMAC-SHA256 digest for the authenticated mini-program user."""
    cleaned = (owner_id or "").strip()
    if not cleaned:
        raise ParentFeedbackValidationError("请先登录后再提交")
    pepper = (settings.auth_signing_secret or _FALLBACK_HASH_PEPPER).encode("utf-8")
    msg = f"nextpath:parent_feedback:v1:{cleaned}".encode("utf-8")
    return hmac.new(pepper, msg, hashlib.sha256).hexdigest()


def sanitize_parent_note(note: str | None) -> tuple[str | None, list[str]]:
    """Redact mobile/landline numbers, WeChat/QQ IDs, ID cards, exam tickets, and emails."""
    if note is None:
        return None, []
    text = note.strip()
    if not text:
        return None, []

    redacted_categories: list[str] = []

    def _apply(pattern: re.Pattern[str], replacement: str, category: str) -> None:
        nonlocal text
        new_text, count = pattern.subn(replacement, text)
        if count > 0:
            text = new_text
            if category not in redacted_categories:
                redacted_categories.append(category)

    _apply(_ID_CARD_18_RE, "[已脱敏证件号]", "id_card")
    _apply(_ID_CARD_15_RE, "[已脱敏证件号]", "id_card")
    _apply(_EXAM_TICKET_LABELED_RE, "[已脱敏考号]", "exam_ticket")
    _apply(_MOBILE_PHONE_RE, "[已脱敏手机号]", "phone")
    _apply(_LANDLINE_PHONE_RE, "[已脱敏电话]", "landline")
    _apply(_EMAIL_RE, "[已脱敏邮箱]", "email")
    _apply(_WECHAT_ID_RE, "[已脱敏微信号]", "wechat")
    _apply(_QQ_ID_RE, "[已脱敏QQ号]", "qq")
    _apply(_LONG_NUMERIC_ID_RE, "[已脱敏编号]", "long_number")

    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 300:
        text = text[:300]
    return (text or None), redacted_categories


def validate_score_for_year(reference_year: int, score: float) -> float:
    """Validate score bounds against Xi'an's year-specific full-mark scale and return full mark."""
    scale = YEAR_SCORE_SCALES.get(reference_year)
    if scale is None:
        raise ParentFeedbackValidationError("暂仅支持 2025 至 2027 年的分数参考")
    full_mark, min_score, max_score = scale
    if not math.isfinite(score) or score < min_score or score > max_score:
        raise ParentFeedbackValidationError(
            f"{reference_year} 年采用 {int(full_mark)} 分制，请填写 {int(min_score)} 到 {int(max_score)} 之间的总分"
        )
    return full_mark


def resolve_feedback_school(
    payload: ParentFeedbackRequest,
    *,
    resolver: XianSchoolResolver | None = None,
) -> SchoolResolutionResult:
    """Strictly verify that submitted school_code/school_name maps uniquely to Xi'an's 116 schools."""
    if not payload.school_code and not payload.school_name:
        raise ParentFeedbackValidationError("请先选择学校后再提交")

    res_engine = resolver or get_xian_school_resolver()

    if payload.school_name and payload.school_code:
        name_res = res_engine.resolve(payload.school_name, campus=payload.campus)
        if not name_res.matched or name_res.spec is None:
            raise ParentFeedbackValidationError(_friendly_school_error(name_res))
        if name_res.spec.school_code != payload.school_code:
            raise ParentFeedbackValidationError("所选学校名称与学校代码不一致，请重新选择")
        return name_res

    result = res_engine.resolve(
        payload.school_name,
        school_code=payload.school_code,
        campus=payload.campus,
    )
    if not result.matched or result.spec is None:
        raise ParentFeedbackValidationError(_friendly_school_error(result))
    return result


def _friendly_school_error(res: SchoolResolutionResult) -> str:
    if res.rejection_reason == "cross_region_school_rejected":
        return "目前仅支持提交西安城六区高中，请重新选择学校"
    if res.rejection_reason == "ambiguous_school_rejected":
        return "该校存在多个校区，请选择具体学校或校区后再提交"
    return "未在西安高中名录中找到该校，请从列表中选择学校"


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _extract_recent_timestamps(row: RawAdmissionEvidence, cutoff_24h: datetime) -> list[datetime]:
    payload = row.raw_payload_json if isinstance(row.raw_payload_json, dict) else {}
    raw_list = payload.get("submission_timestamps")
    parsed: list[datetime] = []
    if isinstance(raw_list, list):
        for item in raw_list:
            if not isinstance(item, str):
                continue
            try:
                dt = _to_utc(datetime.fromisoformat(item))
            except ValueError:
                continue
            if dt >= cutoff_24h:
                parsed.append(dt)
    if not parsed and row.capture_time is not None:
        cap = _to_utc(row.capture_time)
        if cap >= cutoff_24h:
            parsed.append(cap)
    return parsed


def _deterministic_feedback_ids(
    author_hash: str,
    school_id: str,
    school_code: str,
    campus: str,
    reference_year: int,
    admission_type: str,
) -> tuple[str, str, str]:
    """Return `(evidence_id, source_post_id, origin_cluster_key)` unique per parent+school+year+type."""
    evidence_id = str(
        uuid5(
            NAMESPACE_URL,
            f"nextpath:mp_parent:{author_hash}:{school_id}:{reference_year}:{admission_type}",
        )
    )
    source_post_id = f"mpfb:{author_hash[:24]}:{school_code}:{campus}:{reference_year}:{admission_type}"
    origin_cluster_key = f"mp_parent:{author_hash[:16]}:{school_id}:{reference_year}:{admission_type}"
    return evidence_id, source_post_id, origin_cluster_key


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

    stmt = select(RawAdmissionEvidence).where(
        RawAdmissionEvidence.source_platform == PARENT_FEEDBACK_PLATFORM,
        RawAdmissionEvidence.author_id_hash == author_hash,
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


def _format_score(score: float) -> str:
    rounded = round(float(score), 1)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:g}"


async def submit_parent_feedback(
    session: AsyncSession,
    owner_id: str,
    payload: ParentFeedbackRequest,
    *,
    resolver: XianSchoolResolver | None = None,
    repo_root: Path | None = None,
    config: CalibrationConfig | None = None,
    hourly_limit: int = DEFAULT_HOURLY_RATE_LIMIT,
    daily_limit: int = DEFAULT_DAILY_RATE_LIMIT,
    now: datetime | None = None,
    commit: bool = True,
) -> ParentFeedbackResponse:
    """Validate, desensitize, rate-limit, atomically persist L2 parent evidence, and recalibrate."""
    current_time = _to_utc(now or datetime.now(timezone.utc))
    author_hash = hash_parent_owner_id(owner_id)
    full_mark = validate_score_for_year(payload.reference_year, payload.score)
    school_res = resolve_feedback_school(payload, resolver=resolver)
    spec = school_res.spec
    assert spec is not None

    sanitized_note, redacted_categories = sanitize_parent_note(payload.note)
    admission_enum = AdmissionType(payload.admission_type)
    metric_enum = (
        MetricType.INDIVIDUAL_ADMITTED
        if payload.outcome == "admitted"
        else MetricType.INDIVIDUAL_REJECTED
    )
    outcome_label = "已录取" if payload.outcome == "admitted" else "未录滑档"

    evidence_id, source_post_id, origin_cluster_key = _deterministic_feedback_ids(
        author_hash=author_hash,
        school_id=spec.school_id,
        school_code=spec.school_code,
        campus=spec.campus,
        reference_year=payload.reference_year,
        admission_type=admission_enum.value,
    )

    cutoff_24h = current_time - timedelta(hours=24)
    timestamp_cap = max(20, int(daily_limit) + 5)

    validation_flags = ["parent_miniprogram_self_report"]
    if redacted_categories:
        validation_flags.append("note_pii_redacted")

    score_val = round(float(payload.score), 1)
    raw_value = f"{_format_score(score_val)}分（{outcome_label}）"
    conditions_json: dict[str, Any] = {
        "outcome": payload.outcome,
        "source": "parent_miniprogram_feedback",
        "reference_year": payload.reference_year,
    }

    batch = spec.batch or "第二批次"
    admission_unit = ADMISSION_UNIT_XIAN_SIX

    def _build_row_fields(updated_timestamps: list[str]) -> dict[str, Any]:
        raw_payload: dict[str, Any] = {
            "channel": PARENT_FEEDBACK_PLATFORM,
            "outcome": payload.outcome,
            "score": score_val,
            "score_full_mark": full_mark,
            "reported_rank": payload.reported_rank,
            "sanitized_note": sanitized_note,
            "note_pii_redacted": bool(redacted_categories),
            "redacted_categories": redacted_categories,
            "submission_count": len(updated_timestamps),
            "submission_timestamps": updated_timestamps,
        }
        return {
            "capture_time": current_time,
            "publish_time": None,
            "source_platform": PARENT_FEEDBACK_PLATFORM,
            "source_url": None,
            "source_post_id": source_post_id,
            "author_id_hash": author_hash,
            "author_type": AuthorType.PARENT_STUDENT.value,
            "source_tier": EvidenceTier.L2.value,
            "has_primary_artifact": False,
            "is_ai_summary_without_source": False,
            "source_id": None,
            "evidence_id": None,
            "city": CITY_XIAN,
            "admission_unit": admission_unit,
            "district": spec.district,
            "plan_district": spec.plan_district,
            "school_id": spec.school_id,
            "school_name": spec.school_name,
            "school_code": spec.school_code,
            "campus": spec.campus,
            "reference_year": payload.reference_year,
            "batch": batch,
            "admission_type": admission_enum.value,
            "metric_type": metric_enum.value,
            "raw_value": raw_value,
            "numeric_min": score_val,
            "numeric_max": score_val,
            "score_full_mark": full_mark,
            "score_basis": ScoreBasis.RAW.value,
            "reported_rank": payload.reported_rank,
            "normalized_rank": None,
            "normalized_percentile": None,
            "conditions_json": dict(conditions_json),
            "content_fingerprint": None,
            "origin_cluster_key": origin_cluster_key,
            "marketing_risk_score": 0.0,
            "stale_repost_flag": False,
            "validation_flags_json": list(validation_flags),
            "raw_payload_json": raw_payload,
        }

    scope = CalibrationScope(
        city=CITY_XIAN,
        admission_unit=admission_unit,
        district=spec.district,
        plan_district=spec.plan_district,
        school_id=spec.school_id,
        school_name=spec.school_name,
        school_code=spec.school_code,
        campus=spec.campus,
        reference_year=payload.reference_year,
        batch=batch,
        admission_type=admission_enum,
        metric_type=MetricType.CUTOFF_SCORE,
    )

    root = Path(repo_root).expanduser().resolve() if repo_root is not None else default_repo_root()
    citywide_contexts = _cached_citywide_contexts(str(root))
    cal_service = EvidenceCalibrationService(session, config=config)

    async def _find_existing() -> RawAdmissionEvidence | None:
        hit = await session.get(RawAdmissionEvidence, evidence_id)
        if hit is not None:
            return hit
        existing_stmt = select(RawAdmissionEvidence).where(
            RawAdmissionEvidence.source_platform == PARENT_FEEDBACK_PLATFORM,
            RawAdmissionEvidence.source_post_id == source_post_id,
        )
        return (await session.execute(existing_stmt)).scalars().first()

    was_updated = False
    async with _author_process_lock(author_hash):
        for attempt in range(_MAX_LOCK_RETRIES):
            was_in_tx = session.in_transaction()
            try:
                await _acquire_db_write_lock(session, author_hash, was_in_tx=was_in_tx)
                await _enforce_rate_limits(
                    session,
                    author_hash,
                    current_time,
                    hourly_limit=hourly_limit,
                    daily_limit=daily_limit,
                )

                existing = await _find_existing()
                prior_timestamps = (
                    _extract_recent_timestamps(existing, cutoff_24h) if existing is not None else []
                )
                updated_timestamps = [
                    ts.isoformat() for ts in [*prior_timestamps, current_time][-timestamp_cap:]
                ]
                row_fields = _build_row_fields(updated_timestamps)

                if existing is not None:
                    was_updated = True
                    for key, val in row_fields.items():
                        setattr(existing, key, val)
                    await session.flush()
                else:
                    try:
                        async with session.begin_nested():
                            session.add(RawAdmissionEvidence(id=evidence_id, **row_fields))
                            await session.flush()
                        was_updated = False
                    except IntegrityError:
                        # Concurrent first-submit race fallback: re-read and update idempotently.
                        existing = await _find_existing()
                        if existing is None:
                            raise
                        was_updated = True
                        prior_timestamps = _extract_recent_timestamps(existing, cutoff_24h)
                        updated_timestamps = [
                            ts.isoformat() for ts in [*prior_timestamps, current_time][-timestamp_cap:]
                        ]
                        for key, val in _build_row_fields(updated_timestamps).items():
                            setattr(existing, key, val)
                        await session.flush()

                ctx = await _build_context_for_scope(session, scope, citywide_contexts)
                stamp = current_time.strftime("%Y%m%d%H%M%S")
                fact_version = f"parent_fb_{stamp}_{uuid4().hex[:6]}"
                await cal_service.calibrate_scope(
                    scope,
                    context=ctx,
                    fact_version=fact_version,
                    supersede_previous=True,
                    include_individual_brackets=True,
                    backfill_raw_flags=True,
                    commit=False,
                )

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

    return ParentFeedbackResponse(
        accepted=True,
        updated=was_updated,
        school_name=spec.school_name,
        reference_year=payload.reference_year,
        admission_type=admission_enum.value,
        outcome_label=outcome_label,
        score=score_val,
        score_full_mark=full_mark,
        message=DEFAULT_SUCCESS_MESSAGE,
        privacy_notice=DEFAULT_PRIVACY_NOTICE,
    )


__all__ = [
    "ALLOWED_ADMISSION_TYPES",
    "DEFAULT_DAILY_RATE_LIMIT",
    "DEFAULT_HOURLY_RATE_LIMIT",
    "DEFAULT_PRIVACY_NOTICE",
    "DEFAULT_SUCCESS_MESSAGE",
    "PARENT_FEEDBACK_PLATFORM",
    "ParentFeedbackError",
    "ParentFeedbackRateLimitError",
    "ParentFeedbackRequest",
    "ParentFeedbackResponse",
    "ParentFeedbackValidationError",
    "YEAR_SCORE_SCALES",
    "hash_parent_owner_id",
    "resolve_feedback_school",
    "sanitize_parent_note",
    "submit_parent_feedback",
    "validate_score_for_year",
]
