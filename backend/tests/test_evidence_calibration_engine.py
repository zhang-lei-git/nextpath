"""Comprehensive unit tests for the pure 5-step evidence cross-validation engine (P1-1).

Includes real Xi'an Beilin / Lianhu scenarios from P1-0 inventory plus all red-line rules.
"""

from datetime import datetime, timezone

from app.services.evidence_calibration import (
    AdmissionType,
    AuthorType,
    CalibrationConfig,
    CalibrationScope,
    ConfidenceGrade,
    ConflictStatus,
    CrossValidationContext,
    EffectiveStatus,
    EvidenceTier,
    HistoricalBaseline,
    MetricType,
    PeerSchoolConstraint,
    QuotaCapacityContext,
    RawEvidenceInput,
    ScoreBasis,
    ScoreRankPoint,
    ScoreRankTable,
    compute_fingerprint_similarity,
    run_cross_validation_engine,
)


def _xian_2026_640_table() -> ScoreRankTable:
    """Synthetic Xi'an 2026 640-scale score-rank curve for isolated testing."""
    return ScoreRankTable(
        year=2026,
        score_full_mark=640.0,
        total_candidates=70000,
        points=[
            ScoreRankPoint(score=630.0, cumulative_rank=400),
            ScoreRankPoint(score=623.0, cumulative_rank=1200),
            ScoreRankPoint(score=610.0, cumulative_rank=3500),
            ScoreRankPoint(score=598.0, cumulative_rank=7000),
            ScoreRankPoint(score=592.0, cumulative_rank=9000),
            ScoreRankPoint(score=585.0, cumulative_rank=11500),
            ScoreRankPoint(score=572.0, cumulative_rank=16500),
            ScoreRankPoint(score=560.0, cumulative_rank=21000),
            ScoreRankPoint(score=540.0, cumulative_rank=29000),
            ScoreRankPoint(score=500.0, cumulative_rank=44000),
        ],
    )


def _xian_2024_820_table() -> ScoreRankTable:
    """Synthetic Xi'an 2024 820-scale score-rank curve matching equivalent percentiles."""
    return ScoreRankTable(
        year=2024,
        score_full_mark=820.0,
        total_candidates=65000,
        points=[
            ScoreRankPoint(score=765.0, cumulative_rank=371),
            ScoreRankPoint(score=740.0, cumulative_rank=1114),
            ScoreRankPoint(score=705.0, cumulative_rank=6500),  # 10% -> maps to ~598 on 640 scale
            ScoreRankPoint(score=690.0, cumulative_rank=8357),  # ~12.86% -> maps to ~592 on 640 scale
            ScoreRankPoint(score=670.0, cumulative_rank=10679),
            ScoreRankPoint(score=640.0, cumulative_rank=15321),
            ScoreRankPoint(score=580.0, cumulative_rank=26929),
        ],
    )


def _make_evidence(
    ev_id: str,
    *,
    school_name: str = "西安市第三中学",
    school_code: str = "010103",
    district: str = "碑林区",
    score: float | None = 598.0,
    score_max: float | None = None,
    score_full_mark: float | None = 640.0,
    reference_year: int | None = 2026,
    admission_unit: str = "西安城六区",
    admission_type: AdmissionType = AdmissionType.GENERAL,
    metric_type: MetricType = MetricType.CUTOFF_SCORE,
    source_platform: str = "xiaohongshu",
    source_tier: EvidenceTier = EvidenceTier.L2,
    author_type: AuthorType = AuthorType.PARENT_STUDENT,
    author_id_hash: str | None = None,
    has_primary_artifact: bool = True,
    is_ai_summary_without_source: bool = False,
    origin_cluster_key: str | None = None,
    content_fingerprint: str | None = None,
    marketing_risk_score: float = 0.0,
    stale_repost_flag: bool = False,
    reported_rank: int | None = None,
    publish_time: datetime | None = None,
    conditions_json: dict | None = None,
    raw_payload_json: dict | None = None,
    score_basis: ScoreBasis = ScoreBasis.WITH_PE,
    raw_value: str | None = None,
) -> RawEvidenceInput:
    return RawEvidenceInput(
        id=ev_id,
        publish_time=publish_time or datetime(2026, 7, 25, 10, 0, tzinfo=timezone.utc),
        source_platform=source_platform,
        source_post_id=f"post-{ev_id}",
        author_id_hash=author_id_hash or f"author-{ev_id}",
        author_type=author_type,
        source_tier=source_tier,
        has_primary_artifact=has_primary_artifact,
        is_ai_summary_without_source=is_ai_summary_without_source,
        city="西安",
        admission_unit=admission_unit,
        district=district,
        school_name=school_name,
        school_code=school_code,
        reference_year=reference_year,
        batch="第二批次",
        admission_type=admission_type,
        metric_type=metric_type,
        raw_value=raw_value,
        numeric_min=score,
        numeric_max=score_max if score_max is not None else score,
        score_full_mark=score_full_mark,
        score_basis=score_basis,
        reported_rank=reported_rank,
        origin_cluster_key=origin_cluster_key,
        content_fingerprint=content_fingerprint,
        marketing_risk_score=marketing_risk_score,
        stale_repost_flag=stale_repost_flag,
        conditions_json=conditions_json or {},
        raw_payload_json=raw_payload_json or {},
    )


