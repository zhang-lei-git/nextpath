"""Isolated end-to-end tests for P3-C mini-program parent anonymous feedback (L2)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import get_session
from app.core.tokens import issue_token
from app.domain.base import Base
from app.domain.evidence_models import CalibratedAdmissionFact, RawAdmissionEvidence
from app.domain.models import DataFact, OutcomeSample, StudentProfile
from app.main import app
from app.services.evidence_calibration.guardrails import (
    scan_parent_visible_payload_for_jargon,
    scan_payload_for_prohibited_terms,
)
from app.services.evidence_calibration import parent_feedback_service
from app.services.evidence_calibration.parent_feedback_service import (
    DEFAULT_PRIVACY_NOTICE,
    DEFAULT_SUCCESS_MESSAGE,
    PARENT_FEEDBACK_PLATFORM,
    ParentFeedbackRateLimitError,
    ParentFeedbackRequest,
    hash_parent_owner_id,
    sanitize_parent_note,
    submit_parent_feedback,
)

EXTRA_BANNED_PARENT_TERMS = (
    "L1",
    "L2",
    "L3",
    "L4",
    "C_medium",
    "B_high",
    "D_low_lead",
    "A_official",
    "N_eff",
    "校准",
    "护栏",
    "防呆",
)


def _assert_zero_engineering_jargon(payload: Any) -> None:
    assert scan_parent_visible_payload_for_jargon(payload) == []
    assert scan_payload_for_prohibited_terms(payload) == []
    serialized = json.dumps(payload, ensure_ascii=False)
    for term in EXTRA_BANNED_PARENT_TERMS:
        assert term not in serialized, f"Response leaked banned engineering term {term!r}: {serialized}"


def _make_family_headers(owner_id: str, secret: str) -> dict[str, str]:
    token = issue_token({"type": "family", "owner_id": owner_id}, secret, 3600)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def isolated_feedback_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide an isolated temporary SQLite DB, strict auth mode, and TestClient."""
    import asyncio

    db_file = tmp_path / "p3_c_parent_feedback.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", future=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def _init_db() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_db())

    secret = "p3-c-isolated-auth-secret"
    monkeypatch.setattr(settings, "auth_signing_secret", secret)
    monkeypatch.setattr(settings, "allow_demo_identity", False)

    async def _override_get_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "secret": secret,
                "session_factory": session_factory,
                "engine": engine,
            }
    finally:
        app.dependency_overrides.pop(get_session, None)
        asyncio.run(engine.dispose())


def test_unauthenticated_and_invalid_token_rejected_with_401(isolated_feedback_env) -> None:
    client: TestClient = isolated_feedback_env["client"]
    valid_body = {
        "school_code": "010441",
        "school_name": "西安市曲江第一中学",
        "reference_year": 2026,
        "admission_type": "统招",
        "outcome": "admitted",
        "score": 592,
    }

    # Missing Authorization header
    resp_missing = client.post("/api/v1/evidence/parent-feedback", json=valid_body)
    assert resp_missing.status_code == 401
    _assert_zero_engineering_jargon(resp_missing.json())

    # Tampered Bearer token
    resp_bad = client.post(
        "/api/v1/evidence/parent-feedback",
        headers={"Authorization": "Bearer invalid.token.signature"},
        json=valid_body,
    )
    assert resp_bad.status_code == 401
    _assert_zero_engineering_jargon(resp_bad.json())


