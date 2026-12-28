"""Isolated end-to-end tests for P1-2 pilot ingestion, Evaluation A stress test, and Evaluation B blind test."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.evidence_calibration import (
    PILOT_27_SCHOOLS,
    PILOT_BY_CODE,
    AdmissionType,
    AuthorType,
    ConfidenceGrade,
    ConflictStatus,
    EvidenceTier,
    ExternalSocialLeadRecord,
    MetricType,
    adapt_external_social_leads,
    load_pilot_dataset_bundle,
    render_pilot_markdown_report,
    resolve_pilot_school,
    run_evaluation_a,
    run_evaluation_b_blind_test,
    run_full_pilot_pipeline,
)
from app.services.evidence_calibration.pilot_blind_test import _assert_not_backend_var
from app.services.evidence_calibration.pilot_loader import default_repo_root
from app.services.school_library_service import school_identity


def test_pilot_27_schools_roster_identity_and_complete_evidence_loading():
    """Verify all 27 public schools (15 Beilin + 12 Lianhu) load with zero omission & real dirty samples preserved."""
    assert len(PILOT_27_SCHOOLS) == 27
    beilin = [s for s in PILOT_27_SCHOOLS if s.district == "碑林区"]
    lianhu = [s for s in PILOT_27_SCHOOLS if s.district == "莲湖区"]
    assert len(beilin) == 15
    assert len(lianhu) == 12

    # Verify SchoolLibraryService.school_identity reuse across all 27 schools
    for spec in PILOT_27_SCHOOLS:
        assert spec.school_id == school_identity("西安", spec.school_name, spec.school_code, spec.campus)

    # Verify cross-district metadata preserved for 西安高级中学 (010530)
    xg = PILOT_BY_CODE["010530"]
    assert xg.school_name == "西安高级中学"
    assert xg.district == "莲湖区"
    assert xg.plan_district == "未央区"

    bundle = load_pilot_dataset_bundle()
    assert len(bundle.score_rank_tables) == 2
    assert bundle.plan_summary.citywide_total_2025 == 47422
    assert bundle.plan_summary.citywide_total_2026 == 53849

    # Every one of the 27 schools must have 2025/2026 official L1 plans, >=1 2025 cutoff, and >=2 2026 social records
    codes = {s.school_code for s in PILOT_27_SCHOOLS}
    assert set(bundle.plan_summary.school_plans_2025.keys()) == codes
    assert set(bundle.plan_summary.school_plans_2026.keys()) == codes
    assert bundle.plan_summary.school_plans_2025["010530"]["plan_district"] == "未央区"
    assert bundle.plan_summary.school_plans_2026["010530"]["total"] == 735
    assert bundle.plan_summary.school_plans_2025["010530"]["total"] == 510

    hist_2025_codes = {
        ev.school_code for ev in bundle.historical_cutoff_evidence if ev.reference_year == 2025
    }
    assert hist_2025_codes == codes

    social_2026_by_code: dict[str, list[float]] = {c: [] for c in codes}
    d2g_2026_by_code: dict[str, list[float]] = {c: [] for c in codes}
    for ev in bundle.social_2026_evidence:
        if ev.school_code not in codes or ev.numeric_min is None:
            continue
        if ev.admission_type == AdmissionType.GENERAL and ev.source_tier != EvidenceTier.L4:
            social_2026_by_code[ev.school_code].append(ev.numeric_min)
        elif ev.admission_type == AdmissionType.DIRECTED_TO_GENERAL:
            d2g_2026_by_code[ev.school_code].append(ev.numeric_min)

    for code in codes:
        assert len(social_2026_by_code[code]) >= 2, f"Missing 2026 social coverage for {code}"

    # Verify real dirty/conflicting observations were preserved untouched in Layer 1
    assert 604.0 in social_2026_by_code["010102"]  # 西工大附中 outlier
    assert 592.0 in social_2026_by_code["010313"]  # 庆安高级中学 outlier
    assert 578.0 in social_2026_by_code["010131"]  # 八中 outlier
    assert 583.3 in social_2026_by_code["010106"]  # 含光中学 unified conflict
    assert 573.0 in d2g_2026_by_code["010106"]  # 含光中学 定转统/顺延 isolated
    assert 593.8 in social_2026_by_code["010145"]  # 六中分校 unified conflict
    assert 582.8 in d2g_2026_by_code["010145"]  # 六中分校 定转统/顺延 isolated
    assert {538.0, 536.8, 530.0}.issubset(set(social_2026_by_code["010306"]))  # 四十四中
    assert {531.1, 536.6}.issubset(set(social_2026_by_code["010305"]))  # 四十二中

    # Strict non-leakage check on blind_safe_evidence
    for ev in bundle.blind_safe_evidence:
        if ev.reference_year is not None and ev.reference_year >= 2026:
            assert ev.metric_type == MetricType.QUOTA
            assert ev.source_tier == EvidenceTier.L1


def test_external_social_and_platform_ai_lead_adapter_rules():
    """Verify platform AI retrieval enforces unsourced summary -> L4 and preserves verified URL recalls."""
    assert resolve_pilot_school("西高").school_code == "010530"
    assert resolve_pilot_school("庆安高中").school_code == "010313"
    assert resolve_pilot_school("44中").school_code == "010306"

    leads = [
        # Case 1: Platform AI summary without verified original post URL -> MUST force L4 & is_ai_summary_without_source=True
        ExternalSocialLeadRecord(
            lead_id="ai-unsourced-1",
            source_platform="platform_ai_assistant",
            retrieval_channel="platform_ai_search",
            ai_assistant_name="腾讯元宝",
            ai_summary_only=True,
            original_post_url=None,
            original_post_verified=False,
            author_type=AuthorType.UNKNOWN,
            claimed_tier=EvidenceTier.L2,
            has_primary_artifact=True,
            school_name_raw="西工大附中",
            reference_year=2026,
            reported_score=618.0,
            publish_time=datetime(2026, 8, 10, tzinfo=timezone.utc),
        ),
        # Case 2: Platform AI search WITH verified original post URL -> recall provenance recorded, cannot spoof L1
        ExternalSocialLeadRecord(
            lead_id="ai-recalled-verified-1",
            source_platform="xiaohongshu",
            retrieval_channel="platform_ai_search",
            ai_assistant_name="小红书AI",
            ai_summary_only=False,
            original_post_url="https://www.xiaohongshu.com/explore/verified_post_001",
            original_post_verified=True,
            author_handle="parent_2026_beilin",
            author_type=AuthorType.PARENT_STUDENT,
            claimed_tier=EvidenceTier.L1,  # Non-official cannot stay L1
            has_primary_artifact=True,
            school_name_raw="三中",
            reference_year=2026,
            reported_score=609.1,
            publish_time=datetime(2026, 8, 2, tzinfo=timezone.utc),
        ),
    ]

    adapted = adapt_external_social_leads(leads)
    assert len(adapted) == 2

    unsourced, verified = adapted[0], adapted[1]
    assert unsourced.school_code == "010102"
    assert unsourced.is_ai_summary_without_source is True
    assert unsourced.source_tier == EvidenceTier.L4
    assert unsourced.has_primary_artifact is False
    assert "ai_retrieval_without_verified_original_post" in unsourced.validation_flags_json

    assert verified.school_code == "010104"
    assert verified.is_ai_summary_without_source is False
    assert verified.source_tier == EvidenceTier.L2
    assert verified.conditions_json["recalled_by_ai_assistant"] == "小红书AI"


def test_backend_var_isolation_guard():
    """Verify the pilot pipeline refuses to touch any path inside backend/var."""
    repo_root = default_repo_root()
    with pytest.raises(ValueError, match="backend/var"):
        _assert_not_backend_var(repo_root / "backend" / "var" / "nextpath.db", repo_root)


@pytest.mark.asyncio
async def test_eval_a_cross_validation_adversarial_stress_and_real_school_behaviors(tmp_path: Path):
    """End-to-end Evaluation A in isolated SQLite (Alembic head): noise redlines + real school assertions."""
    bundle = load_pilot_dataset_bundle()
    eval_a = await run_evaluation_a(bundle, work_dir=tmp_path, use_alembic=True)

    assert eval_a["total_pilot_schools"] == 27
    assert eval_a["total_real_raw_evidence_ingested"] >= 200

    # 1. Adversarial noise redlines
    stress = eval_a["adversarial_stress_metrics"]
    assert stress["repost_copy_fold_rate"] >= 0.90
    assert stress["agency_filter_rate"] >= 0.90
    assert stress["repost_and_agency_combined_rate"] >= 0.90
    assert stress["ai_unsourced_isolation_rate"] == 1.0
    assert stress["stale_2025_isolation_rate"] >= 0.90
    assert stress["overall_noise_filtering_rate"] >= 0.90
    assert stress["l4_leakage_to_ab_count"] == 0
    assert stress["l4_leakage_to_any_supporting_count"] == 0

    # 2. Low-sample / conflict safety anchor 100% interception, while multi-platform consistent (>=3 platforms, L2>=1) reaches B_high
    assert eval_a["safety_anchor_interception_rate"] == 1.0
    assert eval_a["safety_anchor_allowed_count"] == 18

    by_code = {r["school_code"]: r for r in eval_a["school_results"]}
    assert len(by_code) == 27
    b_high_rows = [r for r in by_code.values() if r["confidence_grade"] == ConfidenceGrade.B_HIGH.value]
    non_b_rows = [r for r in by_code.values() if r["confidence_grade"] != ConfidenceGrade.B_HIGH.value]
    assert len(b_high_rows) == 18
    assert len(non_b_rows) == 9
    for r in b_high_rows:
        assert r["independent_platform_count"] >= 3
        assert r["effective_independent_samples"] >= 3.0
        assert r["conflict_status"] == ConflictStatus.CONSISTENT.value
        assert r["can_serve_as_safety_anchor"] is True
    for r in non_b_rows:
        assert r["can_serve_as_safety_anchor"] is False
        assert r["confidence_grade"] in (ConfidenceGrade.C_MEDIUM.value, ConfidenceGrade.D_LOW_LEAD.value)

    # 3. Typical real school behaviors
    # 3a. 西工大附中: 604.0 automatically rejected as statistical outlier
    nwpu = by_code["010102"]
    assert 604.0 in [o["score"] for o in nwpu["rejected_outliers"]]
    assert nwpu["conflict_status"] == ConflictStatus.CONSISTENT.value
    assert nwpu["interval_low"] == pytest.approx(623.3)
    assert nwpu["interval_high"] == pytest.approx(623.7)

    # 3b. 庆安高级中学: 592.0 automatically rejected as statistical outlier
    qingan = by_code["010313"]
    assert 592.0 in [o["score"] for o in qingan["rejected_outliers"]]
    assert qingan["conflict_status"] == ConflictStatus.CONSISTENT.value
    assert qingan["interval_low"] == pytest.approx(571.0)
    assert qingan["interval_high"] == pytest.approx(571.0)

    # 3c. 八中: 578.0 automatically rejected as statistical outlier
    bazhong = by_code["010131"]
    assert 578.0 in [o["score"] for o in bazhong["rejected_outliers"]]
    assert bazhong["interval_low"] == pytest.approx(589.6)

    # 3d. 三中 & 二十五中: multi-source convergent consistent
    sanzhong = by_code["010104"]
    assert sanzhong["conflict_status"] == ConflictStatus.CONSISTENT.value
    assert 609.0 <= sanzhong["interval_low"] <= sanzhong["interval_high"] <= 609.5

    erwu = by_code["010304"]
    assert erwu["conflict_status"] == ConflictStatus.CONSISTENT.value
    assert erwu["interval_low"] == pytest.approx(527.1)
    assert erwu["interval_high"] == pytest.approx(527.1)

    # 3e. 含光中学 & 六中分校: 统招 and 定转统 strictly isolated, never averaged together
    hanguang = by_code["010106"]
    assert hanguang["interval_low"] == pytest.approx(572.4)
    assert hanguang["interval_high"] == pytest.approx(572.4)
    assert 583.3 in [o["score"] for o in hanguang["rejected_outliers"]]
    assert hanguang["directed_to_general"] is not None
    assert hanguang["directed_to_general"]["raw_scores"] == [573.0]
    assert set(hanguang["directed_to_general"]["supporting_evidence_ids"]).isdisjoint(
        {e["evidence_id"] for e in hanguang["supporting_evidence"]}
    )

    liuzhong_fx = by_code["010145"]
    assert liuzhong_fx["interval_low"] == pytest.approx(585.9)
    assert liuzhong_fx["interval_high"] == pytest.approx(585.9)
    assert 593.8 in [o["score"] for o in liuzhong_fx["rejected_outliers"]]
    assert liuzhong_fx["directed_to_general"] is not None
    assert liuzhong_fx["directed_to_general"]["raw_scores"] == [582.8]
    assert set(liuzhong_fx["directed_to_general"]["supporting_evidence_ids"]).isdisjoint(
        {e["evidence_id"] for e in liuzhong_fx["supporting_evidence"]}
    )

    # 3f. 四十四中 & 四十二中 conflict handling
    sisi = by_code["010306"]
    assert 530.0 in [o["score"] for o in sisi["rejected_outliers"]]
    assert sisi["interval_low"] == pytest.approx(536.8)
    assert sisi["interval_high"] == pytest.approx(538.0)

    sier = by_code["010305"]
    assert sier["conflict_status"] == ConflictStatus.MINOR_SPREAD.value
    assert sier["interval_low"] == pytest.approx(531.1)
    assert sier["interval_high"] == pytest.approx(536.6)
    assert sier["directed_to_general"]["raw_scores"] == [536.3]


@pytest.mark.asyncio
async def test_eval_b_blind_test_zero_leakage_and_reproducibility(tmp_path: Path):
    """End-to-end Evaluation B: strict zero-leakage 2026 mask and deterministic reproducibility."""
    dir_run1 = tmp_path / "run1"
    dir_run2 = tmp_path / "run2"

    res1 = await run_full_pilot_pipeline(work_dir=dir_run1, use_alembic=False)
    res2 = await run_full_pilot_pipeline(work_dir=dir_run2, use_alembic=False)

    ev_b1 = res1["evaluation_b"]
    ev_b2 = res2["evaluation_b"]

    # Zero leakage verified at runtime in blind SQLite DB
    assert ev_b1["zero_leakage_verified"] is True
    assert ev_b1["leaked_2026_cutoff_rows_in_blind_db"] == 0
    assert len(ev_b1["school_rows"]) == 27

    # Benchmark & diagnostic blocks populated
    hc = ev_b1["high_consensus_benchmark_summary"]
    assert hc["count"] >= 20
    assert 0.0 <= hc["interval_hit_rate"] <= 1.0
    assert hc["median_ae_score"] is not None and hc["median_ae_score"] >= 0.0
    assert hc["median_ae_percentile_pp"] is not None and hc["median_ae_percentile_pp"] >= 0.0
    assert ev_b1["diagnostics"]["xian_gaoji_010530"]["plan_change_pct"] == pytest.approx(44.12, abs=0.1)
    assert len(ev_b1["diagnostics"]["scale_switch_820_to_640_density"]) == 3

    # Exact reproducibility across independent isolated runs
    assert ev_b1["high_consensus_benchmark_summary"] == ev_b2["high_consensus_benchmark_summary"]
    assert ev_b1["all_27_schools_summary"] == ev_b2["all_27_schools_summary"]
    assert render_pilot_markdown_report(res1) == render_pilot_markdown_report(res2)