def test_four_source_high_consistency_xian_no3_and_no25_converges_narrow_interval():
    """P1-0 scenario: 四源高一致 (西安市第三中学 / 二十五中) -> narrow interval, zero outliers."""
    scope_no3 = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
        admission_type=AdmissionType.GENERAL,
        metric_type=MetricType.CUTOFF_SCORE,
    )
    evidences_4 = [
        _make_evidence("no3-1", school_name="西安市第三中学", school_code="010103", score=598.0, source_platform="xiaohongshu"),
        _make_evidence("no3-2", school_name="西安市第三中学", school_code="010103", score=598.2, source_platform="wechat_mp"),
        _make_evidence("no3-3", school_name="西安市第三中学", school_code="010103", score=598.5, source_platform="douyin"),
        _make_evidence("no3-4", school_name="西安市第三中学", school_code="010103", score=598.6, source_platform="zhihu"),
    ]
    res_4 = run_cross_validation_engine(
        scope_no3,
        evidences_4,
        CrossValidationContext(score_rank_tables=[_xian_2026_640_table()]),
    )
    assert res_4.conflict_status == ConflictStatus.CONSISTENT
    assert res_4.outlier_evidence_ids_json == []
    assert res_4.interval_low == 598.0
    assert res_4.interval_high == 598.6
    assert (res_4.interval_high - res_4.interval_low) < 1.0
    assert res_4.independent_platform_count == 4
    assert res_4.independent_cluster_count == 4
    # 4 independent platforms + L2>=1 + N_eff>=3.0 + consistent -> qualifies via multi-platform consensus B_high
    assert res_4.confidence_grade == ConfidenceGrade.B_HIGH
    assert res_4.point_estimate is not None
    assert 598.0 <= res_4.point_estimate <= 598.6
    assert res_4.can_enter_prediction_model is True
    assert res_4.can_serve_as_safety_anchor is True

    # Under legacy strict config (multi-platform consensus disabled), 4 L2 < 5 L2 stays C_medium
    res_4_strict = run_cross_validation_engine(
        scope_no3,
        evidences_4,
        CrossValidationContext(score_rank_tables=[_xian_2026_640_table()]),
        config=CalibrationConfig(enable_multiplatform_consensus_b_high=False),
    )
    assert res_4_strict.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert res_4_strict.point_estimate is None
    assert res_4_strict.can_enter_prediction_model is True
    assert res_4_strict.can_serve_as_safety_anchor is False

    # Only 2 independent platforms (<3) with L2<5 stays C_medium even under default config
    res_2 = run_cross_validation_engine(
        scope_no3,
        evidences_4[:2],
        CrossValidationContext(score_rank_tables=[_xian_2026_640_table()]),
    )
    assert res_2.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert res_2.point_estimate is None
    assert res_2.can_enter_prediction_model is True
    assert res_2.can_serve_as_safety_anchor is False

    # Adding 5th independent L2 source on 西安市第二十五中学 satisfies L2>=5 & platforms>=2 -> B_high
    scope_no25 = CalibrationScope(
        admission_unit="西安城六区",
        district="莲湖区",
        school_name="西安市第二十五中学",
        school_code="010225",
        reference_year=2026,
        admission_type=AdmissionType.GENERAL,
        metric_type=MetricType.CUTOFF_SCORE,
    )
    evidences_5 = [
        _make_evidence(f"no25-{i}", school_name="西安市第二十五中学", school_code="010225", district="莲湖区", score=561.0 + i * 0.2, source_platform=plat)
        for i, plat in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
    ]
    res_5 = run_cross_validation_engine(
        scope_no25,
        evidences_5,
        CrossValidationContext(score_rank_tables=[_xian_2026_640_table()]),
    )
    assert res_5.conflict_status == ConflictStatus.CONSISTENT
    assert res_5.confidence_grade == ConfidenceGrade.B_HIGH
    assert res_5.point_estimate is not None
    assert 561.0 <= res_5.point_estimate <= 561.8
    assert res_5.can_enter_prediction_model is True
    assert res_5.can_serve_as_safety_anchor is True
    assert res_5.rank_interval_low is not None and res_5.rank_interval_high is not None
    assert res_5.rank_interval_low <= res_5.rank_interval_high