def test_invalid_scores_and_invalid_schools_rejected_with_422(isolated_feedback_env) -> None:
    client: TestClient = isolated_feedback_env["client"]
    headers = _make_family_headers("wx:parent-validation-tester", isolated_feedback_env["secret"])

    invalid_cases = [
        # 2026 640-scale out of bounds (too high / too low)
        {
            "school_code": "010441",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 650,
        },
        {
            "school_code": "010441",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 280,
        },
        # 2025 820-scale out of bounds
        {
            "school_code": "010441",
            "reference_year": 2025,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 399,
        },
        {
            "school_code": "010441",
            "reference_year": 2025,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 825,
        },
        # Cross-region non-Xi'an school
        {
            "school_name": "北京四中",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 590,
        },
        # Ambiguous school name & shared code without campus/name
        {
            "school_name": "高新中学",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 590,
        },
        {
            "school_code": "010617",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 590,
        },
        # Non-existent school & mismatched code/name
        {
            "school_name": "虚构不存在高级中学",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 590,
        },
        {
            "school_code": "010102",
            "school_name": "西安市铁一中学",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 610,
        },
        # Invalid admission type & missing school
        {
            "school_code": "010441",
            "reference_year": 2026,
            "admission_type": "特长生",
            "outcome": "admitted",
            "score": 590,
        },
        {
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 590,
        },
    ]

    for payload in invalid_cases:
        resp = client.post("/api/v1/evidence/parent-feedback", headers=headers, json=payload)
        assert resp.status_code == 422, f"Expected 422 for {payload}, got {resp.status_code}: {resp.text}"
        _assert_zero_engineering_jargon(resp.json())

    # Valid 2025 820-scale submission and disambiguated shared-code 010617 submission succeed.
    resp_2025 = client.post(
        "/api/v1/evidence/parent-feedback",
        headers=headers,
        json={
            "school_code": "010441",
            "reference_year": 2025,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 685.5,
        },
    )
    assert resp_2025.status_code == 200
    body_2025 = resp_2025.json()
    assert body_2025["score_full_mark"] == 820.0
    assert body_2025["message"] == DEFAULT_SUCCESS_MESSAGE
    _assert_zero_engineering_jargon(body_2025)

    resp_shared = client.post(
        "/api/v1/evidence/parent-feedback",
        headers=headers,
        json={
            "school_code": "010617",
            "campus": "陆港",
            "reference_year": 2026,
            "admission_type": "定转统",
            "outcome": "admitted",
            "score": 588,
        },
    )
    assert resp_shared.status_code == 200
    assert "陆港" in resp_shared.json()["school_name"]
    _assert_zero_engineering_jargon(resp_shared.json())


def test_pii_desensitization_and_irreversible_author_hash(isolated_feedback_env) -> None:
    import asyncio

    client: TestClient = isolated_feedback_env["client"]
    session_factory = isolated_feedback_env["session_factory"]
    raw_owner = "wx:oSecretParentOpenId_998877"
    headers = _make_family_headers(raw_owner, isolated_feedback_env["secret"])

    sensitive_note = (
        "差1.5分滑档，我手机138-1234-5678，微信号: xian_mama88，"
        "身份证61010320110512123X，准考证号：202601010999，QQ: 987654321，邮箱 mom@test.cn"
    )
    resp = client.post(
        "/api/v1/evidence/parent-feedback",
        headers=headers,
        json={
            "school_name": "曲江一中",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "rejected",
            "score": 581.5,
            "reported_rank": 12800,
            "note": sensitive_note,
        },
    )
    assert resp.status_code == 200
    _assert_zero_engineering_jargon(resp.json())

    # Unit check on sanitize_parent_note helper directly
    cleaned_direct, cats = sanitize_parent_note(sensitive_note)
    assert cleaned_direct is not None
    assert set(cats) >= {"phone", "wechat", "id_card", "exam_ticket", "qq", "email"}

    async def _inspect_db() -> None:
        async with session_factory() as session:
            rows = list((await session.execute(select(RawAdmissionEvidence))).scalars().all())
            assert len(rows) == 1
            row = rows[0]
            assert row.source_platform == PARENT_FEEDBACK_PLATFORM
            assert row.source_tier == "L2"
            assert row.author_type == "parent_student"
            assert row.metric_type == "individual_rejected"

            # author_id_hash is irreversible 64-char hex and never stores plaintext owner_id
            assert row.author_id_hash == hash_parent_owner_id(raw_owner)
            assert len(row.author_id_hash) == 64
            assert raw_owner not in row.author_id_hash

            serialized_row = json.dumps(
                {
                    "author_id_hash": row.author_id_hash,
                    "source_post_id": row.source_post_id,
                    "origin_cluster_key": row.origin_cluster_key,
                    "raw_value": row.raw_value,
                    "conditions_json": row.conditions_json,
                    "raw_payload_json": row.raw_payload_json,
                },
                ensure_ascii=False,
            )
            for leaked in (
                raw_owner,
                "oSecretParentOpenId_998877",
                "138-1234-5678",
                "13812345678",
                "xian_mama88",
                "61010320110512123X",
                "202601010999",
                "987654321",
                "mom@test.cn",
            ):
                assert leaked not in serialized_row, f"Sensitive PII leaked to DB: {leaked}"

            assert "[已脱敏手机号]" in row.raw_payload_json["sanitized_note"]
            assert "[已脱敏微信号]" in row.raw_payload_json["sanitized_note"]
            assert "[已脱敏证件号]" in row.raw_payload_json["sanitized_note"]
            assert "[已脱敏考号]" in row.raw_payload_json["sanitized_note"]
            assert "note_pii_redacted" in row.validation_flags_json

    asyncio.run(_inspect_db())