def test_mixed_l2_and_l3_meets_b_high_threshold():
    """No L1: L2 >= 2 and N_eff >= 12 across >= 2 platforms reaches B_high."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    evidences = [
        _make_evidence("l2-1", score=598.0, source_tier=EvidenceTier.L2, source_platform="xiaohongshu"),
        _make_evidence("l2-2", score=598.5, source_tier=EvidenceTier.L2, source_platform="wechat_mp"),
        *[
            _make_evidence(
                f"l3-{i}",
                score=598.2 + (i % 3) * 0.2,
                source_tier=EvidenceTier.L3,
                has_primary_artifact=False,
                source_platform="douyin" if i % 2 == 0 else "zhihu",
            )
            for i in range(10)
        ],
    ]
    res = run_cross_validation_engine(scope, evidences)
    assert res.effective_independent_samples == 12.0
    assert res.confidence_grade == ConfidenceGrade.B_HIGH
    assert res.point_estimate is not None
    assert res.can_serve_as_safety_anchor is True


def test_single_source_extreme_outlier_rejected_nwpu_and_qingan():
    """P1-0 scenario: 单源极端离群 (西工大附中 623.3 vs 604.0; 庆安高中 592.0 vs 571.0)."""
    # 西工大附中
    scope_nwpu = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西北工业大学附属中学",
        school_code="010101",
        reference_year=2026,
    )
    nwpu_evidences = [
        _make_evidence("nwpu-1", school_name="西北工业大学附属中学", school_code="010101", score=623.0, source_platform="xiaohongshu"),
        _make_evidence("nwpu-2", school_name="西北工业大学附属中学", school_code="010101", score=623.3, source_platform="wechat_mp"),
        _make_evidence("nwpu-3", school_name="西北工业大学附属中学", school_code="010101", score=623.5, source_platform="douyin"),
        _make_evidence("nwpu-4", school_name="西北工业大学附属中学", school_code="010101", score=623.2, source_platform="zhihu"),
        _make_evidence("nwpu-5", school_name="西北工业大学附属中学", school_code="010101", score=623.4, source_platform="tieba"),
        _make_evidence("nwpu-outlier", school_name="西北工业大学附属中学", school_code="010101", score=604.0, source_platform="forum", source_tier=EvidenceTier.L3, has_primary_artifact=False),
    ]
    res_nwpu = run_cross_validation_engine(scope_nwpu, nwpu_evidences)
    assert "nwpu-outlier" in res_nwpu.outlier_evidence_ids_json
    assert "nwpu-outlier" not in res_nwpu.supporting_evidence_ids_json
    assert res_nwpu.interval_low >= 623.0
    assert res_nwpu.interval_high <= 623.5
    assert res_nwpu.confidence_grade == ConfidenceGrade.B_HIGH
    assert res_nwpu.point_estimate == 623.3

    # 庆安高中
    scope_qa = CalibrationScope(
        admission_unit="西安城六区",
        district="莲湖区",
        school_name="西安市庆安高级中学",
        school_code="010208",
        reference_year=2026,
    )
    qa_evidences = [
        _make_evidence("qa-1", school_name="西安市庆安高级中学", school_code="010208", district="莲湖区", score=591.8, source_platform="xiaohongshu"),
        _make_evidence("qa-2", school_name="西安市庆安高级中学", school_code="010208", district="莲湖区", score=592.0, source_platform="wechat_mp"),
        _make_evidence("qa-3", school_name="西安市庆安高级中学", school_code="010208", district="莲湖区", score=592.2, source_platform="douyin"),
        _make_evidence("qa-outlier", school_name="西安市庆安高级中学", school_code="010208", district="莲湖区", score=571.0, source_platform="forum", source_tier=EvidenceTier.L3, has_primary_artifact=False),
    ]
    res_qa = run_cross_validation_engine(scope_qa, qa_evidences)
    assert "qa-outlier" in res_qa.outlier_evidence_ids_json
    assert res_qa.interval_low >= 591.8
    assert res_qa.interval_high <= 592.2
    assert res_qa.conflict_status == ConflictStatus.CONSISTENT


def test_bimodal_split_hanguang_and_no6_branch_unattributable_and_attributable():
    """P1-0 scenario: 双峰口径冲突 (含光中学 572.4 vs 583.3; 六中分校 585.9 vs 593.8)."""
    # Case A: Unattributable bimodal split on 含光中学 -> NEVER average midpoint, widen interval & downgrade
    scope_hg = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市含光中学",
        school_code="010112",
        reference_year=2026,
    )
    hg_unattributable = [
        _make_evidence("hg-a1", school_name="西安市含光中学", school_code="010112", score=572.2, source_platform="xiaohongshu"),
        _make_evidence("hg-a2", school_name="西安市含光中学", school_code="010112", score=572.4, source_platform="wechat_mp"),
        _make_evidence("hg-a3", school_name="西安市含光中学", school_code="010112", score=572.6, source_platform="douyin"),
        _make_evidence("hg-b1", school_name="西安市含光中学", school_code="010112", score=583.1, source_platform="zhihu"),
        _make_evidence("hg-b2", school_name="西安市含光中学", school_code="010112", score=583.3, source_platform="tieba"),
        _make_evidence("hg-b3", school_name="西安市含光中学", school_code="010112", score=583.5, source_platform="forum"),
    ]
    res_hg = run_cross_validation_engine(scope_hg, hg_unattributable)
    assert res_hg.conflict_status == ConflictStatus.BIMODAL_SPLIT
    assert res_hg.point_estimate is None
    assert res_hg.interval_low == 572.2
    assert res_hg.interval_high == 583.5
    assert res_hg.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert res_hg.effective_status == EffectiveStatus.DOWNGRADED
    assert res_hg.can_enter_prediction_model is False
    assert res_hg.can_serve_as_safety_anchor is False

    # Case B: Unattributable bimodal split on 六中分校 (585.9 vs 593.8)
    scope_no6 = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第六中学分校",
        school_code="010116",
        reference_year=2026,
    )
    no6_evidences = [
        _make_evidence("no6-a1", school_name="西安市第六中学分校", school_code="010116", score=585.8, source_platform="xiaohongshu"),
        _make_evidence("no6-a2", school_name="西安市第六中学分校", school_code="010116", score=585.9, source_platform="wechat_mp"),
        _make_evidence("no6-b1", school_name="西安市第六中学分校", school_code="010116", score=593.7, source_platform="douyin"),
        _make_evidence("no6-b2", school_name="西安市第六中学分校", school_code="010116", score=593.8, source_platform="zhihu"),
    ]
    res_no6 = run_cross_validation_engine(scope_no6, no6_evidences)
    assert res_no6.conflict_status == ConflictStatus.BIMODAL_SPLIT
    assert res_no6.point_estimate is None
    assert res_no6.interval_low == 585.8
    assert res_no6.interval_high == 593.8
    assert res_no6.can_serve_as_safety_anchor is False

    # Case C: Attributable sub-track (统招 vs 定转统) -> cleanly split out mismatched sub-track!
    hg_attributable = [
        _make_evidence("hg-d1", school_name="西安市含光中学", school_code="010112", score=572.4, source_platform="xiaohongshu", conditions_json={"sub_track": "定转统"}),
        _make_evidence("hg-d2", school_name="西安市含光中学", school_code="010112", score=572.6, source_platform="wechat_mp", conditions_json={"sub_track": "定转统"}),
        _make_evidence("hg-g1", school_name="西安市含光中学", school_code="010112", score=583.1, source_platform="douyin", conditions_json={"sub_track": "统招"}),
        _make_evidence("hg-g2", school_name="西安市含光中学", school_code="010112", score=583.3, source_platform="zhihu", conditions_json={"sub_track": "统招"}),
        _make_evidence("hg-g3", school_name="西安市含光中学", school_code="010112", score=583.5, source_platform="tieba", conditions_json={"sub_track": "统招"}),
    ]
    res_split = run_cross_validation_engine(scope_hg, hg_attributable)
    assert res_split.conflict_status == ConflictStatus.CONSISTENT
    assert set(res_split.outlier_evidence_ids_json) == {"hg-d1", "hg-d2"}
    assert res_split.interval_low >= 583.1
    assert res_split.interval_high <= 583.5


def test_origin_cluster_folding_20_reposts_equals_one_cluster():
    """20 reposts sharing one origin cluster (or >0.75 similar fingerprint) fold to 1 cluster."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    platforms = ["xiaohongshu", "douyin", "wechat_mp", "zhihu", "tieba"]
    # 20 reposts across 5 platforms sharing the same origin screenshot cluster
    reposts = [
        _make_evidence(
            f"repost-{i}",
            score=598.0,
            source_platform=platforms[i % len(platforms)],
            source_tier=EvidenceTier.L2 if i == 0 else EvidenceTier.L3,
            origin_cluster_key="screenshot-hash-abc123",
        )
        for i in range(20)
    ]
    res = run_cross_validation_engine(scope, reposts)
    assert res.raw_post_count == 20
    assert res.independent_cluster_count == 1
    assert res.independent_platform_count == 1
    assert res.effective_independent_samples == 1.0
    assert res.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res.can_enter_prediction_model is False
    assert res.can_serve_as_safety_anchor is False
    assert res.point_estimate is None

    # Fingerprint similarity (> 0.75) folding without explicit origin_cluster_key
    fp_base = "2026年西安城六区碑林区西安市第三中学统招录取线598分截图实录"
    fp_near = "2026年西安城六区碑林区西安市第三中学统招录取线598分截图实录版"
    assert compute_fingerprint_similarity(fp_base, fp_near) > 0.75
    near_dups = [
        _make_evidence("fp-1", score=598.0, source_platform="xiaohongshu", content_fingerprint=fp_base),
        _make_evidence("fp-2", score=598.0, source_platform="douyin", content_fingerprint=fp_near),
        # Same author duplicate post
        _make_evidence("fp-3", score=598.0, source_platform="xiaohongshu", author_id_hash="author-fp-1", content_fingerprint="totally-different-caption-text-xyz"),
    ]
    res_fp = run_cross_validation_engine(scope, near_dups)
    assert res_fp.independent_cluster_count == 1
    assert res_fp.effective_independent_samples == 1.0


def test_single_cluster_dominance_over_50_percent_caps_grade():
    """If 1 propagation cluster dominates >50% of raw posts, cannot achieve B_high."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    # 10 reposts in cluster-A + 4 independent L2 posts -> 5 L2 clusters total, but cluster-A is 10/14 = 71.4% > 50%
    evidences = [
        *[
            _make_evidence(f"dom-{i}", score=598.0, source_platform="xiaohongshu", origin_cluster_key="viral-cluster-A")
            for i in range(10)
        ],
        _make_evidence("ind-1", score=598.1, source_platform="wechat_mp"),
        _make_evidence("ind-2", score=598.2, source_platform="douyin"),
        _make_evidence("ind-3", score=598.0, source_platform="zhihu"),
        _make_evidence("ind-4", score=598.3, source_platform="tieba"),
    ]
    res = run_cross_validation_engine(scope, evidences)
    assert res.independent_cluster_count == 5
    assert res.confidence_grade == ConfidenceGrade.C_MEDIUM
    assert res.effective_status == EffectiveStatus.DOWNGRADED
    assert res.can_enter_prediction_model is False
    assert res.point_estimate is None
    assert res.can_serve_as_safety_anchor is False
    assert res.step_audit_log_json[1]["details"]["single_cluster_dominance_exceeded"] is True


def test_ai_summary_without_source_isolated_as_l4_zero_weight():
    """Platform AI summary without source is forced to L4, weight 0, never counted."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    ai_only = [
        _make_evidence(
            f"ai-{i}",
            score=598.0,
            source_platform=f"ai_search_{i}",
            source_tier=EvidenceTier.L2,
            is_ai_summary_without_source=True,
        )
        for i in range(6)
    ]
    res = run_cross_validation_engine(scope, ai_only)
    assert res.highest_evidence_tier == EvidenceTier.L4
    assert res.effective_independent_samples == 0.0
    assert res.independent_cluster_count == 0
    assert res.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res.can_enter_prediction_model is False
    assert all(upd.effective_tier == EvidenceTier.L4 for upd in res.evidence_updates)
    assert all("isolated_ai_summary_without_source" in upd.validation_flags for upd in res.evidence_updates)


def test_marketing_risk_downweighted_cannot_satisfy_threshold_alone():
    """High marketing_risk_score / suspected agency capped <= 0.1 and cannot reach B/C alone."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    agency_posts = [
        _make_evidence(
            f"agency-{i}",
            score=599.0,
            source_platform="douyin" if i % 2 == 0 else "xiaohongshu",
            source_tier=EvidenceTier.L2,
            author_type=AuthorType.AGENCY_SUSPECTED,
            marketing_risk_score=0.85,
        )
        for i in range(15)
    ]
    res = run_cross_validation_engine(scope, agency_posts)
    assert res.effective_independent_samples <= 1.5  # 15 * <=0.1
    assert res.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res.can_enter_prediction_model is False
    assert res.can_serve_as_safety_anchor is False
    assert res.point_estimate is None


def test_missing_core_scope_rejected_in_step1():
    """Samples missing region, year, admission_type, or score_full_mark are filtered out."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    bad_evidences = [
        _make_evidence("bad-region", admission_unit=""),
        _make_evidence("bad-year", reference_year=None),
        _make_evidence("bad-type", admission_type=AdmissionType.UNKNOWN),
        _make_evidence("bad-fullmark", score_full_mark=None),
        _make_evidence("bad-value", score=None),
    ]
    res = run_cross_validation_engine(scope, bad_evidences)
    assert res.independent_cluster_count == 0
    assert res.effective_independent_samples == 0.0
    assert res.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res.can_enter_prediction_model is False
    assert res.step_audit_log_json[0]["details"]["missing_scope_count"] == 5