def test_same_user_idempotency_no_neff_inflation_and_rate_limit(isolated_feedback_env) -> None:
    import asyncio

    client: TestClient = isolated_feedback_env["client"]
    session_factory = isolated_feedback_env["session_factory"]
    headers = _make_family_headers("wx:parent-repeat-user", isolated_feedback_env["secret"])

    # 1st submit: admitted 590
    r1 = client.post(
        "/api/v1/evidence/parent-feedback",
        headers=headers,
        json={
            "school_code": "010441",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 590,
        },
    )
    assert r1.status_code == 200
    assert r1.json()["updated"] is False

    # 2nd submit by same user on same (school, year, admission_type) with flipped outcome:
    # updates in-place instead of inserting a 2nd row, so N_eff never inflates.
    r2 = client.post(
        "/api/v1/evidence/parent-feedback",
        headers=headers,
        json={
            "school_code": "010441",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "rejected",
            "score": 584,
        },
    )
    assert r2.status_code == 200
    assert r2.json()["updated"] is True
    assert r2.json()["outcome_label"] == "未录滑档"

    async def _check_idempotency() -> None:
        async with session_factory() as session:
            raw_rows = list((await session.execute(select(RawAdmissionEvidence))).scalars().all())
            assert len(raw_rows) == 1
            assert raw_rows[0].numeric_min == 584.0
            assert raw_rows[0].metric_type == "individual_rejected"

            active_facts = list(
                (
                    await session.execute(
                        select(CalibratedAdmissionFact).where(
                            CalibratedAdmissionFact.school_code == "010441",
                            CalibratedAdmissionFact.effective_status != "superseded",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(active_facts) == 1
            assert active_facts[0].raw_post_count == 1
            assert active_facts[0].effective_independent_samples == 1.0

    asyncio.run(_check_idempotency())

    # 3rd, 4th, 5th submits (reaching hourly limit = 5) succeed
    for school_code in ("010444", "010531", "010448"):
        resp = client.post(
            "/api/v1/evidence/parent-feedback",
            headers=headers,
            json={
                "school_code": school_code,
                "reference_year": 2026,
                "admission_type": "统招",
                "outcome": "admitted",
                "score": 570,
            },
        )
        assert resp.status_code == 200

    # 6th submit within the same hour must be rate-limited (429)
    r6 = client.post(
        "/api/v1/evidence/parent-feedback",
        headers=headers,
        json={
            "school_code": "010440",
            "reference_year": 2026,
            "admission_type": "统招",
            "outcome": "admitted",
            "score": 575,
        },
    )
    assert r6.status_code == 429
    _assert_zero_engineering_jargon(r6.json())

    # Verify daily rate limit when submissions are spread across hours (>1h apart, within 24h)
    async def _check_daily_limit() -> None:
        async with session_factory() as session:
            base_time = datetime(2026, 8, 10, 1, 0, tzinfo=timezone.utc)
            daily_owner = "wx:parent-daily-limit-tester"
            schools = ("010441", "010444", "010531", "010448")
            for idx, sc in enumerate(schools):
                await submit_parent_feedback(
                    session,
                    daily_owner,
                    ParentFeedbackRequest(
                        school_code=sc,
                        reference_year=2026,
                        admission_type="统招",
                        outcome="admitted",
                        score=575,
                    ),
                    hourly_limit=5,
                    daily_limit=3,
                    now=base_time + timedelta(hours=idx * 2),
                ) if idx < 3 else None

            with pytest.raises(ParentFeedbackRateLimitError):
                await submit_parent_feedback(
                    session,
                    daily_owner,
                    ParentFeedbackRequest(
                        school_code="010440",
                        reference_year=2026,
                        admission_type="统招",
                        outcome="admitted",
                        score=575,
                    ),
                    hourly_limit=5,
                    daily_limit=3,
                    now=base_time + timedelta(hours=8),
                )

    asyncio.run(_check_daily_limit())


def test_multiple_parents_l2_bracketing_recalibrates_fact_and_touches_no_other_tables(
    isolated_feedback_env,
) -> None:
    import asyncio

    client: TestClient = isolated_feedback_env["client"]
    secret: str = isolated_feedback_env["secret"]
    session_factory = isolated_feedback_env["session_factory"]

    # Realistic 2026 640-scale scores around 曲江一中's historical rank (~10,830 => ~598-600)
    submissions = [
        ("wx:parent-alpha", "admitted", 602.0),
        ("wx:parent-beta", "admitted", 600.0),
        ("wx:parent-gamma", "rejected", 596.0),
        ("wx:parent-delta", "rejected", 598.0),
    ]

    for owner, outcome, score in submissions:
        resp = client.post(
            "/api/v1/evidence/parent-feedback",
            headers=_make_family_headers(owner, secret),
            json={
                "school_code": "010441",
                "school_name": "西安市曲江第一中学",
                "reference_year": 2026,
                "admission_type": "统招",
                "outcome": outcome,
                "score": score,
                "note": "家长真实分享",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["accepted"] is True
        assert body["message"] == DEFAULT_SUCCESS_MESSAGE
        assert body["privacy_notice"] == DEFAULT_PRIVACY_NOTICE
        _assert_zero_engineering_jargon(body)

    async def _verify_calibration_and_isolation() -> None:
        async with session_factory() as session:
            raw_rows = list(
                (
                    await session.execute(
                        select(RawAdmissionEvidence).where(
                            RawAdmissionEvidence.school_code == "010441",
                            RawAdmissionEvidence.source_platform == PARENT_FEEDBACK_PLATFORM,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(raw_rows) == 4
            assert all(r.source_tier == "L2" for r in raw_rows)
            assert all(r.author_type == "parent_student" for r in raw_rows)
            assert len({r.author_id_hash for r in raw_rows}) == 4
            assert {r.metric_type for r in raw_rows} == {
                "individual_admitted",
                "individual_rejected",
            }

            all_facts = list(
                (
                    await session.execute(
                        select(CalibratedAdmissionFact).where(
                            CalibratedAdmissionFact.school_code == "010441",
                            CalibratedAdmissionFact.reference_year == 2026,
                            CalibratedAdmissionFact.admission_type == "统招",
                        )
                    )
                )
                .scalars()
                .all()
            )
            active_facts = [f for f in all_facts if f.effective_status != "superseded"]
            superseded_facts = [f for f in all_facts if f.effective_status == "superseded"]
            assert len(active_facts) == 1
            assert len(superseded_facts) == 3

            fact = active_facts[0]
            assert fact.highest_evidence_tier == "L2"
            assert fact.raw_post_count == 4
            assert fact.effective_independent_samples == 4.0
            assert fact.independent_platform_count == 1
            assert fact.interval_low == 598.0
            assert fact.interval_high == 600.0
            assert fact.confidence_grade == "C_medium"
            assert fact.point_estimate is None

            # Other business tables must remain completely untouched
            assert (await session.scalar(select(func.count(DataFact.id)))) == 0
            assert (await session.scalar(select(func.count(OutcomeSample.id)))) == 0
            assert (await session.scalar(select(func.count(StudentProfile.id)))) == 0
            for table_name in Base.metadata.tables:
                if table_name in ("raw_admission_evidence", "calibrated_admission_fact"):
                    continue
                cnt = await session.scalar(text(f'SELECT COUNT(*) FROM "{table_name}"'))
                assert cnt == 0, f"Unexpected writes to business table {table_name}: {cnt}"

    asyncio.run(_verify_calibration_and_isolation())


def test_concurrent_rate_limit_and_same_key_first_submit_zero_500(
    isolated_feedback_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify B1: concurrent bursts cannot bypass 5/hour limit and same-key races return zero 500s."""
    import asyncio

    secret: str = isolated_feedback_env["secret"]
    session_factory = isolated_feedback_env["session_factory"]

    eight_schools = (
        "010441",
        "010444",
        "010531",
        "010448",
        "010440",
        "010102",
        "010118",
        "010103",
    )

    async def _run_http_concurrency() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as aclient:
            # 1) 8 concurrent requests across 8 different schools for the same user -> strictly 5x200 + 3x429
            burst_owner = "wx:parent-concurrent-burst"
            burst_headers = _make_family_headers(burst_owner, secret)
            burst_resps = await asyncio.gather(
                *[
                    aclient.post(
                        "/api/v1/evidence/parent-feedback",
                        headers=burst_headers,
                        json={
                            "school_code": sc,
                            "reference_year": 2026,
                            "admission_type": "统招",
                            "outcome": "admitted",
                            "score": 595,
                        },
                    )
                    for sc in eight_schools
                ]
            )
            burst_codes = [r.status_code for r in burst_resps]
            assert burst_codes.count(200) == 5, f"Expected 5x200, got {burst_codes}"
            assert burst_codes.count(429) == 3, f"Expected 3x429, got {burst_codes}"
            assert all(code in (200, 429) for code in burst_codes)
            for r in burst_resps:
                _assert_zero_engineering_jargon(r.json())

            # 2) 5 concurrent identical first-submits on the SAME (user, school, year, admission_type) -> 5x200, zero 500
            race_owner = "wx:parent-same-key-race"
            race_headers = _make_family_headers(race_owner, secret)
            race_resps = await asyncio.gather(
                *[
                    aclient.post(
                        "/api/v1/evidence/parent-feedback",
                        headers=race_headers,
                        json={
                            "school_code": "010441",
                            "reference_year": 2026,
                            "admission_type": "统招",
                            "outcome": "admitted",
                            "score": 600,
                        },
                    )
                    for _ in range(5)
                ]
            )
            race_codes = [r.status_code for r in race_resps]
            assert race_codes == [200, 200, 200, 200, 200], f"Expected all 200s, got {race_codes}"
            for r in race_resps:
                _assert_zero_engineering_jargon(r.json())

            # 3) Verify /data/consumer/school-options contract used by manual school picker returns 200 with objects
            opt_resp = await aclient.get(
                "/api/v1/data/consumer/school-options",
                params={"region": "西安", "reference_year": 2026, "band": "all"},
            )
            assert opt_resp.status_code == 200
            opt_body = opt_resp.json()
            assert isinstance(opt_body.get("schools"), list)
            if opt_body["schools"]:
                assert isinstance(opt_body["schools"][0], dict)
                assert "name" in opt_body["schools"][0]

        # Verify DB counts after HTTP concurrency
        async with session_factory() as session:
            burst_hash = hash_parent_owner_id(burst_owner)
            burst_rows = list(
                (
                    await session.execute(
                        select(RawAdmissionEvidence).where(
                            RawAdmissionEvidence.author_id_hash == burst_hash
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(burst_rows) == 5

            race_hash = hash_parent_owner_id(race_owner)
            race_rows = list(
                (
                    await session.execute(
                        select(RawAdmissionEvidence).where(
                            RawAdmissionEvidence.author_id_hash == race_hash
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(race_rows) == 1

    asyncio.run(_run_http_concurrency())

    # 4) Prove SQLite BEGIN IMMEDIATE serializes cross-connection concurrency even with in-process lock bypassed
    @asynccontextmanager
    async def _noop_lock(_author_hash: str):
        yield

    monkeypatch.setattr(parent_feedback_service, "_author_process_lock", _noop_lock)

    async def _run_db_level_concurrency() -> None:
        db_burst_owner = "wx:parent-sqlite-begin-immediate-burst"

        async def _submit_one(owner: str, school_code: str) -> str:
            async with session_factory() as s:
                try:
                    await submit_parent_feedback(
                        s,
                        owner,
                        ParentFeedbackRequest(
                            school_code=school_code,
                            reference_year=2026,
                            admission_type="统招",
                            outcome="admitted",
                            score=595,
                        ),
                    )
                    return "ok"
                except ParentFeedbackRateLimitError:
                    return "rate_limited"

        burst_outcomes = await asyncio.gather(
            *[_submit_one(db_burst_owner, sc) for sc in eight_schools]
        )
        assert burst_outcomes.count("ok") == 5, f"Expected 5 ok via BEGIN IMMEDIATE, got {burst_outcomes}"
        assert burst_outcomes.count("rate_limited") == 3

        db_race_owner = "wx:parent-sqlite-begin-immediate-same-key"
        race_outcomes = await asyncio.gather(
            *[_submit_one(db_race_owner, "010441") for _ in range(5)]
        )
        assert race_outcomes == ["ok"] * 5, f"Expected 5 ok via BEGIN IMMEDIATE, got {race_outcomes}"

        async with session_factory() as session:
            race_rows = list(
                (
                    await session.execute(
                        select(RawAdmissionEvidence).where(
                            RawAdmissionEvidence.author_id_hash == hash_parent_owner_id(db_race_owner)
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(race_rows) == 1

    asyncio.run(_run_db_level_concurrency())