def test_cross_scale_820_to_640_normalization_and_no_raw_mixing():
    """Xi'an 820 -> 640 normalized via score-rank tables; forbidden without tables."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    # Mix of 2026 640-scale evidence (~598.0) and verified 2024 820-scale evidence (705.0 -> 10% -> ~598.0)
    mixed_evidences = [
        _make_evidence("m-640-1", score=598.0, score_full_mark=640.0, reference_year=2026, source_platform="xiaohongshu"),
        _make_evidence("m-640-2", score=598.5, score_full_mark=640.0, reference_year=2026, source_platform="wechat_mp"),
        _make_evidence("m-820-1", score=705.0, score_full_mark=820.0, reference_year=2024, source_platform="douyin"),
    ]
    # 1. WITH both 820 and 640 score-rank tables -> 705.0 (820) maps to ~598.0 (640), NEVER raw average (633.8)!
    ctx_with_tables = CrossValidationContext(
        target_score_full_mark=640.0,
        score_rank_tables=[_xian_2026_640_table(), _xian_2024_820_table()],
    )
    res_ok = run_cross_validation_engine(scope, mixed_evidences, ctx_with_tables)
    assert res_ok.independent_cluster_count == 3
    assert res_ok.interval_low >= 597.5
    assert res_ok.interval_high <= 599.0
    assert res_ok.step_audit_log_json[0]["details"]["cross_scale_converted_count"] == 1

    # 2. WITHOUT score-rank tables -> 820-scale sample is strictly rejected, never mixed raw!
    ctx_no_tables = CrossValidationContext(target_score_full_mark=640.0)
    res_no_table = run_cross_validation_engine(scope, mixed_evidences, ctx_no_tables)
    assert res_no_table.independent_cluster_count == 2
    assert "m-820-1" not in res_no_table.supporting_evidence_ids_json
    assert res_no_table.interval_high <= 599.0
    upd_820 = next(u for u in res_no_table.evidence_updates if u.evidence_id == "m-820-1")
    assert "incompatible_score_full_mark_no_rank_table" in upd_820.validation_flags


def test_stale_repost_detection_downgrades_to_l4():
    """Old-year cutoffs repackaged as current year are flagged stale_repost_flag and downgraded to L4."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    ctx = CrossValidationContext(
        target_score_full_mark=640.0,
        historical_baselines=[
            HistoricalBaseline(reference_year=2024, cutoff_score=705.0, score_full_mark=820.0),
            HistoricalBaseline(reference_year=2025, cutoff_score=582.0, score_full_mark=640.0),
        ],
    )
    evidences = [
        # Valid 2026 reports around 598
        _make_evidence("ok-1", score=598.0, source_platform="xiaohongshu"),
        _make_evidence("ok-2", score=598.2, source_platform="wechat_mp"),
        # Stale repost 1: claims 2026 but pastes 2024's 820-scale score 705.0
        _make_evidence("stale-old-scale", score=705.0, score_full_mark=820.0, reference_year=2026, source_platform="douyin", has_primary_artifact=False),
        # Stale repost 2: claims 2026 on 640 scale, matches 2025's exact 582.0 without artifact while 2026 consensus is 598
        _make_evidence("stale-same-scale", score=582.0, score_full_mark=640.0, reference_year=2026, source_platform="zhihu", has_primary_artifact=False),
        # Stale repost 3: published in July 2025 but tagged reference_year=2026
        _make_evidence("stale-pubdate", score=595.0, reference_year=2026, source_platform="tieba", publish_time=datetime(2025, 7, 26, tzinfo=timezone.utc)),
    ]
    res = run_cross_validation_engine(scope, evidences, ctx)
    assert res.independent_cluster_count == 2
    assert set(res.supporting_evidence_ids_json) == {"ok-1", "ok-2"}
    upd_map = {u.evidence_id: u for u in res.evidence_updates}
    for stale_id in ("stale-old-scale", "stale-same-scale", "stale-pubdate"):
        assert upd_map[stale_id].stale_repost_flag is True
        assert upd_map[stale_id].effective_tier == EvidenceTier.L4


def test_admitted_and_rejected_bracketing_interval():
    """Admitted low quantile forms upper bound, rejected high quantile forms lower bound."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="莲湖区",
        school_name="西安市第一中学",
        school_code="010201",
        reference_year=2026,
        admission_type=AdmissionType.GENERAL,
        metric_type=MetricType.CUTOFF_SCORE,
    )
    evidences = [
        # Admitted students: 612, 610.5, 609.0
        _make_evidence("adm-1", school_name="西安市第一中学", school_code="010201", score=612.0, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="xiaohongshu"),
        _make_evidence("adm-2", school_name="西安市第一中学", school_code="010201", score=610.5, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="wechat_mp"),
        _make_evidence("adm-3", school_name="西安市第一中学", school_code="010201", score=609.0, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="douyin"),
        # Rejected students: 605.0, 606.5, 607.5
        _make_evidence("rej-1", school_name="西安市第一中学", school_code="010201", score=605.0, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="zhihu"),
        _make_evidence("rej-2", school_name="西安市第一中学", school_code="010201", score=606.5, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="tieba"),
        _make_evidence("rej-3", school_name="西安市第一中学", school_code="010201", score=607.5, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="forum"),
    ]
    res = run_cross_validation_engine(
        scope,
        evidences,
        CrossValidationContext(score_rank_tables=[_xian_2026_640_table()]),
    )
    assert res.interval_low == 607.5
    assert res.interval_high == 609.0
    assert res.conflict_status == ConflictStatus.CONSISTENT
    assert res.confidence_grade == ConfidenceGrade.B_HIGH
    assert res.point_estimate == 608.25
    assert res.can_enter_prediction_model is True
    assert res.can_serve_as_safety_anchor is True


def test_l1_official_takes_absolute_precedence_over_social_media():
    """L1 official evidence yields A_official and isolates conflicting social media."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    evidences = [
        _make_evidence(
            "official-1",
            score=598.0,
            source_platform="official_portal",
            source_tier=EvidenceTier.L1,
            author_type=AuthorType.OFFICIAL,
        ),
        *[
            _make_evidence(
                f"rumor-{i}",
                score=582.0,
                source_platform=f"social-{i}",
                source_tier=EvidenceTier.L3,
                has_primary_artifact=False,
            )
            for i in range(6)
        ],
    ]
    res = run_cross_validation_engine(scope, evidences)
    assert res.confidence_grade == ConfidenceGrade.A_OFFICIAL
    assert res.effective_status == EffectiveStatus.ACTIVE
    assert res.point_estimate == 598.0
    assert res.interval_low == 598.0
    assert res.interval_high == 598.0
    assert res.can_enter_prediction_model is True
    assert res.can_serve_as_safety_anchor is True
    assert len(res.outlier_evidence_ids_json) == 6


def test_four_way_baseline_checks_skipped_explicitly_and_frozen_anomaly_circuit_breaker():
    """Missing baselines record skipped_no_baseline; multiple baseline failures trigger frozen_anomaly."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    clean_evidences = [
        _make_evidence(f"ok-{i}", score=598.0 + i * 0.1, source_platform=p, reported_rank=7000)
        for i, p in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
    ]

    # 1. No baselines provided -> all 4 checks explicitly record skipped_no_baseline (never silent passed)
    res_no_ctx = run_cross_validation_engine(scope, clean_evidences)
    assert set(res_no_ctx.cross_validation_checks_json.keys()) == {
        "score_rank_consistency",
        "inter_school_hierarchy",
        "historical_rank_trend",
        "quota_capacity_conservation",
    }
    for check in res_no_ctx.cross_validation_checks_json.values():
        assert check["status"] == "skipped_no_baseline"

    # 2. All 4 baselines consistent -> all 4 checks pass, B_high & safety anchor allowed
    good_ctx = CrossValidationContext(
        target_score_full_mark=640.0,
        score_rank_tables=[_xian_2026_640_table()],
        peer_school_hierarchy=[
            PeerSchoolConstraint(peer_school_name="西北工业大学附属中学", relation="higher_than_target", peer_score=623.3, peer_rank=1200),
            PeerSchoolConstraint(peer_school_name="西安市第二十五中学", relation="lower_than_target", peer_score=561.0, peer_rank=20500),
        ],
        historical_baselines=[
            HistoricalBaseline(reference_year=2025, cutoff_rank=6800, cutoff_percentile=6800 / 70000),
            HistoricalBaseline(reference_year=2024, cutoff_rank=7200, cutoff_percentile=7200 / 70000),
        ],
        quota_capacity_context=QuotaCapacityContext(
            planned_quota=450,
            expected_rank_floor=5000,
            expected_rank_ceiling=9500,
        ),
    )
    res_good = run_cross_validation_engine(scope, clean_evidences, good_ctx)
    for name, check in res_good.cross_validation_checks_json.items():
        assert check["status"] == "passed", f"{name} expected passed, got {check}"
    assert res_good.confidence_grade == ConfidenceGrade.B_HIGH
    assert res_good.can_enter_prediction_model is True
    assert res_good.can_serve_as_safety_anchor is True

    # 3. Severe anomaly: bogus score 628.0 with bogus reported_rank 18000 violates all 4 checks -> frozen_anomaly!
    bogus_evidences = [
        _make_evidence(f"bad-{i}", score=628.0, source_platform=p, reported_rank=18000)
        for i, p in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
    ]
    res_frozen = run_cross_validation_engine(scope, bogus_evidences, good_ctx)
    assert res_frozen.effective_status == EffectiveStatus.FROZEN_ANOMALY
    assert res_frozen.conflict_status == ConflictStatus.FROZEN_ANOMALY
    assert res_frozen.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res_frozen.can_enter_prediction_model is False
    assert res_frozen.can_serve_as_safety_anchor is False
    assert res_frozen.point_estimate is None
    assert res_frozen.confidence_score == 0.0
    failed_count = sum(
        1 for c in res_frozen.cross_validation_checks_json.values() if c["status"] == "failed"
    )
    assert failed_count >= 3


def test_inverted_admitted_rejected_bracket_marks_major_conflict():
    """When rejected high score exceeds admitted low score, conflict is flagged and blocked."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="莲湖区",
        school_name="西安市第一中学",
        school_code="010201",
        reference_year=2026,
    )
    evidences = [
        _make_evidence("adm-1", school_name="西安市第一中学", school_code="010201", score=602.0, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="xiaohongshu"),
        _make_evidence("adm-2", school_name="西安市第一中学", school_code="010201", score=603.0, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="wechat_mp"),
        _make_evidence("rej-1", school_name="西安市第一中学", school_code="010201", score=608.0, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="douyin"),
        _make_evidence("rej-2", school_name="西安市第一中学", school_code="010201", score=609.0, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="zhihu"),
    ]
    res = run_cross_validation_engine(scope, evidences)
    assert res.conflict_status == ConflictStatus.MAJOR_CONFLICT
    assert res.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res.can_enter_prediction_model is False
    assert res.can_serve_as_safety_anchor is False
    assert res.point_estimate is None


def test_simhash_fingerprint_folding_and_engine_determinism():
    """64-bit hex SimHash similarity > 0.75 folds clusters; engine output is deterministic."""
    fp1 = "0123456789abcdef"
    fp2 = "0123456789abcdee"  # 1 bit different -> similarity 63/64 = 0.984 > 0.75
    assert compute_fingerprint_similarity(fp1, fp2) > 0.95

    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    evidences = [
        _make_evidence("sh-1", score=598.0, source_platform="xiaohongshu", content_fingerprint=fp1),
        _make_evidence("sh-2", score=598.2, source_platform="douyin", content_fingerprint=fp2),
        _make_evidence("sh-3", score=598.4, source_platform="wechat_mp", content_fingerprint="fedcba9876543210"),
    ]
    res1 = run_cross_validation_engine(scope, evidences)
    res2 = run_cross_validation_engine(scope, evidences)
    assert res1.independent_cluster_count == 2
    assert res1.model_dump(exclude={"calibrated_at"}) == res2.model_dump(exclude={"calibrated_at"})


# ---------------------------------------------------------------------------
# DeepSeek Cross-Review Blocker (B1-B4) & Non-blocking (N2-N7) Regression Tests
# ---------------------------------------------------------------------------


def test_b1_reputation_tag_without_or_with_numeric_values_never_crashes_or_enters_model():
    """B1: REPUTATION_TAG with no numeric value does not raise AssertionError and never enters numeric model."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
        admission_type=AdmissionType.UNKNOWN,
        metric_type=MetricType.REPUTATION_TAG,
    )
    evidences_no_num = [
        _make_evidence(
            "rep-1",
            score=None,
            score_full_mark=None,
            admission_type=AdmissionType.UNKNOWN,
            metric_type=MetricType.REPUTATION_TAG,
            raw_value="管理严格",
            source_platform="xiaohongshu",
        ),
        _make_evidence(
            "rep-2",
            score=None,
            score_full_mark=None,
            admission_type=AdmissionType.UNKNOWN,
            metric_type=MetricType.REPUTATION_TAG,
            raw_value="管理严格",
            source_platform="zhihu",
        ),
    ]
    res = run_cross_validation_engine(
        scope,
        evidences_no_num,
        CrossValidationContext(score_rank_tables=[_xian_2026_640_table()]),
    )
    assert res.point_estimate is None
    assert res.interval_low is None and res.interval_high is None
    assert res.can_enter_prediction_model is False
    assert res.can_serve_as_safety_anchor is False
    assert res.applicability_conditions_json["reputation_tag_summary"] == {"管理严格": 2}
    for check in res.cross_validation_checks_json.values():
        assert check["status"] == "skipped_no_baseline"

    # Even if numeric values are present on REPUTATION_TAG, it stays qualitative and out of numeric model
    evidences_with_num = [
        _make_evidence(
            f"rep-num-{i}",
            score=92.0,
            score_full_mark=100.0,
            admission_type=AdmissionType.UNKNOWN,
            metric_type=MetricType.REPUTATION_TAG,
            raw_value="口碑良好",
            source_platform=plat,
        )
        for i, plat in enumerate(["xiaohongshu", "zhihu", "douyin", "wechat_mp", "tieba"])
    ]
    res_num = run_cross_validation_engine(scope, evidences_with_num)
    assert res_num.point_estimate is None
    assert res_num.can_enter_prediction_model is False
    assert res_num.can_serve_as_safety_anchor is False


def test_b2_cutoff_rank_not_misread_as_score_in_step4():
    """B2: Valid CUTOFF_RANK evidence with target ScoreRankTable passes rank baselines and reaches B_high."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
        admission_type=AdmissionType.GENERAL,
        metric_type=MetricType.CUTOFF_RANK,
    )
    evidences = [
        _make_evidence(
            f"rank-{i}",
            score=None,
            score_full_mark=None,
            metric_type=MetricType.CUTOFF_RANK,
            reported_rank=7000 + i * 20,
            source_platform=plat,
        )
        for i, plat in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
    ]
    ctx = CrossValidationContext(
        target_score_full_mark=640.0,
        score_rank_tables=[_xian_2026_640_table()],
        peer_school_hierarchy=[
            PeerSchoolConstraint(peer_school_name="西北工业大学附属中学", relation="higher_than_target", peer_rank=1200, peer_score=623.3),
            PeerSchoolConstraint(peer_school_name="西安市第二十五中学", relation="lower_than_target", peer_rank=20500, peer_score=561.0),
        ],
        historical_baselines=[
            HistoricalBaseline(reference_year=2025, cutoff_rank=6900, cutoff_percentile=6900 / 70000),
            HistoricalBaseline(reference_year=2024, cutoff_rank=7100, cutoff_percentile=7100 / 70000),
        ],
        quota_capacity_context=QuotaCapacityContext(
            planned_quota=450,
            expected_rank_floor=5000,
            expected_rank_ceiling=9500,
        ),
    )
    res = run_cross_validation_engine(scope, evidences, ctx)
    assert res.cross_validation_checks_json["score_rank_consistency"]["status"] == "skipped_no_baseline"
    assert res.cross_validation_checks_json["inter_school_hierarchy"]["status"] == "passed"
    assert res.cross_validation_checks_json["historical_rank_trend"]["status"] == "passed"
    assert res.cross_validation_checks_json["quota_capacity_conservation"]["status"] == "passed"
    assert res.confidence_grade == ConfidenceGrade.B_HIGH
    assert res.effective_status == EffectiveStatus.ACTIVE
    assert res.can_enter_prediction_model is True
    assert res.can_serve_as_safety_anchor is True
    assert res.rank_interval_low == 7000
    assert res.rank_interval_high == 7080


def test_b3_l1_official_reconciles_individual_bracketing_conflicts():
    """B3: L1 with inverted/contradicting L2 individual cases blocks A_official anchor & isolates outliers."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    # Inverted bracket (rejected 608/609 > admitted 602/603) alongside L1=598
    evidences_inverted = [
        _make_evidence(
            "official-1",
            score=598.0,
            source_platform="official_portal",
            source_tier=EvidenceTier.L1,
            author_type=AuthorType.OFFICIAL,
        ),
        _make_evidence("adm-1", score=602.0, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="xiaohongshu"),
        _make_evidence("adm-2", score=603.0, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="wechat_mp"),
        _make_evidence("rej-1", score=608.0, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="douyin"),
        _make_evidence("rej-2", score=609.0, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="zhihu"),
    ]
    res_bad = run_cross_validation_engine(scope, evidences_inverted)
    assert res_bad.conflict_status == ConflictStatus.MAJOR_CONFLICT
    assert res_bad.confidence_grade != ConfidenceGrade.A_OFFICIAL
    assert res_bad.can_serve_as_safety_anchor is False
    assert res_bad.can_enter_prediction_model is False
    assert set(res_bad.supporting_evidence_ids_json) == {"official-1"}
    assert set(res_bad.outlier_evidence_ids_json) == {"adm-1", "adm-2", "rej-1", "rej-2"}
    assert res_bad.effective_independent_samples == 1.0

    # Consistent individual cases alongside L1=598 still confirm A_official + safety anchor
    evidences_consistent = [
        _make_evidence(
            "official-1",
            score=598.0,
            source_platform="official_portal",
            source_tier=EvidenceTier.L1,
            author_type=AuthorType.OFFICIAL,
        ),
        _make_evidence("adm-ok", score=600.0, metric_type=MetricType.INDIVIDUAL_ADMITTED, source_platform="xiaohongshu"),
        _make_evidence("rej-ok", score=596.5, metric_type=MetricType.INDIVIDUAL_REJECTED, source_platform="douyin"),
    ]
    res_ok = run_cross_validation_engine(scope, evidences_consistent)
    assert res_ok.confidence_grade == ConfidenceGrade.A_OFFICIAL
    assert res_ok.can_serve_as_safety_anchor is True
    assert res_ok.outlier_evidence_ids_json == []


def test_b4_agency_or_non_official_cannot_abuse_l1_tier():
    """B4: AGENCY_SUSPECTED / high marketing risk tagged L1 is downgraded, capped <= 0.1, blocked from A_official."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    agency_l1 = [
        _make_evidence(
            "fake-l1-agency",
            score=598.0,
            source_platform="douyin",
            source_tier=EvidenceTier.L1,
            author_type=AuthorType.AGENCY_SUSPECTED,
            marketing_risk_score=0.95,
        )
    ]
    res = run_cross_validation_engine(scope, agency_l1)
    assert res.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res.effective_status == EffectiveStatus.DOWNGRADED
    assert res.can_enter_prediction_model is False
    assert res.can_serve_as_safety_anchor is False
    assert res.point_estimate is None
    assert res.effective_independent_samples <= 0.1
    upd = res.evidence_updates[0]
    assert upd.effective_tier == EvidenceTier.L3
    assert "downgraded_invalid_l1_marketing" in upd.validation_flags

    # Non-official parent mistakenly tagged L1 is downgraded to L2 (cannot yield A_official alone)
    parent_l1 = [
        _make_evidence(
            "non-official-l1",
            score=598.0,
            source_platform="xiaohongshu",
            source_tier=EvidenceTier.L1,
            author_type=AuthorType.PARENT_STUDENT,
            has_primary_artifact=True,
        )
    ]
    res_parent = run_cross_validation_engine(scope, parent_l1)
    assert res_parent.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res_parent.evidence_updates[0].effective_tier == EvidenceTier.L2
    assert "downgraded_non_official_l1" in res_parent.evidence_updates[0].validation_flags


def test_n2_scope_mismatch_isolated_in_pure_engine():
    """N2: Cross-year same-scale and mismatched metric_type evidence are rejected in Step 1."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
        admission_type=AdmissionType.GENERAL,
        metric_type=MetricType.CUTOFF_SCORE,
    )
    evidences = [
        _make_evidence("ok-1", score=598.0, source_platform="xiaohongshu"),
        _make_evidence("ok-2", score=598.2, source_platform="wechat_mp"),
        # 2024 same-scale (640) leaked into 2026 scope -> rejected
        _make_evidence("old-2024", score=598.0, score_full_mark=640.0, reference_year=2024, source_platform="douyin"),
        # CUTOFF_RANK leaked into CUTOFF_SCORE scope -> rejected
        _make_evidence("wrong-metric", score=None, score_full_mark=None, reported_rank=7000, metric_type=MetricType.CUTOFF_RANK, source_tier=EvidenceTier.L1, author_type=AuthorType.OFFICIAL, source_platform="official_portal"),
    ]
    res = run_cross_validation_engine(scope, evidences)
    assert set(res.supporting_evidence_ids_json) == {"ok-1", "ok-2"}
    assert res.independent_cluster_count == 2
    assert res.confidence_grade == ConfidenceGrade.C_MEDIUM
    upd_map = {u.evidence_id: u for u in res.evidence_updates}
    assert "scope_mismatch_reference_year" in upd_map["old-2024"].validation_flags
    assert "scope_mismatch_metric_type" in upd_map["wrong-metric"].validation_flags


def test_n3_quota_capacity_requires_real_bounds_and_uses_containment():
    """N3: Bare planned_quota skips check instead of vacuum-passing; partial overlap fails/warns."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )
    evidences = [
        _make_evidence(f"ok-{i}", score=598.0 + i * 0.1, source_platform=plat)
        for i, plat in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
    ]
    # Bare planned_quota without cumulative quota or floor/ceiling -> skipped_no_baseline
    res_bare = run_cross_validation_engine(
        scope,
        evidences,
        CrossValidationContext(
            score_rank_tables=[_xian_2026_640_table()],
            quota_capacity_context=QuotaCapacityContext(planned_quota=400),
        ),
    )
    assert res_bare.cross_validation_checks_json["quota_capacity_conservation"]["status"] == "skipped_no_baseline"

    # Wide interval [572, 598] -> rank [7000, 16500] extends way beyond ceiling=9000 -> failed under containment
    wide_evidences = [
        _make_evidence("w-1", score=572.0, source_platform="xiaohongshu"),
        _make_evidence("w-2", score=572.2, source_platform="wechat_mp"),
        _make_evidence("w-3", score=598.0, source_platform="douyin"),
        _make_evidence("w-4", score=598.2, source_platform="zhihu"),
    ]
    res_wide = run_cross_validation_engine(
        scope,
        wide_evidences,
        CrossValidationContext(
            score_rank_tables=[_xian_2026_640_table()],
            quota_capacity_context=QuotaCapacityContext(
                planned_quota=400, expected_rank_floor=5000, expected_rank_ceiling=9000
            ),
        ),
    )
    assert res_wide.cross_validation_checks_json["quota_capacity_conservation"]["status"] == "failed"


def test_n5_n6_n7_author_spam_zero_weight_and_mixed_score_basis():
    """N5: Same-author spam folded before cluster median; N6: Zero-weight tier excluded; N7: mixed score_basis blocks anchor."""
    scope = CalibrationScope(
        admission_unit="西安城六区",
        district="碑林区",
        school_name="西安市第三中学",
        school_code="010103",
        reference_year=2026,
    )

    # N5: Author A spams 10 posts at 598.0; Author B posts 1 at 580.0; Author C posts 1 at 580.0 in same cluster
    # With author-folded median, distinct authors are [598.0, 580.0, 580.0] -> median is 580.0 (not 598.0!)
    spam_cluster = [
        *[
            _make_evidence(
                f"spam-{i}",
                score=598.0,
                author_id_hash="spammer-A",
                origin_cluster_key="shared-cluster",
                source_platform="xiaohongshu",
            )
            for i in range(10)
        ],
        _make_evidence("honest-b", score=580.0, author_id_hash="author-B", origin_cluster_key="shared-cluster", source_platform="douyin"),
        _make_evidence("honest-c", score=580.0, author_id_hash="author-C", origin_cluster_key="shared-cluster", source_platform="wechat_mp"),
    ]
    res_spam = run_cross_validation_engine(scope, spam_cluster)
    assert res_spam.independent_cluster_count == 1
    assert res_spam.interval_low is not None and res_spam.interval_high is not None
    assert 575.0 <= (res_spam.interval_low + res_spam.interval_high) / 2.0 <= 585.0

    # N6: Custom zero-weight config excludes L2 from N_eff and grading
    zero_cfg = CalibrationConfig(
        tier_estimation_weights={
            EvidenceTier.L1: 1.0,
            EvidenceTier.L2: 0.0,
            EvidenceTier.L3: 0.35,
            EvidenceTier.L4: 0.0,
        }
    )
    five_l2 = [
        _make_evidence(f"zl2-{i}", score=598.0, source_platform=plat)
        for i, plat in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
    ]
    res_zero = run_cross_validation_engine(scope, five_l2, config=zero_cfg)
    assert res_zero.effective_independent_samples == 0.0
    assert res_zero.confidence_grade == ConfidenceGrade.D_LOW_LEAD
    assert res_zero.can_enter_prediction_model is False

    # N7: Mixed score_basis (RAW + WITH_BONUS) blocks safety anchor even with 5 L2 sources
    mixed_basis_ev = [
        _make_evidence(
            f"mb-{i}",
            score=598.0,
            source_platform=plat,
            score_basis=ScoreBasis.RAW if i < 3 else ScoreBasis.WITH_BONUS,
        )
        for i, plat in enumerate(["xiaohongshu", "wechat_mp", "douyin", "zhihu", "tieba"])
    ]
    res_mb = run_cross_validation_engine(scope, mixed_basis_ev)
    assert res_mb.applicability_conditions_json["mixed_score_basis"] is True
    assert res_mb.can_serve_as_safety_anchor is False


