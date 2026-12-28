"""Pure 5-step automatic cross-validation engine for two-layer admission evidence.

Zero database dependencies. Deterministic given identical inputs and configuration.

Pipeline:
  Step 1: Scope normalization & anti-pollution filtering
  Step 2: Origin propagation cluster folding & effective independent samples (N_eff)
  Step 3: Multimodal split detection, robust estimation & admitted/rejected bracketing
  Step 4: Four-way horizontal & vertical baseline consistency cross-validation
  Step 5: Deterministic conflict arbitration, A/B/C/D grading & anomaly circuit breaker
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import re
from statistics import median
from typing import Iterable, Sequence

from app.services.evidence_calibration.schemas import (
    AdmissionType,
    AuthorType,
    CalibratedFactOutput,
    CalibrationScope,
    ConfidenceGrade,
    ConflictStatus,
    CrossValidationCheckResult,
    CrossValidationContext,
    EffectiveStatus,
    EvidenceNormalizationUpdate,
    EvidenceTier,
    HistoricalBaseline,
    MetricType,
    RawEvidenceInput,
    ScoreBasis,
    ScoreRankTable,
    StepAuditEntry,
)

ENGINE_VERSION = "evidence_calibration_v1"

TIER_ORDER: dict[EvidenceTier, int] = {
    EvidenceTier.L1: 1,
    EvidenceTier.L2: 2,
    EvidenceTier.L3: 3,
    EvidenceTier.L4: 4,
}

SCORE_METRICS: set[MetricType] = {
    MetricType.CUTOFF_SCORE,
    MetricType.INDIVIDUAL_ADMITTED,
    MetricType.INDIVIDUAL_REJECTED,
    MetricType.CONTRACT_THRESHOLD,
    MetricType.MOCK_SCORE_TO_RANK,
}

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{16}$")


@dataclass(frozen=True)
class CalibrationConfig:
    """Tunable, immutable thresholds for the 5-step cross-validation engine."""

    tier_estimation_weights: dict[EvidenceTier, float] = field(
        default_factory=lambda: {
            EvidenceTier.L1: 1.0,
            EvidenceTier.L2: 1.0,
            EvidenceTier.L3: 0.35,
            EvidenceTier.L4: 0.0,
        }
    )
    marketing_risk_threshold: float = 0.60
    marketing_weight_cap: float = 0.10
    fingerprint_similarity_threshold: float = 0.75
    max_single_cluster_share: float = 0.50
    stale_score_tolerance: float = 0.50
    stale_current_divergence_min: float = 5.0

    # Sufficiency thresholds for B_high without L1
    general_b_high_l2_min: int = 5
    general_b_high_mixed_l2_min: int = 2
    general_b_high_mixed_n_eff_min: float = 12.0
    other_b_high_l2_min: int = 3
    other_b_high_mixed_l2_min: int = 2
    other_b_high_mixed_n_eff_min: float = 8.0
    b_high_min_platforms: int = 2

    # Multi-platform strong-consensus B_high path for cities without official L1 per-school cutoffs
    enable_multiplatform_consensus_b_high: bool = True
    multiplatform_consensus_b_high_l2_min: int = 1
    multiplatform_consensus_b_high_platforms_min: int = 3
    multiplatform_consensus_b_high_n_eff_min: float = 3.0


@dataclass
class _NormalizedEvidence:
    raw: RawEvidenceInput
    effective_tier: EvidenceTier
    estimation_weight: float
    n_eff_contribution: float
    is_marketing_capped: bool
    stale_repost_flag: bool
    excluded_reason: str | None = None
    value: float | None = None
    value_low: float | None = None
    value_high: float | None = None
    normalized_rank: int | None = None
    normalized_percentile: float | None = None
    converted_from_scale: float | None = None
    flags: list[str] = field(default_factory=list)


@dataclass
class _PropagationCluster:
    cluster_id: str
    members: list[_NormalizedEvidence]
    origin_platform: str
    highest_tier: EvidenceTier
    value: float | None
    value_low: float | None
    value_high: float | None
    estimation_weight: float
    n_eff_contribution: float
    is_marketing_only: bool
    metric_type: MetricType
    sub_track_tag: str | None = None
    normalized_rank: int | None = None
    normalized_percentile: float | None = None


# ---------------------------------------------------------------------------
# Pure numeric, fingerprint & score-rank table helpers
# ---------------------------------------------------------------------------


def _normalize_text_for_shingles(text: str) -> str:
    cleaned = re.sub(r"\s+", "", text.strip().lower())
    return cleaned


def compute_fingerprint_similarity(fp_a: str | None, fp_b: str | None) -> float:
    """Compute similarity in [0, 1] between two content fingerprints."""
    if not fp_a or not fp_b:
        return 0.0
    a = fp_a.strip()
    b = fp_b.strip()
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if _HEX64_RE.match(a) and _HEX64_RE.match(b):
        xor_val = int(a, 16) ^ int(b, 16)
        hamming = xor_val.bit_count()
        return 1.0 - hamming / 64.0
    na = _normalize_text_for_shingles(a)
    nb = _normalize_text_for_shingles(b)
    if len(na) < 6 or len(nb) < 6:
        return 0.0
    shingles_a = {na[i : i + 2] for i in range(len(na) - 1)}
    shingles_b = {nb[i : i + 2] for i in range(len(nb) - 1)}
    union = shingles_a | shingles_b
    if not union:
        return 0.0
    return len(shingles_a & shingles_b) / len(union)


def _find_score_rank_table(
    tables: Sequence[ScoreRankTable],
    *,
    year: int | None,
    score_full_mark: float | None,
) -> ScoreRankTable | None:
    if not tables or score_full_mark is None:
        return None
    # Exact match on year and full mark first
    for table in tables:
        if year is not None and table.year == year and abs(table.score_full_mark - score_full_mark) <= 1.0:
            if table.points:
                return table
    # Fallback: closest year with same full mark
    candidates = [
        table
        for table in tables
        if table.points and abs(table.score_full_mark - score_full_mark) <= 1.0
    ]
    if not candidates:
        return None
    if year is None:
        return candidates[0]
    candidates.sort(key=lambda t: abs(t.year - year))
    return candidates[0]


def _score_to_rank_and_percentile(table: ScoreRankTable, score: float) -> tuple[int, float | None]:
    pts = sorted(table.points, key=lambda p: (-p.score, p.cumulative_rank))
    total = table.total_candidates or max(p.cumulative_rank for p in pts)

    def _pct(rank: int, p_override: float | None = None) -> float | None:
        if p_override is not None:
            return round(max(0.0, min(1.0, p_override)), 6)
        if total and total > 0:
            return round(max(0.0, min(1.0, rank / total)), 6)
        return None

    if score >= pts[0].score:
        return pts[0].cumulative_rank, _pct(pts[0].cumulative_rank, pts[0].percentile)
    if score <= pts[-1].score:
        return pts[-1].cumulative_rank, _pct(pts[-1].cumulative_rank, pts[-1].percentile)

    for hi, lo in zip(pts, pts[1:]):
        if lo.score <= score <= hi.score:
            if abs(hi.score - lo.score) < 1e-9:
                return hi.cumulative_rank, _pct(hi.cumulative_rank, hi.percentile)
            frac = (hi.score - score) / (hi.score - lo.score)
            rank = max(1, round(hi.cumulative_rank + frac * (lo.cumulative_rank - hi.cumulative_rank)))
            if hi.percentile is not None and lo.percentile is not None:
                pct = hi.percentile + frac * (lo.percentile - hi.percentile)
                return rank, round(max(0.0, min(1.0, pct)), 6)
            return rank, _pct(rank)
    return pts[-1].cumulative_rank, _pct(pts[-1].cumulative_rank, pts[-1].percentile)


def _rank_or_percentile_to_score(
    table: ScoreRankTable,
    *,
    rank: int | None = None,
    percentile: float | None = None,
) -> float | None:
    if not table.points:
        return None
    pts = sorted(table.points, key=lambda p: (p.cumulative_rank, -p.score))
    total = table.total_candidates or max(p.cumulative_rank for p in pts)

    if percentile is not None:
        # Map percentile using point percentiles or rank/total
        def _pt_pct(p) -> float:
            if p.percentile is not None:
                return p.percentile
            return p.cumulative_rank / total if total > 0 else 0.0

        if percentile <= _pt_pct(pts[0]):
            return round(pts[0].score, 2)
        if percentile >= _pt_pct(pts[-1]):
            return round(pts[-1].score, 2)
        for lo_r, hi_r in zip(pts, pts[1:]):
            p0, p1 = _pt_pct(lo_r), _pt_pct(hi_r)
            if p0 <= percentile <= p1:
                if abs(p1 - p0) < 1e-12:
                    return round(lo_r.score, 2)
                frac = (percentile - p0) / (p1 - p0)
                return round(lo_r.score + frac * (hi_r.score - lo_r.score), 2)

    if rank is not None:
        if rank <= pts[0].cumulative_rank:
            return round(pts[0].score, 2)
        if rank >= pts[-1].cumulative_rank:
            return round(pts[-1].score, 2)
        for lo_r, hi_r in zip(pts, pts[1:]):
            if lo_r.cumulative_rank <= rank <= hi_r.cumulative_rank:
                if hi_r.cumulative_rank == lo_r.cumulative_rank:
                    return round(lo_r.score, 2)
                frac = (rank - lo_r.cumulative_rank) / (hi_r.cumulative_rank - lo_r.cumulative_rank)
                return round(lo_r.score + frac * (hi_r.score - lo_r.score), 2)
    return None


def _weighted_quantile(values: Sequence[float], weights: Sequence[float], q: float) -> float:
    pairs = sorted(zip(values, weights), key=lambda pair: pair[0])
    total_w = sum(max(w, 0.0) for _, w in pairs)
    if total_w <= 0:
        return float(median(values))
    target = q * total_w
    cumulative = 0.0
    for idx, (val, w) in enumerate(pairs):
        cumulative += max(w, 0.0)
        if cumulative >= target:
            if abs(cumulative - target) < 1e-12 and idx + 1 < len(pairs) and q == 0.5:
                return (val + pairs[idx + 1][0]) / 2.0
            return float(val)
    return float(pairs[-1][0])


def _weighted_median(values: Sequence[float], weights: Sequence[float]) -> float:
    return _weighted_quantile(values, weights, 0.5)


def _compute_mad_and_iqr(values: Sequence[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    if len(values) == 1:
        return 0.0, 0.0
    med = float(median(values))
    mad = float(median([abs(v - med) for v in values]))
    ordered = sorted(values)
    q25 = _linear_percentile(ordered, 0.25)
    q75 = _linear_percentile(ordered, 0.75)
    iqr = max(0.0, q75 - q25)
    return mad, iqr


def _linear_percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


def _extract_raw_bounds(ev: RawEvidenceInput) -> tuple[float | None, float | None, float | None]:
    lo = ev.numeric_min
    hi = ev.numeric_max
    if lo is None and hi is None and ev.metric_type == MetricType.CUTOFF_RANK and ev.reported_rank is not None:
        lo = float(ev.reported_rank)
        hi = float(ev.reported_rank)
    if lo is None and hi is None:
        return None, None, None
    if lo is None:
        lo = hi
    if hi is None:
        hi = lo
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi, (lo + hi) / 2.0


def _infer_target_full_mark(
    scope: CalibrationScope,
    evidences: Sequence[RawEvidenceInput],
    context: CrossValidationContext,
) -> float | None:
    if context.target_score_full_mark is not None:
        return context.target_score_full_mark
    for table in context.score_rank_tables:
        if table.year == scope.reference_year:
            return table.score_full_mark
    # Prefer L1 current-year evidence full mark
    for ev in evidences:
        if (
            ev.source_tier == EvidenceTier.L1
            and ev.reference_year == scope.reference_year
            and ev.score_full_mark
            and ev.score_full_mark > 0
        ):
            return ev.score_full_mark
    # Majority vote of current-year non-L4 evidence
    counts: dict[float, int] = defaultdict(int)
    for ev in evidences:
        if (
            not ev.is_ai_summary_without_source
            and ev.source_tier != EvidenceTier.L4
            and ev.reference_year == scope.reference_year
            and ev.score_full_mark
            and ev.score_full_mark > 0
        ):
            counts[float(ev.score_full_mark)] += 1
    if counts:
        return max(counts.items(), key=lambda item: item[1])[0]
    for ev in evidences:
        if ev.score_full_mark and ev.score_full_mark > 0:
            return float(ev.score_full_mark)
    return None


def _is_stale_repost_candidate(
    ev: RawEvidenceInput,
    raw_val: float,
    scope: CalibrationScope,
    target_full_mark: float | None,
    recent_baselines: Sequence[HistoricalBaseline],
    peer_same_scale_values: Sequence[float],
    config: CalibrationConfig,
) -> tuple[bool, str | None]:
    if ev.stale_repost_flag:
        return True, "stale_repost_pre_flagged"
    if ev.source_tier == EvidenceTier.L1:
        return False, None
    # Published strictly before target year (or before June of target year for cutoff lines)
    if ev.publish_time is not None and ev.reference_year == scope.reference_year:
        if ev.publish_time.year < scope.reference_year:
            return True, f"stale_repost_published_in_{ev.publish_time.year}"
        if (
            scope.metric_type in (MetricType.CUTOFF_SCORE, MetricType.CUTOFF_RANK)
            and ev.publish_time.year == scope.reference_year
            and ev.publish_time.month < 6
        ):
            return True, "stale_repost_published_before_exam_season"

    if not recent_baselines or ev.reference_year != scope.reference_year:
        return False, None

    payload_text = str(ev.raw_payload_json or "") + " " + str(ev.conditions_json or "")
    for baseline in recent_baselines:
        if baseline.cutoff_score is None:
            continue
        if abs(raw_val - baseline.cutoff_score) > config.stale_score_tolerance:
            continue

        # Case 1: Old baseline was on a different full mark (e.g., 820 vs target 640),
        # and this post claims target year with that exact old score!
        if (
            target_full_mark is not None
            and baseline.score_full_mark is not None
            and abs(baseline.score_full_mark - target_full_mark) > 1.0
        ):
            return True, f"stale_repost_matches_{baseline.reference_year}_old_scale_cutoff"

        # Case 2: Raw payload/conditions explicitly mention the old year without primary artifact
        if (
            not ev.has_primary_artifact
            and str(baseline.reference_year) in payload_text
            and str(scope.reference_year) not in payload_text
        ):
            return True, f"stale_repost_payload_mentions_{baseline.reference_year}"

        # Case 3: Matches old year's exact baseline while deviating strongly from current-year peers
        if not ev.has_primary_artifact and len(peer_same_scale_values) >= 2:
            peer_med = float(median(peer_same_scale_values))
            if abs(peer_med - baseline.cutoff_score) >= config.stale_current_divergence_min:
                return True, f"stale_repost_matches_{baseline.reference_year}_diverges_from_current"

    return False, None


def _extract_sub_track_tag(ev: RawEvidenceInput) -> str | None:
    if ev.conditions_json:
        for key in ("sub_track", "admission_sub_type", "track", "program_type"):
            val = ev.conditions_json.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    if ev.admission_type != AdmissionType.UNKNOWN:
        return ev.admission_type.value
    return None


def _highest_tier(tiers: Iterable[EvidenceTier]) -> EvidenceTier:
    best = EvidenceTier.L4
    for tier in tiers:
        if TIER_ORDER[tier] < TIER_ORDER[best]:
            best = tier
    return best


def _earliest_platform(members: Sequence[_NormalizedEvidence]) -> str:
    def _sort_key(item: _NormalizedEvidence) -> tuple[int, datetime]:
        dt = item.raw.publish_time or item.raw.capture_time
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (TIER_ORDER[item.effective_tier], dt)

    ordered = sorted(members, key=_sort_key)
    return ordered[0].raw.source_platform


# ---------------------------------------------------------------------------
# Step 1..5 Main Engine Entry Point
# ---------------------------------------------------------------------------


def run_cross_validation_engine(
    scope: CalibrationScope,
    evidences: Sequence[RawEvidenceInput],
    context: CrossValidationContext | None = None,
    *,
    fact_version: str = "v1",
    config: CalibrationConfig | None = None,
) -> CalibratedFactOutput:
    """Execute the pure 5-step evidence cross-validation and calibration pipeline."""
    cfg = config or CalibrationConfig()
    ctx = context or CrossValidationContext()
    audit_log: list[StepAuditEntry] = []

    target_full_mark = _infer_target_full_mark(scope, evidences, ctx)
    target_rank_table = _find_score_rank_table(
        ctx.score_rank_tables, year=scope.reference_year, score_full_mark=target_full_mark
    )
    recent_baselines = [
        b
        for b in ctx.historical_baselines
        if (scope.reference_year - 3) <= b.reference_year <= (scope.reference_year - 1)
    ]

    # Collect current-year same-scale non-AI values for stale-repost peer reference
    peer_same_scale_values: list[float] = []
    for ev in evidences:
        if (
            not ev.is_ai_summary_without_source
            and ev.source_tier != EvidenceTier.L4
            and ev.reference_year == scope.reference_year
            and (
                target_full_mark is None
                or (ev.score_full_mark is not None and abs(ev.score_full_mark - target_full_mark) <= 1.0)
            )
        ):
            _, _, mid = _extract_raw_bounds(ev)
            if mid is not None and (target_full_mark is None or mid <= target_full_mark):
                peer_same_scale_values.append(mid)

    # =======================================================================
    # STEP 1: Scope normalization & anti-pollution filtering
    # =======================================================================
    normalized_items: list[_NormalizedEvidence] = []
    filtered_out: list[_NormalizedEvidence] = []
    score_bases_seen: set[ScoreBasis] = set()
    cross_scale_converted_count = 0
    ai_isolated_count = 0
    stale_flagged_count = 0
    marketing_capped_count = 0
    missing_scope_count = 0
    scope_mismatch_count = 0

    allowed_metrics = (
        {
            MetricType.CUTOFF_SCORE,
            MetricType.INDIVIDUAL_ADMITTED,
            MetricType.INDIVIDUAL_REJECTED,
        }
        if scope.metric_type == MetricType.CUTOFF_SCORE
        else {scope.metric_type}
    )

    for ev in evidences:
        flags = list(ev.validation_flags_json)
        effective_tier = ev.source_tier
        stale_flag = ev.stale_repost_flag

        # 1a. AI summary without source -> force L4, weight 0, never counted
        if ev.is_ai_summary_without_source:
            effective_tier = EvidenceTier.L4
            flags.append("isolated_ai_summary_without_source")
            ai_isolated_count += 1
            filtered_out.append(
                _NormalizedEvidence(
                    raw=ev,
                    effective_tier=EvidenceTier.L4,
                    estimation_weight=0.0,
                    n_eff_contribution=0.0,
                    is_marketing_capped=False,
                    stale_repost_flag=stale_flag,
                    excluded_reason="isolated_ai_summary_without_source",
                    flags=sorted(set(flags)),
                )
            )
            continue

        # 1b. Core scope completeness check (region, year, admission_type, full_mark, value)
        missing_reasons: list[str] = []
        if not (ev.admission_unit and ev.admission_unit.strip()):
            missing_reasons.append("missing_admission_unit")
        if ev.reference_year is None or not (2015 <= ev.reference_year <= 2035):
            missing_reasons.append("missing_reference_year")
        if ev.metric_type != MetricType.REPUTATION_TAG and ev.admission_type == AdmissionType.UNKNOWN:
            missing_reasons.append("missing_admission_type")
        if ev.metric_type in SCORE_METRICS and (ev.score_full_mark is None or ev.score_full_mark <= 0):
            missing_reasons.append("missing_score_full_mark")

        raw_lo, raw_hi, raw_mid = _extract_raw_bounds(ev)
        if ev.metric_type != MetricType.REPUTATION_TAG and raw_mid is None:
            missing_reasons.append("missing_numeric_value")

        if missing_reasons:
            flags.extend(["rejected_missing_core_scope", *missing_reasons])
            missing_scope_count += 1
            filtered_out.append(
                _NormalizedEvidence(
                    raw=ev,
                    effective_tier=effective_tier,
                    estimation_weight=0.0,
                    n_eff_contribution=0.0,
                    is_marketing_capped=False,
                    stale_repost_flag=stale_flag,
                    excluded_reason=",".join(missing_reasons),
                    flags=sorted(set(flags)),
                )
            )
            continue

        # 1b-2. Scope consistency isolation (N2): ensure evidence matches target CalibrationScope
        mismatch_reasons: list[str] = []
        if ev.admission_unit.strip() != scope.admission_unit.strip():
            mismatch_reasons.append("admission_unit")
        if scope.school_code and ev.school_code and ev.school_code.strip() != scope.school_code.strip():
            mismatch_reasons.append("school_code")
        elif not (scope.school_code and ev.school_code) and ev.school_name.strip() != scope.school_name.strip():
            mismatch_reasons.append("school_name")
        if (ev.campus or "").strip() != (scope.campus or "").strip():
            mismatch_reasons.append("campus")
        if ev.batch.strip() != scope.batch.strip():
            mismatch_reasons.append("batch")
        if ev.metric_type not in allowed_metrics:
            mismatch_reasons.append("metric_type")
        if scope.metric_type != MetricType.REPUTATION_TAG and ev.admission_type != scope.admission_type:
            mismatch_reasons.append("admission_type")
        if ev.reference_year != scope.reference_year:
            is_cross_scale_candidate = (
                ev.metric_type in SCORE_METRICS
                and scope.metric_type in SCORE_METRICS
                and target_full_mark is not None
                and ev.score_full_mark is not None
                and abs(ev.score_full_mark - target_full_mark) > 1.0
            )
            if not is_cross_scale_candidate:
                mismatch_reasons.append("reference_year")

        if mismatch_reasons:
            flags.extend(["rejected_scope_mismatch", *(f"scope_mismatch_{r}" for r in mismatch_reasons)])
            scope_mismatch_count += 1
            filtered_out.append(
                _NormalizedEvidence(
                    raw=ev,
                    effective_tier=effective_tier,
                    estimation_weight=0.0,
                    n_eff_contribution=0.0,
                    is_marketing_capped=False,
                    stale_repost_flag=stale_flag,
                    excluded_reason="scope_mismatch:" + ",".join(mismatch_reasons),
                    flags=sorted(set(flags)),
                )
            )
            continue

        # 1b-3. Enforce author_type <-> source_tier L1 consistency & anti-marketing L1 gate (B4)
        effective_marketing_risk = ev.marketing_risk_score
        if ev.author_type == AuthorType.AGENCY_SUSPECTED:
            effective_marketing_risk = max(effective_marketing_risk, cfg.marketing_risk_threshold + 0.05)

        if effective_tier == EvidenceTier.L1:
            if effective_marketing_risk >= cfg.marketing_risk_threshold:
                effective_tier = EvidenceTier.L3
                flags.append("downgraded_invalid_l1_marketing")
            elif ev.author_type != AuthorType.OFFICIAL:
                effective_tier = EvidenceTier.L2 if ev.has_primary_artifact else EvidenceTier.L3
                flags.append("downgraded_non_official_l1")

        # 1c. Impossible score above declared full mark (e.g. 820-era number pasted into 640 full mark)
        if raw_hi is not None and ev.metric_type in SCORE_METRICS and ev.score_full_mark and raw_hi > ev.score_full_mark:
            stale_flag = True
            effective_tier = EvidenceTier.L4
            flags.append("score_exceeds_declared_full_mark")
            stale_flagged_count += 1
            filtered_out.append(
                _NormalizedEvidence(
                    raw=ev,
                    effective_tier=EvidenceTier.L4,
                    estimation_weight=0.0,
                    n_eff_contribution=0.0,
                    is_marketing_capped=False,
                    stale_repost_flag=True,
                    excluded_reason="score_exceeds_declared_full_mark",
                    flags=sorted(set(flags)),
                )
            )
            continue

        # 1d. Stale repost detection (matches recent 2-3y baseline or pre-exam publish time)
        if raw_mid is not None:
            is_stale, stale_reason = _is_stale_repost_candidate(
                ev, raw_mid, scope, target_full_mark, recent_baselines, peer_same_scale_values, cfg
            )
        else:
            is_stale = ev.stale_repost_flag
            stale_reason = "stale_repost_pre_flagged" if is_stale else None

        if is_stale:
            stale_flag = True
            effective_tier = EvidenceTier.L4
            flags.append("stale_repost_downgraded_l4")
            if stale_reason:
                flags.append(stale_reason)
            stale_flagged_count += 1
            filtered_out.append(
                _NormalizedEvidence(
                    raw=ev,
                    effective_tier=EvidenceTier.L4,
                    estimation_weight=0.0,
                    n_eff_contribution=0.0,
                    is_marketing_capped=False,
                    stale_repost_flag=True,
                    excluded_reason=stale_reason or "stale_repost",
                    flags=sorted(set(flags)),
                )
            )
            continue

        # 1e. Native L4 items have weight 0 and are isolated
        if effective_tier == EvidenceTier.L4:
            flags.append("isolated_l4_zero_weight")
            filtered_out.append(
                _NormalizedEvidence(
                    raw=ev,
                    effective_tier=EvidenceTier.L4,
                    estimation_weight=0.0,
                    n_eff_contribution=0.0,
                    is_marketing_capped=False,
                    stale_repost_flag=stale_flag,
                    excluded_reason="native_l4_zero_weight",
                    flags=sorted(set(flags)),
                )
            )
            continue

        # 1f. Cross-scale normalization (e.g., Xi'an 820 -> 640 via score-rank table)
        norm_val = raw_mid
        norm_lo = raw_lo
        norm_hi = raw_hi
        norm_rank = ev.normalized_rank
        norm_pct = ev.normalized_percentile
        converted_from: float | None = None

        if (
            raw_mid is not None
            and raw_lo is not None
            and raw_hi is not None
            and ev.metric_type in SCORE_METRICS
            and target_full_mark is not None
            and ev.score_full_mark is not None
        ):
            same_scale = abs(ev.score_full_mark - target_full_mark) <= 1.0
            if not same_scale:
                # NEVER average raw scores across different full marks!
                src_table = _find_score_rank_table(
                    ctx.score_rank_tables, year=ev.reference_year, score_full_mark=ev.score_full_mark
                )
                if src_table is not None:
                    norm_rank, norm_pct = _score_to_rank_and_percentile(src_table, raw_mid)
                    lo_rank, lo_pct = _score_to_rank_and_percentile(src_table, raw_lo)
                    hi_rank, hi_pct = _score_to_rank_and_percentile(src_table, raw_hi)
                    flags.append(f"normalized_cross_scale_from_{int(ev.score_full_mark)}")
                    converted_from = ev.score_full_mark
                    cross_scale_converted_count += 1
                    if target_rank_table is not None:
                        mapped_mid = _rank_or_percentile_to_score(
                            target_rank_table, rank=norm_rank, percentile=norm_pct
                        )
                        mapped_lo = _rank_or_percentile_to_score(
                            target_rank_table, rank=lo_rank, percentile=lo_pct
                        )
                        mapped_hi = _rank_or_percentile_to_score(
                            target_rank_table, rank=hi_rank, percentile=hi_pct
                        )
                        if mapped_mid is not None:
                            norm_val = mapped_mid
                            norm_lo = min(mapped_lo or mapped_mid, mapped_hi or mapped_mid)
                            norm_hi = max(mapped_lo or mapped_mid, mapped_hi or mapped_mid)
                            flags.append(f"mapped_to_target_scale_{int(target_full_mark)}")
                        else:
                            flags.append("cross_scale_rank_only_no_target_mapping")
                            filtered_out.append(
                                _NormalizedEvidence(
                                    raw=ev,
                                    effective_tier=effective_tier,
                                    estimation_weight=0.0,
                                    n_eff_contribution=0.0,
                                    is_marketing_capped=False,
                                    stale_repost_flag=stale_flag,
                                    normalized_rank=norm_rank,
                                    normalized_percentile=norm_pct,
                                    excluded_reason="incompatible_scale_no_target_table",
                                    flags=sorted(set(flags)),
                                )
                            )
                            continue
                    else:
                        # No target-scale score table -> cannot mix 820 raw score with 640 raw score
                        flags.append("incompatible_score_full_mark_no_target_table")
                        filtered_out.append(
                            _NormalizedEvidence(
                                raw=ev,
                                effective_tier=effective_tier,
                                estimation_weight=0.0,
                                n_eff_contribution=0.0,
                                is_marketing_capped=False,
                                stale_repost_flag=stale_flag,
                                normalized_rank=norm_rank,
                                normalized_percentile=norm_pct,
                                excluded_reason="incompatible_score_full_mark_no_target_table",
                                flags=sorted(set(flags)),
                            )
                        )
                        continue
                elif norm_rank is not None or norm_pct is not None:
                    if target_rank_table is not None:
                        mapped_mid = _rank_or_percentile_to_score(
                            target_rank_table, rank=norm_rank, percentile=norm_pct
                        )
                        if mapped_mid is not None:
                            norm_val = norm_lo = norm_hi = mapped_mid
                            converted_from = ev.score_full_mark
                            cross_scale_converted_count += 1
                            flags.append(f"mapped_from_prenormalized_rank_to_{int(target_full_mark)}")
                        else:
                            flags.append("incompatible_score_full_mark_no_rank_table")
                            filtered_out.append(
                                _NormalizedEvidence(
                                    raw=ev,
                                    effective_tier=effective_tier,
                                    estimation_weight=0.0,
                                    n_eff_contribution=0.0,
                                    is_marketing_capped=False,
                                    stale_repost_flag=stale_flag,
                                    excluded_reason="incompatible_score_full_mark_no_rank_table",
                                    flags=sorted(set(flags)),
                                )
                            )
                            continue
                    else:
                        flags.append("incompatible_score_full_mark_no_rank_table")
                        filtered_out.append(
                            _NormalizedEvidence(
                                raw=ev,
                                effective_tier=effective_tier,
                                estimation_weight=0.0,
                                n_eff_contribution=0.0,
                                is_marketing_capped=False,
                                stale_repost_flag=stale_flag,
                                excluded_reason="incompatible_score_full_mark_no_rank_table",
                                flags=sorted(set(flags)),
                            )
                        )
                        continue
                else:
                    flags.append("incompatible_score_full_mark_no_rank_table")
                    filtered_out.append(
                        _NormalizedEvidence(
                            raw=ev,
                            effective_tier=effective_tier,
                            estimation_weight=0.0,
                            n_eff_contribution=0.0,
                            is_marketing_capped=False,
                            stale_repost_flag=stale_flag,
                            excluded_reason="incompatible_score_full_mark_no_rank_table",
                            flags=sorted(set(flags)),
                        )
                    )
                    continue
            else:
                # Same scale: enrich with normalized rank/percentile if target table is available
                if target_rank_table is not None:
                    norm_rank, norm_pct = _score_to_rank_and_percentile(target_rank_table, raw_mid)
        elif raw_mid is not None and ev.metric_type == MetricType.CUTOFF_RANK:
            norm_rank = max(1, round(raw_mid))
            if target_rank_table is not None and target_rank_table.total_candidates:
                norm_pct = round(max(0.0, min(1.0, norm_rank / target_rank_table.total_candidates)), 6)

        # 1g. Tier base weight & zero-weight exclusion (N6) + marketing risk down-weighting (B4)
        base_weight = cfg.tier_estimation_weights.get(effective_tier, 0.0)
        if base_weight <= 0.0:
            flags.append("excluded_zero_tier_weight")
            filtered_out.append(
                _NormalizedEvidence(
                    raw=ev,
                    effective_tier=effective_tier,
                    estimation_weight=0.0,
                    n_eff_contribution=0.0,
                    is_marketing_capped=False,
                    stale_repost_flag=stale_flag,
                    normalized_rank=norm_rank,
                    normalized_percentile=norm_pct,
                    excluded_reason="excluded_zero_tier_weight",
                    flags=sorted(set(flags)),
                )
            )
            continue

        # Marketing cap applies unconditionally (no L1 exemption; invalid L1 was already downgraded in 1b-3)
        is_marketing_capped = effective_marketing_risk >= cfg.marketing_risk_threshold
        if is_marketing_capped:
            # Cap strictly <= 0.10 (scales down smoothly between 0.10 and 0.05)
            risk_ratio = min(
                1.0,
                (effective_marketing_risk - cfg.marketing_risk_threshold)
                / max(1e-6, 1.0 - cfg.marketing_risk_threshold),
            )
            est_weight = round(min(base_weight, cfg.marketing_weight_cap * (1.0 - 0.5 * risk_ratio)), 4)
            n_eff_contrib = est_weight
            flags.append("marketing_risk_downweighted")
            marketing_capped_count += 1
        else:
            est_weight = base_weight
            n_eff_contrib = 1.0

        score_bases_seen.add(ev.score_basis)
        normalized_items.append(
            _NormalizedEvidence(
                raw=ev,
                effective_tier=effective_tier,
                estimation_weight=est_weight,
                n_eff_contribution=n_eff_contrib,
                is_marketing_capped=is_marketing_capped,
                stale_repost_flag=stale_flag,
                value=norm_val,
                value_low=norm_lo,
                value_high=norm_hi,
                normalized_rank=norm_rank,
                normalized_percentile=norm_pct,
                converted_from_scale=converted_from,
                flags=sorted(set(flags)),
            )
        )

    known_score_bases = {b for b in score_bases_seen if b != ScoreBasis.UNKNOWN}
    mixed_score_basis = len(known_score_bases) > 1
    audit_log.append(
        StepAuditEntry(
            step=1,
            name="scope_normalization_and_anti_pollution",
            summary=(
                f"Input={len(evidences)}, kept={len(normalized_items)}, filtered={len(filtered_out)}, "
                f"ai_isolated={ai_isolated_count}, stale_flagged={stale_flagged_count}, "
                f"marketing_capped={marketing_capped_count}, scope_mismatch={scope_mismatch_count}, "
                f"cross_scale_converted={cross_scale_converted_count}"
            ),
            details={
                "input_count": len(evidences),
                "kept_count": len(normalized_items),
                "filtered_count": len(filtered_out),
                "ai_isolated_count": ai_isolated_count,
                "stale_flagged_count": stale_flagged_count,
                "marketing_capped_count": marketing_capped_count,
                "missing_scope_count": missing_scope_count,
                "scope_mismatch_count": scope_mismatch_count,
                "cross_scale_converted_count": cross_scale_converted_count,
                "target_score_full_mark": target_full_mark,
                "mixed_score_basis": mixed_score_basis,
                "filtered_evidence_ids": [f.raw.id for f in filtered_out],
            },
        )
    )

    # =======================================================================
    # STEP 2: Origin propagation cluster folding & effective independent samples
    # =======================================================================
    # 2a. Fold same-author posts (same non-empty author_id_hash + metric_type) to 1
    author_folded: list[_NormalizedEvidence] = []
    author_groups: dict[tuple[str, str], list[_NormalizedEvidence]] = defaultdict(list)
    anonymous_items: list[_NormalizedEvidence] = []
    same_author_folded_count = 0

    for item in normalized_items:
        author_key = (item.raw.author_id_hash or "").strip()
        if author_key:
            author_groups[(author_key, item.raw.metric_type.value)].append(item)
        else:
            anonymous_items.append(item)

    author_member_map: dict[str, list[_NormalizedEvidence]] = {}
    for (_, _), members in author_groups.items():
        # Pick highest-tier / highest-weight / earliest representative
        members_sorted = sorted(
            members,
            key=lambda m: (
                TIER_ORDER[m.effective_tier],
                -m.estimation_weight,
                m.raw.id,
            ),
        )
        rep = members_sorted[0]
        if len(members_sorted) > 1:
            same_author_folded_count += len(members_sorted) - 1
            for dup in members_sorted[1:]:
                dup.flags = sorted(set([*dup.flags, "folded_same_author"]))
        author_member_map[rep.raw.id] = members_sorted
        author_folded.append(rep)

    for item in anonymous_items:
        author_member_map[item.raw.id] = [item]
        author_folded.append(item)

    # 2b. Union-Find clustering by origin_cluster_key OR fingerprint similarity > 0.75
    n_reps = len(author_folded)
    parent = list(range(n_reps))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(x: int, y: int) -> None:
        rx, ry = _find(x), _find(y)
        if rx != ry:
            parent[ry] = rx

    # Group by identical non-empty origin_cluster_key (within same metric_type)
    origin_key_first_idx: dict[tuple[str, str], int] = {}
    for idx, item in enumerate(author_folded):
        okey = (item.raw.origin_cluster_key or "").strip()
        if okey:
            key = (okey, item.raw.metric_type.value)
            if key in origin_key_first_idx:
                _union(origin_key_first_idx[key], idx)
            else:
                origin_key_first_idx[key] = idx

    # Group by content_fingerprint similarity > threshold (within same metric_type)
    for i in range(n_reps):
        fp_i = author_folded[i].raw.content_fingerprint
        if not fp_i:
            continue
        for j in range(i + 1, n_reps):
            if author_folded[i].raw.metric_type != author_folded[j].raw.metric_type:
                continue
            fp_j = author_folded[j].raw.content_fingerprint
            if not fp_j:
                continue
            if compute_fingerprint_similarity(fp_i, fp_j) > cfg.fingerprint_similarity_threshold:
                _union(i, j)

    grouped_indices: dict[int, list[int]] = defaultdict(list)
    for idx in range(n_reps):
        grouped_indices[_find(idx)].append(idx)

    clusters: list[_PropagationCluster] = []
    for c_idx, rep_indices in enumerate(grouped_indices.values(), start=1):
        rep_members = [author_folded[r_idx] for r_idx in rep_indices]
        all_members: list[_NormalizedEvidence] = []
        for r_idx in rep_indices:
            all_members.extend(author_member_map[author_folded[r_idx].raw.id])

        # Mark non-primary members in multi-post propagation cluster
        if len(all_members) > 1:
            for member in all_members[1:]:
                member.flags = sorted(set([*member.flags, "folded_origin_cluster"]))

        c_tier = _highest_tier(m.effective_tier for m in all_members)
        is_marketing_only = all(m.is_marketing_capped for m in all_members)
        c_est_weight = max(m.estimation_weight for m in all_members)
        c_n_eff = min(1.0, max(m.n_eff_contribution for m in all_members))
        if is_marketing_only:
            c_n_eff = min(cfg.marketing_weight_cap, c_n_eff)

        # N5: Compute cluster representative value from author-folded representatives (1 per unique author)
        # so duplicate spam posts from one author cannot skew the cluster median.
        vals = [m.value for m in rep_members if m.value is not None]
        weights = [max(m.estimation_weight, 1e-6) for m in rep_members if m.value is not None]
        if vals:
            c_val: float | None = _weighted_median(vals, weights)
            c_lo: float | None = _weighted_median(
                [m.value_low for m in rep_members if m.value_low is not None], weights
            )
            c_hi: float | None = _weighted_median(
                [m.value_high for m in rep_members if m.value_high is not None], weights
            )
        else:
            c_val = c_lo = c_hi = None

        ranks = [m.normalized_rank for m in rep_members if m.normalized_rank is not None]
        pcts = [m.normalized_percentile for m in rep_members if m.normalized_percentile is not None]
        c_rank = round(median(ranks)) if ranks else None
        c_pct = round(float(median(pcts)), 6) if pcts else None

        sub_tags = [_extract_sub_track_tag(m.raw) for m in all_members]
        non_empty_tags = [t for t in sub_tags if t]
        sub_track = non_empty_tags[0] if non_empty_tags and len(set(non_empty_tags)) == 1 else None

        origin_key = next((m.raw.origin_cluster_key for m in all_members if m.raw.origin_cluster_key), None)
        clusters.append(
            _PropagationCluster(
                cluster_id=origin_key or f"cluster-{c_idx}",
                members=all_members,
                origin_platform=_earliest_platform(all_members),
                highest_tier=c_tier,
                value=c_val,
                value_low=c_lo,
                value_high=c_hi,
                estimation_weight=c_est_weight,
                n_eff_contribution=c_n_eff,
                is_marketing_only=is_marketing_only,
                metric_type=all_members[0].raw.metric_type,
                sub_track_tag=sub_track,
                normalized_rank=c_rank,
                normalized_percentile=c_pct,
            )
        )

    total_valid_posts = sum(len(c.members) for c in clusters)
    max_cluster_posts = max((len(c.members) for c in clusters), default=0)
    single_cluster_share = (max_cluster_posts / total_valid_posts) if total_valid_posts > 0 else 0.0
    single_cluster_dominance_exceeded = (
        len(clusters) > 0 and single_cluster_share > cfg.max_single_cluster_share
    )

    n_eff_total = round(sum(c.n_eff_contribution for c in clusters), 4)
    non_marketing_clusters = [c for c in clusters if not c.is_marketing_only]
    non_marketing_n_eff = round(sum(c.n_eff_contribution for c in non_marketing_clusters), 4)
    independent_platforms = {c.origin_platform for c in clusters}
    non_marketing_platforms = {c.origin_platform for c in non_marketing_clusters}

    audit_log.append(
        StepAuditEntry(
            step=2,
            name="origin_cluster_folding_and_n_eff",
            summary=(
                f"ValidPosts={total_valid_posts}, clusters={len(clusters)}, "
                f"N_eff={n_eff_total} (non_marketing={non_marketing_n_eff}), "
                f"platforms={len(independent_platforms)}, max_cluster_share={single_cluster_share:.2%}"
            ),
            details={
                "total_valid_posts": total_valid_posts,
                "same_author_folded_count": same_author_folded_count,
                "independent_cluster_count": len(clusters),
                "effective_independent_samples": n_eff_total,
                "non_marketing_n_eff": non_marketing_n_eff,
                "independent_platform_count": len(independent_platforms),
                "non_marketing_platform_count": len(non_marketing_platforms),
                "max_cluster_raw_share": round(single_cluster_share, 4),
                "single_cluster_dominance_exceeded": single_cluster_dominance_exceeded,
            },
        )
    )

    # Helper to construct normalization updates for every input evidence record
    def _build_evidence_updates() -> list[EvidenceNormalizationUpdate]:
        updates: list[EvidenceNormalizationUpdate] = []
        for item in [*normalized_items, *filtered_out]:
            updates.append(
                EvidenceNormalizationUpdate(
                    evidence_id=item.raw.id,
                    effective_tier=item.effective_tier,
                    stale_repost_flag=item.stale_repost_flag,
                    normalized_rank=item.normalized_rank,
                    normalized_percentile=item.normalized_percentile,
                    validation_flags=sorted(set(item.flags)),
                )
            )
        return updates

    # Early exit if zero surviving clusters
    if not clusters:
        checks = _run_step4_checks(
            scope=scope,
            ctx=ctx,
            target_full_mark=target_full_mark,
            target_rank_table=target_rank_table,
            inlier_clusters=[],
            center_value=None,
            rank_low=None,
            rank_high=None,
            pct_low=None,
            pct_high=None,
        )
        audit_log.append(
            StepAuditEntry(
                step=3,
                name="multimodal_robust_and_bracketing",
                summary="No valid evidence clusters survived Step 1 filtering.",
                details={"inlier_clusters": 0, "outlier_clusters": 0},
            )
        )
        audit_log.append(
            StepAuditEntry(
                step=4,
                name="four_way_baseline_cross_validation",
                summary="Baseline checks skipped due to no surviving evidence.",
                details={k: v.status for k, v in checks.items()},
            )
        )
        audit_log.append(
            StepAuditEntry(
                step=5,
                name="arbitration_grading_and_circuit_breaker",
                summary="Insufficient valid evidence -> D_low_lead, blocked from prediction model.",
                details={"confidence_grade": ConfidenceGrade.D_LOW_LEAD.value},
            )
        )
        return CalibratedFactOutput(
            fact_version=fact_version,
            engine_version=ENGINE_VERSION,
            effective_status=EffectiveStatus.DOWNGRADED,
            city=scope.city,
            admission_unit=scope.admission_unit,
            district=scope.district,
            plan_district=scope.plan_district,
            school_id=scope.school_id,
            school_name=scope.school_name,
            school_code=scope.school_code,
            campus=scope.campus,
            reference_year=scope.reference_year,
            batch=scope.batch,
            admission_type=scope.admission_type,
            metric_type=scope.metric_type,
            score_full_mark=target_full_mark,
            highest_evidence_tier=EvidenceTier.L4,
            raw_post_count=len(evidences),
            effective_independent_samples=0.0,
            independent_platform_count=0,
            independent_cluster_count=0,
            confidence_grade=ConfidenceGrade.D_LOW_LEAD,
            confidence_score=0.0,
            can_enter_prediction_model=False,
            can_serve_as_safety_anchor=False,
            conflict_status=ConflictStatus.INSUFFICIENT,
            cross_validation_checks_json={k: v.model_dump() for k, v in checks.items()},
            conflict_resolution_note="无有效非 L4 证据通过口径校验与反污染过滤，保持 D_low_lead 且禁止进入预测模型。",
            supporting_evidence_ids_json=[],
            outlier_evidence_ids_json=[],
            step_audit_log_json=[entry.model_dump() for entry in audit_log],
            evidence_updates=_build_evidence_updates(),
        )

    # =======================================================================
    # STEP 3: Multimodal split detection + robust estimation + bracketing
    # =======================================================================
    scale_ref = target_full_mark or 640.0
    is_rank_metric = scope.metric_type == MetricType.CUTOFF_RANK
    is_reputation_metric = scope.metric_type == MetricType.REPUTATION_TAG
    gap_threshold = max(4.5, 0.0075 * scale_ref) if not is_rank_metric else 500.0
    min_robust_scale = max(1.0, 0.002 * scale_ref) if not is_rank_metric else 120.0
    min_outlier_delta = max(7.5, 0.012 * scale_ref) if not is_rank_metric else 900.0

    outlier_clusters: list[_PropagationCluster] = []
    inlier_clusters: list[_PropagationCluster] = []
    conflict_status = ConflictStatus.CONSISTENT
    resolution_notes: list[str] = []
    sub_track_split_applied = False
    bimodal_modes_summary: list[dict] = []
    bracket_info: dict[str, float | bool | str] = {}
    reputation_tag_counts: dict[str, int] = {}

    center_value: float | None = None
    interval_low: float | None = None
    interval_high: float | None = None
    dispersion_metric: float | None = None

    if is_reputation_metric:
        # B1: Non-numeric qualitative reputation tags bypass numeric estimation completely.
        inlier_clusters.extend(clusters)
        for cluster in clusters:
            tag_val = next(
                (
                    (m.raw.raw_value or "").strip()
                    for m in cluster.members
                    if m.raw.raw_value and m.raw.raw_value.strip()
                ),
                None,
            )
            if tag_val:
                reputation_tag_counts[tag_val] = reputation_tag_counts.get(tag_val, 0) + 1
        conflict_status = (
            ConflictStatus.CONSISTENT if len(clusters) >= 2 else ConflictStatus.INSUFFICIENT
        )
        resolution_notes.append(
            "口碑标签(reputation_tag)为非数值定性指标，不生成数值点估计，禁止进入数值预测模型与保底锚点。"
        )
    else:
        admitted_clusters = [
            c for c in clusters if c.metric_type == MetricType.INDIVIDUAL_ADMITTED and c.value is not None
        ]
        rejected_clusters = [
            c for c in clusters if c.metric_type == MetricType.INDIVIDUAL_REJECTED and c.value is not None
        ]
        direct_clusters = [
            c
            for c in clusters
            if c.metric_type not in (MetricType.INDIVIDUAL_ADMITTED, MetricType.INDIVIDUAL_REJECTED)
            and c.value is not None
        ]

        # 3a. Compute admitted/rejected bracketing (keep separate until reconciled with direct/L1)
        bracket_low: float | None = None
        bracket_high: float | None = None
        bracket_inverted = False
        adm_inliers: list[_PropagationCluster] = []
        rej_inliers: list[_PropagationCluster] = []

        if admitted_clusters:
            adm_inliers, adm_outliers = _reject_extreme_outliers(
                admitted_clusters, min_scale=min_robust_scale, min_delta=min_outlier_delta
            )
            outlier_clusters.extend(adm_outliers)
            adm_vals = [c.value for c in adm_inliers if c.value is not None]
            adm_weights = [c.estimation_weight for c in adm_inliers if c.value is not None]
            # Low quantile of admitted students serves as upper bound for cutoff score
            bracket_high = _weighted_quantile(adm_vals, adm_weights, 0.15 if len(adm_vals) >= 3 else 0.0)
            bracket_info["admitted_cluster_count"] = len(adm_inliers)
            bracket_info["bracket_upper_from_admitted"] = round(bracket_high, 2)

        if rejected_clusters:
            rej_inliers, rej_outliers = _reject_extreme_outliers(
                rejected_clusters, min_scale=min_robust_scale, min_delta=min_outlier_delta
            )
            outlier_clusters.extend(rej_outliers)
            rej_vals = [c.value for c in rej_inliers if c.value is not None]
            rej_weights = [c.estimation_weight for c in rej_inliers if c.value is not None]
            # High quantile of rejected students serves as lower bound for cutoff score
            bracket_low = _weighted_quantile(rej_vals, rej_weights, 0.85 if len(rej_vals) >= 3 else 1.0)
            bracket_info["rejected_cluster_count"] = len(rej_inliers)
            bracket_info["bracket_lower_from_rejected"] = round(bracket_low, 2)

        if bracket_low is not None and bracket_high is not None:
            if bracket_low > bracket_high + 1.0:
                bracket_inverted = True
                bracket_info["bracket_inverted"] = True
                resolution_notes.append(
                    f"滑档高分({bracket_low:.1f})高于已录低分({bracket_high:.1f})，存在口径或志愿填报冲突。"
                )
            else:
                if bracket_low > bracket_high:
                    mid_b = (bracket_low + bracket_high) / 2.0
                    bracket_low = bracket_high = round(mid_b, 2)
                bracket_info["bracket_inverted"] = False

        # 3b. Direct metric clusters: L1 precedence, multimodal detection, outlier rejection
        l1_direct_clusters = [c for c in direct_clusters if c.highest_tier == EvidenceTier.L1]
        non_l1_direct_clusters = [c for c in direct_clusters if c.highest_tier != EvidenceTier.L1]

        if l1_direct_clusters:
            # L1 absolute precedence over unverified social media, WITH individual bracketing conflict checks (B3)
            l1_vals = [c.value for c in l1_direct_clusters if c.value is not None]
            l1_spread = max(l1_vals) - min(l1_vals)
            if l1_spread > gap_threshold:
                conflict_status = ConflictStatus.MAJOR_CONFLICT
                interval_low = min(c.value_low for c in l1_direct_clusters if c.value_low is not None)
                interval_high = max(c.value_high for c in l1_direct_clusters if c.value_high is not None)
                center_value = None
                dispersion_metric = round(l1_spread, 4)
                inlier_clusters.extend(l1_direct_clusters)
                outlier_clusters.extend(adm_inliers)
                outlier_clusters.extend(rej_inliers)
                resolution_notes.append(
                    f"多条 L1 官方证据存在显著冲突(极差 {l1_spread:.2f})，需人工核查。"
                )
            else:
                inlier_clusters.extend(l1_direct_clusters)
                l1_weights = [c.estimation_weight for c in l1_direct_clusters]
                center_value = round(_weighted_median(l1_vals, l1_weights), 2)
                interval_low = round(min(c.value_low for c in l1_direct_clusters if c.value_low is not None), 2)
                interval_high = round(max(c.value_high for c in l1_direct_clusters if c.value_high is not None), 2)
                mad, iqr = _compute_mad_and_iqr(l1_vals)
                dispersion_metric = round(mad if mad > 0 else iqr, 4)
                # Check social media against L1 without allowing social media to dilute L1
                conflicting_social = [
                    c
                    for c in non_l1_direct_clusters
                    if c.value is not None and abs(c.value - center_value) > gap_threshold
                ]
                consistent_social = [
                    c
                    for c in non_l1_direct_clusters
                    if c.value is not None and abs(c.value - center_value) <= gap_threshold
                ]
                inlier_clusters.extend(consistent_social)
                outlier_clusters.extend(conflicting_social)
                if conflicting_social:
                    resolution_notes.append(
                        f"L1 官方数据({center_value:.1f})绝对优先，已隔离 {len(conflicting_social)} 个冲突社媒簇。"
                    )

                # B3: Reconcile individual admitted/rejected evidence against L1 & bracketing consistency
                if adm_inliers or rej_inliers:
                    conflicting_individual: list[_PropagationCluster] = []
                    consistent_individual: list[_PropagationCluster] = []
                    if bracket_inverted:
                        conflicting_individual.extend(adm_inliers)
                        conflicting_individual.extend(rej_inliers)
                    else:
                        for c in adm_inliers:
                            if c.value is not None and c.value < center_value - gap_threshold:
                                conflicting_individual.append(c)
                            else:
                                consistent_individual.append(c)
                        for c in rej_inliers:
                            if c.value is not None and c.value > center_value + gap_threshold:
                                conflicting_individual.append(c)
                            else:
                                consistent_individual.append(c)

                    for oc in conflicting_individual:
                        for m in oc.members:
                            m.flags = sorted(set([*m.flags, "conflicts_with_l1_or_inverted_bracket"]))
                    outlier_clusters.extend(conflicting_individual)
                    inlier_clusters.extend(consistent_individual)

                    l2_conflicting_ind = [
                        c
                        for c in conflicting_individual
                        if not c.is_marketing_only and c.highest_tier in (EvidenceTier.L1, EvidenceTier.L2)
                    ]
                    if bracket_inverted or len(l2_conflicting_ind) >= 2:
                        conflict_status = ConflictStatus.MAJOR_CONFLICT
                        resolution_notes.append(
                            f"L1 官方数据({center_value:.1f})与个案录取/滑档夹逼存在显著矛盾（已隔离 {len(conflicting_individual)} 个冲突个案簇，禁止直接作为 A_official 保底锚点）。"
                        )
                    elif conflicting_individual:
                        resolution_notes.append(
                            f"已隔离 {len(conflicting_individual)} 个与 L1 官方线矛盾的零星个案簇。"
                        )
        elif direct_clusters:
            # Partition sorted direct clusters by gap_threshold to detect multimodal distributions
            sorted_direct = sorted(direct_clusters, key=lambda c: c.value if c.value is not None else 0.0)
            modes: list[list[_PropagationCluster]] = [[sorted_direct[0]]]
            for cluster in sorted_direct[1:]:
                prev_v = modes[-1][-1].value
                cur_v = cluster.value
                if prev_v is not None and cur_v is not None and cur_v - prev_v >= gap_threshold:
                    modes.append([cluster])
                else:
                    modes[-1].append(cluster)

            active_direct = list(direct_clusters)
            is_bimodal = False

            if len(modes) >= 2:
                total_w = sum(c.estimation_weight for c in direct_clusters)
                mode_stats = sorted(
                    [
                        (
                            mode,
                            len(mode),
                            sum(c.estimation_weight for c in mode),
                            _weighted_median(
                                [c.value for c in mode if c.value is not None],
                                [c.estimation_weight for c in mode if c.value is not None],
                            ),
                        )
                        for mode in modes
                    ],
                    key=lambda item: (item[2], item[1]),
                    reverse=True,
                )
                primary_mode, primary_n, _, _ = mode_stats[0]
                secondary_mode, secondary_n, secondary_w, _ = mode_stats[1]
                secondary_share = secondary_w / total_w if total_w > 0 else 0.0

                # Distinguish single isolated outlier (1 cluster vs >=2 clusters, <=30% weight) from bimodal split
                is_single_outlier_pattern = (
                    len(direct_clusters) >= 3
                    and secondary_n == 1
                    and primary_n >= 2
                    and secondary_share <= 0.30
                )
                if not is_single_outlier_pattern:
                    # Check if modes cleanly separate by admission_type / sub_track tag
                    matching_modes = [
                        m for m in modes if _mode_matches_scope_track(m, scope.admission_type.value)
                    ]
                    non_matching_modes = [
                        m for m in modes if _mode_explicitly_other_track(m, scope.admission_type.value)
                    ]
                    if len(matching_modes) == 1 and len(non_matching_modes) == len(modes) - 1:
                        active_direct = matching_modes[0]
                        for other_mode in non_matching_modes:
                            for c in other_mode:
                                for m in c.members:
                                    m.flags = sorted(set([*m.flags, "split_mismatched_sub_track"]))
                            outlier_clusters.extend(other_mode)
                        sub_track_split_applied = True
                        resolution_notes.append(
                            f"检测到双峰并按口径拆出非「{scope.admission_type.value}」子簇，保留目标口径主峰。"
                        )
                    else:
                        is_bimodal = True
                        for m_list, m_cnt, m_w, m_med in mode_stats:
                            bimodal_modes_summary.append(
                                {
                                    "mode_median": round(m_med, 2),
                                    "cluster_count": m_cnt,
                                    "weight": round(m_w, 4),
                                    "evidence_ids": [ev.raw.id for c in m_list for ev in c.members],
                                }
                            )

            if is_bimodal:
                # NEVER take midpoint mean of unattributable bimodal distribution!
                conflict_status = ConflictStatus.BIMODAL_SPLIT
                inlier_clusters.extend(active_direct)
                interval_low = round(min(c.value_low for c in active_direct if c.value_low is not None), 2)
                interval_high = round(max(c.value_high for c in active_direct if c.value_high is not None), 2)
                center_value = None
                mad, iqr = _compute_mad_and_iqr([c.value for c in active_direct if c.value is not None])
                dispersion_metric = round(max(mad, iqr), 4)
                resolution_notes.append(
                    f"检测到无法归因的双峰/多峰分布(区间 {interval_low:.1f}~{interval_high:.1f})，禁止取均值，已扩宽区间并降级。"
                )
            else:
                direct_inliers, direct_outliers = _reject_extreme_outliers(
                    active_direct, min_scale=min_robust_scale, min_delta=min_outlier_delta
                )
                inlier_clusters.extend(direct_inliers)
                outlier_clusters.extend(direct_outliers)
                if direct_outliers:
                    for oc in direct_outliers:
                        for m in oc.members:
                            m.flags = sorted(set([*m.flags, "rejected_statistical_outlier"]))
                    resolution_notes.append(
                        f"通过加权中位数 + MAD/IQR 自动剔除 {len(direct_outliers)} 个孤立极端离群簇。"
                    )

                vals = [c.value for c in direct_inliers if c.value is not None]
                weights = [c.estimation_weight for c in direct_inliers if c.value is not None]
                center_value = round(_weighted_median(vals, weights), 2)
                mad, iqr = _compute_mad_and_iqr(vals)
                dispersion_metric = round(mad if mad > 0 else iqr, 4)

                if len(direct_inliers) == 1:
                    pad = max(2.0, 0.004 * scale_ref) if not is_rank_metric else 300.0
                    lo0 = direct_inliers[0].value_low if direct_inliers[0].value_low is not None else center_value
                    hi0 = direct_inliers[0].value_high if direct_inliers[0].value_high is not None else center_value
                    interval_low = round(lo0 - pad, 2)
                    interval_high = round(hi0 + pad, 2)
                else:
                    q10 = _weighted_quantile(vals, weights, 0.10)
                    q90 = _weighted_quantile(vals, weights, 0.90)
                    interval_low = round(min(q10, min(c.value_low for c in direct_inliers if c.value_low is not None)), 2)
                    interval_high = round(max(q90, max(c.value_high for c in direct_inliers if c.value_high is not None)), 2)

                spread = interval_high - interval_low
                minor_spread_threshold = max(3.0, 0.005 * scale_ref) if not is_rank_metric else 400.0
                major_spread_threshold = max(10.0, 0.018 * scale_ref) if not is_rank_metric else 1500.0
                if spread > major_spread_threshold:
                    conflict_status = ConflictStatus.MAJOR_CONFLICT
                elif spread > minor_spread_threshold:
                    conflict_status = ConflictStatus.MINOR_SPREAD
                else:
                    conflict_status = ConflictStatus.CONSISTENT

            # Integrate bracketing with direct estimate if both exist
            if bracket_low is not None or bracket_high is not None:
                if bracket_inverted:
                    conflict_status = ConflictStatus.MAJOR_CONFLICT
                    outlier_clusters.extend(adm_inliers)
                    outlier_clusters.extend(rej_inliers)
                elif interval_low is not None and interval_high is not None and conflict_status != ConflictStatus.BIMODAL_SPLIT:
                    if bracket_high is not None and center_value is not None and center_value > bracket_high + gap_threshold:
                        conflict_status = ConflictStatus.MAJOR_CONFLICT
                        outlier_clusters.extend(adm_inliers)
                        outlier_clusters.extend(rej_inliers)
                        resolution_notes.append(
                            f"直接线({center_value:.1f})显著高于已录低分上界({bracket_high:.1f})，存在冲突。"
                        )
                    elif bracket_low is not None and center_value is not None and center_value < bracket_low - gap_threshold:
                        conflict_status = ConflictStatus.MAJOR_CONFLICT
                        outlier_clusters.extend(adm_inliers)
                        outlier_clusters.extend(rej_inliers)
                        resolution_notes.append(
                            f"直接线({center_value:.1f})显著低于滑档高分下界({bracket_low:.1f})，存在冲突。"
                        )
                    else:
                        inlier_clusters.extend(adm_inliers)
                        inlier_clusters.extend(rej_inliers)
                        tightened_lo = max(interval_low, bracket_low) if bracket_low is not None else interval_low
                        tightened_hi = min(interval_high, bracket_high) if bracket_high is not None else interval_high
                        if tightened_lo <= tightened_hi:
                            interval_low = round(tightened_lo, 2)
                            interval_high = round(tightened_hi, 2)
                            if center_value is not None:
                                center_value = round(max(interval_low, min(interval_high, center_value)), 2)
                            resolution_notes.append("结合已录/滑档个案夹逼收紧校准区间。")
                else:
                    inlier_clusters.extend(adm_inliers)
                    inlier_clusters.extend(rej_inliers)
        else:
            # Pure bracketing mode (only individual_admitted and/or individual_rejected)
            inlier_clusters.extend(adm_inliers)
            inlier_clusters.extend(rej_inliers)
            if bracket_inverted:
                conflict_status = ConflictStatus.MAJOR_CONFLICT
                interval_low = round(min(bracket_low, bracket_high), 2) if bracket_low and bracket_high else None
                interval_high = round(max(bracket_low, bracket_high), 2) if bracket_low and bracket_high else None
                center_value = None
                dispersion_metric = (
                    round(abs(bracket_low - bracket_high), 4)
                    if bracket_low is not None and bracket_high is not None
                    else None
                )
            elif bracket_low is not None and bracket_high is not None:
                interval_low = round(bracket_low, 2)
                interval_high = round(bracket_high, 2)
                center_value = round((interval_low + interval_high) / 2.0, 2)
                width = interval_high - interval_low
                dispersion_metric = round(width / 2.0, 4)
                conflict_status = (
                    ConflictStatus.CONSISTENT
                    if width <= max(4.0, 0.007 * scale_ref)
                    else ConflictStatus.MINOR_SPREAD
                )
                resolution_notes.append(
                    f"基于滑档高分下界({interval_low:.1f})与已录低分上界({interval_high:.1f})夹逼估计录取线区间。"
                )
            elif bracket_high is not None:
                # One-sided bound only (admitted only)
                interval_high = round(bracket_high, 2)
                interval_low = round(bracket_high - max(6.0, 0.01 * scale_ref), 2)
                center_value = None
                conflict_status = ConflictStatus.INSUFFICIENT
                resolution_notes.append("仅有已录个案提供上界，缺少滑档下界，无法精确夹逼。")
            elif bracket_low is not None:
                interval_low = round(bracket_low, 2)
                interval_high = round(bracket_low + max(6.0, 0.01 * scale_ref), 2)
                center_value = None
                conflict_status = ConflictStatus.INSUFFICIENT
                resolution_notes.append("仅有滑档个案提供下界，缺少已录上界，无法精确夹逼。")

    # Derive rank & percentile intervals from target score-rank table or pre-normalized ranks
    rank_interval_low: int | None = None
    rank_interval_high: int | None = None
    percentile_low: float | None = None
    percentile_high: float | None = None

    if is_reputation_metric:
        pass
    elif is_rank_metric and interval_low is not None and interval_high is not None:
        rank_interval_low = max(1, round(interval_low))
        rank_interval_high = max(rank_interval_low, round(interval_high))
        if target_rank_table is not None and target_rank_table.total_candidates:
            percentile_low = round(max(0.0, min(1.0, rank_interval_low / target_rank_table.total_candidates)), 6)
            percentile_high = round(max(0.0, min(1.0, rank_interval_high / target_rank_table.total_candidates)), 6)
    elif target_rank_table is not None and interval_low is not None and interval_high is not None:
        # Higher score -> smaller (better) rank number
        r_best, p_best = _score_to_rank_and_percentile(target_rank_table, interval_high)
        r_worst, p_worst = _score_to_rank_and_percentile(target_rank_table, interval_low)
        rank_interval_low = min(r_best, r_worst)
        rank_interval_high = max(r_best, r_worst)
        if p_best is not None and p_worst is not None:
            percentile_low = round(min(p_best, p_worst), 6)
            percentile_high = round(max(p_best, p_worst), 6)
    else:
        inlier_ranks = [c.normalized_rank for c in inlier_clusters if c.normalized_rank is not None]
        inlier_pcts = [c.normalized_percentile for c in inlier_clusters if c.normalized_percentile is not None]
        if inlier_ranks:
            rank_interval_low = min(inlier_ranks)
            rank_interval_high = max(inlier_ranks)
        if inlier_pcts:
            percentile_low = round(min(inlier_pcts), 6)
            percentile_high = round(max(inlier_pcts), 6)

    audit_log.append(
        StepAuditEntry(
            step=3,
            name="multimodal_robust_and_bracketing",
            summary=(
                f"Conflict={conflict_status.value}, interval=[{interval_low}, {interval_high}], "
                f"inliers={len(inlier_clusters)}, outliers={len(outlier_clusters)}, "
                f"dispersion={dispersion_metric}"
            ),
            details={
                "conflict_status": conflict_status.value,
                "center_value": center_value,
                "interval_low": interval_low,
                "interval_high": interval_high,
                "rank_interval": [rank_interval_low, rank_interval_high],
                "percentile_interval": [percentile_low, percentile_high],
                "dispersion_metric": dispersion_metric,
                "inlier_cluster_count": len(inlier_clusters),
                "outlier_cluster_count": len(outlier_clusters),
                "sub_track_split_applied": sub_track_split_applied,
                "bimodal_modes": bimodal_modes_summary,
                "bracketing": bracket_info,
            },
        )
    )

    # =======================================================================
    # STEP 4: Four-way horizontal & vertical baseline consistency validation
    # =======================================================================
    checks = _run_step4_checks(
        scope=scope,
        ctx=ctx,
        target_full_mark=target_full_mark,
        target_rank_table=target_rank_table,
        inlier_clusters=inlier_clusters,
        center_value=center_value if center_value is not None else (
            (interval_low + interval_high) / 2.0
            if interval_low is not None and interval_high is not None
            else None
        ),
        rank_low=rank_interval_low,
        rank_high=rank_interval_high,
        pct_low=percentile_low,
        pct_high=percentile_high,
    )
    failed_checks = [c for c in checks.values() if c.status == "failed"]
    warning_checks = [c for c in checks.values() if c.status == "warning"]

    audit_log.append(
        StepAuditEntry(
            step=4,
            name="four_way_baseline_cross_validation",
            summary=(
                f"Checks: passed={sum(1 for c in checks.values() if c.status == 'passed')}, "
                f"warning={len(warning_checks)}, failed={len(failed_checks)}, "
                f"skipped={sum(1 for c in checks.values() if c.status == 'skipped_no_baseline')}"
            ),
            details={name: result.model_dump() for name, result in checks.items()},
        )
    )

    # =======================================================================
    # STEP 5: Deterministic arbitration, A/B/C/D grading & anomaly breaker
    # =======================================================================
    inlier_non_marketing = [c for c in inlier_clusters if not c.is_marketing_only]
    inlier_l1 = [c for c in inlier_non_marketing if c.highest_tier == EvidenceTier.L1]
    inlier_l2 = [c for c in inlier_non_marketing if c.highest_tier == EvidenceTier.L2]
    inlier_n_eff = round(sum(c.n_eff_contribution for c in inlier_clusters), 4)
    inlier_non_marketing_n_eff = round(sum(c.n_eff_contribution for c in inlier_non_marketing), 4)
    inlier_platforms = {c.origin_platform for c in inlier_clusters}
    inlier_non_marketing_platforms = {c.origin_platform for c in inlier_non_marketing}
    highest_tier = _highest_tier(c.highest_tier for c in inlier_clusters)

    # Circuit breaker: multiple failed baseline checks OR failed check + severe conflict/warnings
    trigger_freeze = (
        len(failed_checks) >= 2
        or (len(failed_checks) == 1 and len(warning_checks) >= 2)
        or (
            len(failed_checks) >= 1
            and conflict_status in (ConflictStatus.MAJOR_CONFLICT, ConflictStatus.BIMODAL_SPLIT)
        )
    )

    confidence_grade = ConfidenceGrade.D_LOW_LEAD
    effective_status = EffectiveStatus.DOWNGRADED
    can_enter_prediction = False
    can_serve_safety_anchor = False
    point_estimate: float | None = None
    confidence_score = 0.0
    b_high_qualification_path: str | None = None

    if is_reputation_metric:
        # B1: Qualitative reputation tags never enter numerical prediction or serve as safety anchors.
        if inlier_non_marketing_n_eff >= 2.0 and len(inlier_non_marketing) >= 2:
            confidence_grade = ConfidenceGrade.C_MEDIUM
            effective_status = EffectiveStatus.ACTIVE
            confidence_score = round(min(0.65, 0.45 + 0.04 * inlier_non_marketing_n_eff), 4)
        else:
            confidence_grade = ConfidenceGrade.D_LOW_LEAD
            effective_status = EffectiveStatus.DOWNGRADED
            confidence_score = round(min(0.35, 0.15 + 0.08 * inlier_non_marketing_n_eff), 4)
        point_estimate = None
        can_enter_prediction = False
        can_serve_safety_anchor = False
    elif trigger_freeze:
        effective_status = EffectiveStatus.FROZEN_ANOMALY
        conflict_status = ConflictStatus.FROZEN_ANOMALY
        confidence_grade = ConfidenceGrade.D_LOW_LEAD
        can_enter_prediction = False
        can_serve_safety_anchor = False
        point_estimate = None
        confidence_score = 0.0
        failed_names = ", ".join(c.check_name for c in failed_checks)
        resolution_notes.append(
            f"触发异常熔断(frozen_anomaly)：基准校验未通过({failed_names})，已禁止进入预测模型与保底锚点。"
        )
    elif conflict_status == ConflictStatus.MAJOR_CONFLICT or inlier_non_marketing_n_eff < 1.0:
        confidence_grade = ConfidenceGrade.D_LOW_LEAD
        effective_status = EffectiveStatus.DOWNGRADED
        can_enter_prediction = False
        can_serve_safety_anchor = False
        point_estimate = None
        confidence_score = round(min(0.35, 0.15 + 0.05 * inlier_non_marketing_n_eff), 4)
        if inlier_non_marketing_n_eff < 1.0:
            resolution_notes.append("缺少独立非营销有效样本，营销降权样本不可单独凑足门槛，定级为 D_low_lead。")
    else:
        # Check A_official
        if (
            inlier_l1
            and conflict_status in (ConflictStatus.CONSISTENT, ConflictStatus.MINOR_SPREAD)
            and len(failed_checks) == 0
        ):
            confidence_grade = ConfidenceGrade.A_OFFICIAL
            effective_status = EffectiveStatus.ACTIVE
            point_estimate = center_value
            can_enter_prediction = True
            can_serve_safety_anchor = len(warning_checks) == 0 and not mixed_score_basis
            confidence_score = round(0.98 if (len(warning_checks) == 0 and not mixed_score_basis) else 0.91, 4)
        else:
            # Check B_high thresholds
            is_core_general_cutoff = (
                scope.admission_type == AdmissionType.GENERAL
                and scope.metric_type in (MetricType.CUTOFF_SCORE, MetricType.CUTOFF_RANK)
            )
            if is_core_general_cutoff:
                meets_l2_direct = len(inlier_l2) >= cfg.general_b_high_l2_min
                meets_l2_mixed = (
                    len(inlier_l2) >= cfg.general_b_high_mixed_l2_min
                    and inlier_non_marketing_n_eff >= cfg.general_b_high_mixed_n_eff_min
                )
            else:
                meets_l2_direct = len(inlier_l2) >= cfg.other_b_high_l2_min
                meets_l2_mixed = (
                    len(inlier_l2) >= cfg.other_b_high_mixed_l2_min
                    and inlier_non_marketing_n_eff >= cfg.other_b_high_mixed_n_eff_min
                )

            meets_sample_gate = meets_l2_direct or meets_l2_mixed
            meets_platform_gate = len(inlier_non_marketing_platforms) >= cfg.b_high_min_platforms
            max_b_dispersion = max(2.5, 0.004 * scale_ref) if not is_rank_metric else 350.0
            dispersion_ok = dispersion_metric is None or dispersion_metric <= max_b_dispersion
            dominance_ok = not single_cluster_dominance_exceeded
            not_outlier_dominated = len(inlier_non_marketing) > len(outlier_clusters)

            meets_legacy_b_high = (
                meets_sample_gate
                and meets_platform_gate
                and dominance_ok
                and dispersion_ok
                and conflict_status in (ConflictStatus.CONSISTENT, ConflictStatus.MINOR_SPREAD)
                and len(failed_checks) == 0
                and center_value is not None
            )
            meets_multiplatform_consensus_b_high = (
                cfg.enable_multiplatform_consensus_b_high
                and len(inlier_l2) >= cfg.multiplatform_consensus_b_high_l2_min
                and len(inlier_non_marketing_platforms) >= cfg.multiplatform_consensus_b_high_platforms_min
                and inlier_non_marketing_n_eff >= cfg.multiplatform_consensus_b_high_n_eff_min
                and conflict_status == ConflictStatus.CONSISTENT
                and not bimodal_modes_summary
                and dominance_ok
                and dispersion_ok
                and not_outlier_dominated
                and len(failed_checks) == 0
                and center_value is not None
            )

            if meets_legacy_b_high or meets_multiplatform_consensus_b_high:
                if meets_legacy_b_high:
                    b_high_qualification_path = "l2_direct" if meets_l2_direct else "l2_mixed"
                else:
                    b_high_qualification_path = "multiplatform_consensus"
                confidence_grade = ConfidenceGrade.B_HIGH
                effective_status = EffectiveStatus.ACTIVE
                point_estimate = center_value
                can_enter_prediction = True
                # Only stable B_high (consistent + zero warnings + homogeneous score basis) can serve as safety anchor
                can_serve_safety_anchor = (
                    conflict_status == ConflictStatus.CONSISTENT
                    and len(warning_checks) == 0
                    and not mixed_score_basis
                )
                sample_bonus = min(0.10, 0.01 * inlier_non_marketing_n_eff)
                platform_bonus = min(0.05, 0.015 * max(0, len(inlier_non_marketing_platforms) - 1))
                warn_penalty = 0.05 * (len(warning_checks) + (1 if mixed_score_basis else 0))
                confidence_score = round(max(0.72, min(0.89, 0.75 + sample_bonus + platform_bonus - warn_penalty)), 4)
            else:
                # Candidate for C_medium vs D_low_lead
                # Single failed check forces downgrade; insufficient clusters -> D_low_lead
                has_c_support = (
                    inlier_non_marketing_n_eff >= 2.0
                    and len(inlier_non_marketing) >= 2
                    and conflict_status != ConflictStatus.INSUFFICIENT
                )
                if has_c_support and len(failed_checks) == 0:
                    confidence_grade = ConfidenceGrade.C_MEDIUM
                    effective_status = (
                        EffectiveStatus.DOWNGRADED
                        if (conflict_status == ConflictStatus.BIMODAL_SPLIT or single_cluster_dominance_exceeded)
                        else EffectiveStatus.ACTIVE
                    )
                    point_estimate = None  # Strict invariant: C_medium never fills point_estimate
                    # N4: Only ACTIVE C_medium interval facts enter prediction; DOWNGRADED facts stay offline.
                    can_enter_prediction = effective_status == EffectiveStatus.ACTIVE
                    can_serve_safety_anchor = False  # Strict invariant: C_medium never safety anchor
                    base_c = 0.50 if conflict_status == ConflictStatus.BIMODAL_SPLIT else 0.56
                    confidence_score = round(
                        max(0.45, min(0.71, base_c + min(0.12, 0.02 * inlier_non_marketing_n_eff) - 0.04 * len(warning_checks))),
                        4,
                    )
                    if not meets_sample_gate or not meets_platform_gate:
                        resolution_notes.append(
                            f"独立样本/平台门槛未达 B_high 要求(L2={len(inlier_l2)}, N_eff={inlier_non_marketing_n_eff}, 平台={len(inlier_non_marketing_platforms)})，降级为 C_medium（仅区间，不作保底锚点）。"
                        )
                    elif single_cluster_dominance_exceeded:
                        resolution_notes.append(
                            f"单一传播簇占比({single_cluster_share:.1%})超过 50% 红线，降级为 C_medium 且暂不入模。"
                        )
                elif has_c_support and len(failed_checks) == 1 and meets_sample_gate and meets_platform_gate:
                    # Strong evidence with 1 baseline failure -> downgrade from B_high to C_medium (offline)
                    confidence_grade = ConfidenceGrade.C_MEDIUM
                    effective_status = EffectiveStatus.DOWNGRADED
                    point_estimate = None
                    can_enter_prediction = False
                    can_serve_safety_anchor = False
                    confidence_score = 0.48
                    resolution_notes.append(
                        f"存在 1 项基准校验未通过({failed_checks[0].check_name})，由高置信降级为 C_medium（暂不入模）。"
                    )
                else:
                    confidence_grade = ConfidenceGrade.D_LOW_LEAD
                    effective_status = EffectiveStatus.DOWNGRADED
                    point_estimate = None
                    can_enter_prediction = False
                    can_serve_safety_anchor = False
                    confidence_score = round(min(0.40, 0.12 + 0.08 * inlier_non_marketing_n_eff), 4)
                    resolution_notes.append(
                        f"有效独立样本不足或校验未通过(簇={len(inlier_non_marketing)}, N_eff={inlier_non_marketing_n_eff})，定级为 D_low_lead 且禁止进入预测模型。"
                    )

    if mixed_score_basis and not is_reputation_metric:
        can_serve_safety_anchor = False
        resolution_notes.append(
            f"样本混用多种计分口径({sorted(b.value for b in known_score_bases)})，禁止作为保底锚点。"
        )

    # Final safety assertion of hard red-line invariants
    if confidence_grade in (ConfidenceGrade.C_MEDIUM, ConfidenceGrade.D_LOW_LEAD):
        point_estimate = None
        can_serve_safety_anchor = False
    if (
        confidence_grade == ConfidenceGrade.D_LOW_LEAD
        or effective_status in (EffectiveStatus.FROZEN_ANOMALY, EffectiveStatus.DOWNGRADED)
        or is_reputation_metric
    ):
        can_enter_prediction = False
        can_serve_safety_anchor = False
        if confidence_grade != ConfidenceGrade.A_OFFICIAL and confidence_grade != ConfidenceGrade.B_HIGH:
            point_estimate = None

    audit_log.append(
        StepAuditEntry(
            step=5,
            name="arbitration_grading_and_circuit_breaker",
            summary=(
                f"Grade={confidence_grade.value}, status={effective_status.value}, "
                f"score={confidence_score}, model={can_enter_prediction}, anchor={can_serve_safety_anchor}"
            ),
            details={
                "highest_evidence_tier": highest_tier.value,
                "inlier_l1_clusters": len(inlier_l1),
                "inlier_l2_clusters": len(inlier_l2),
                "inlier_n_eff": inlier_n_eff,
                "inlier_non_marketing_n_eff": inlier_non_marketing_n_eff,
                "inlier_non_marketing_platforms": len(inlier_non_marketing_platforms),
                "trigger_freeze": trigger_freeze,
                "confidence_grade": confidence_grade.value,
                "confidence_score": confidence_score,
                "b_high_qualification_path": b_high_qualification_path,
                "can_enter_prediction_model": can_enter_prediction,
                "can_serve_as_safety_anchor": can_serve_safety_anchor,
            },
        )
    )

    supporting_ids = sorted({m.raw.id for c in inlier_clusters for m in c.members})
    outlier_ids = sorted({m.raw.id for c in outlier_clusters for m in c.members})
    applicability = {
        "score_full_mark": target_full_mark,
        "score_bases_observed": sorted(b.value for b in score_bases_seen),
        "mixed_score_basis": mixed_score_basis,
        "cross_scale_converted_count": cross_scale_converted_count,
        "single_cluster_max_share": round(single_cluster_share, 4),
    }
    if is_reputation_metric:
        applicability["reputation_tag_summary"] = reputation_tag_counts

    return CalibratedFactOutput(
        fact_version=fact_version,
        engine_version=ENGINE_VERSION,
        effective_status=effective_status,
        city=scope.city,
        admission_unit=scope.admission_unit,
        district=scope.district,
        plan_district=scope.plan_district,
        school_id=scope.school_id,
        school_name=scope.school_name,
        school_code=scope.school_code,
        campus=scope.campus,
        reference_year=scope.reference_year,
        batch=scope.batch,
        admission_type=scope.admission_type,
        metric_type=scope.metric_type,
        point_estimate=point_estimate,
        interval_low=interval_low,
        interval_high=interval_high,
        rank_interval_low=rank_interval_low,
        rank_interval_high=rank_interval_high,
        percentile_low=percentile_low,
        percentile_high=percentile_high,
        score_full_mark=target_full_mark,
        applicability_conditions_json=applicability,
        highest_evidence_tier=highest_tier,
        raw_post_count=len(evidences),
        effective_independent_samples=inlier_n_eff,
        independent_platform_count=len(inlier_platforms),
        independent_cluster_count=len(inlier_clusters),
        dispersion_metric=dispersion_metric,
        confidence_grade=confidence_grade,
        confidence_score=confidence_score,
        can_enter_prediction_model=can_enter_prediction,
        can_serve_as_safety_anchor=can_serve_safety_anchor,
        conflict_status=conflict_status,
        cross_validation_checks_json={name: res.model_dump() for name, res in checks.items()},
        conflict_resolution_note=" ".join(resolution_notes) if resolution_notes else None,
        supporting_evidence_ids_json=supporting_ids,
        outlier_evidence_ids_json=outlier_ids,
        step_audit_log_json=[entry.model_dump() for entry in audit_log],
        evidence_updates=_build_evidence_updates(),
    )


# ---------------------------------------------------------------------------
# Step 3 & Step 4 Internal Pure Helpers
# ---------------------------------------------------------------------------


def _mode_matches_scope_track(mode: Sequence[_PropagationCluster], scope_track: str) -> bool:
    tags = [c.sub_track_tag for c in mode if c.sub_track_tag]
    return bool(tags) and all(t == scope_track for t in tags)


def _mode_explicitly_other_track(mode: Sequence[_PropagationCluster], scope_track: str) -> bool:
    tags = [c.sub_track_tag for c in mode if c.sub_track_tag]
    return bool(tags) and all(t != scope_track for t in tags)


def _reject_extreme_outliers(
    clusters: Sequence[_PropagationCluster],
    *,
    min_scale: float,
    min_delta: float,
) -> tuple[list[_PropagationCluster], list[_PropagationCluster]]:
    numeric_clusters = [c for c in clusters if c.value is not None]
    if len(numeric_clusters) < 3:
        return list(clusters), []
    vals = [c.value for c in numeric_clusters if c.value is not None]
    weights = [c.estimation_weight for c in numeric_clusters]
    med = _weighted_median(vals, weights)
    mad, iqr = _compute_mad_and_iqr(vals)
    robust_sigma = max(1.4826 * mad, (iqr / 1.349) * 0.75, min_scale)
    cutoff = max(3.5 * robust_sigma, min_delta)

    inliers: list[_PropagationCluster] = []
    outliers: list[_PropagationCluster] = []
    for cluster in numeric_clusters:
        if cluster.highest_tier != EvidenceTier.L1 and cluster.value is not None and abs(cluster.value - med) > cutoff:
            outliers.append(cluster)
        else:
            inliers.append(cluster)

    if not inliers:
        return list(numeric_clusters), []
    return inliers, outliers


def _run_step4_checks(
    *,
    scope: CalibrationScope,
    ctx: CrossValidationContext,
    target_full_mark: float | None,
    target_rank_table: ScoreRankTable | None,
    inlier_clusters: Sequence[_PropagationCluster],
    center_value: float | None,
    rank_low: int | None,
    rank_high: int | None,
    pct_low: float | None,
    pct_high: float | None,
) -> dict[str, CrossValidationCheckResult]:
    results: dict[str, CrossValidationCheckResult] = {}
    if scope.metric_type == MetricType.REPUTATION_TAG:
        for check_name in (
            "score_rank_consistency",
            "inter_school_hierarchy",
            "historical_rank_trend",
            "quota_capacity_conservation",
        ):
            results[check_name] = CrossValidationCheckResult(
                check_name=check_name,
                status="skipped_no_baseline",
                detail="口碑标签(reputation_tag)为非数值指标，显式跳过数值基准校验。",
            )
        return results

    scale_ref = target_full_mark or 640.0
    is_rank_metric = scope.metric_type == MetricType.CUTOFF_RANK
    center_rank = (
        round((rank_low + rank_high) / 2.0)
        if rank_low is not None and rank_high is not None
        else None
    )
    center_pct = (
        (pct_low + pct_high) / 2.0
        if pct_low is not None and pct_high is not None
        else None
    )

    # Check 1: Score-rank bidirectional self-consistency (B2: strictly distinguish SCORE_METRICS vs CUTOFF_RANK)
    if is_rank_metric or scope.metric_type not in SCORE_METRICS:
        results["score_rank_consistency"] = CrossValidationCheckResult(
            check_name="score_rank_consistency",
            status="skipped_no_baseline",
            detail=f"当前指标为位次/非分制口径({scope.metric_type.value})，不适用分数-位次一分一段双向校验，显式跳过。",
        )
    else:
        reported_rank_pairs = [
            (m.value, m.raw.reported_rank)
            for c in inlier_clusters
            for m in c.members
            if m.raw.metric_type in SCORE_METRICS
            and m.converted_from_scale is None
            and m.value is not None
            and m.raw.reported_rank is not None
        ]
        if target_rank_table is None or not reported_rank_pairs:
            results["score_rank_consistency"] = CrossValidationCheckResult(
                check_name="score_rank_consistency",
                status="skipped_no_baseline",
                detail="缺少目标年份一分一段表或样本未报告对应位次，显式跳过分数-位次双向自洽校验。",
            )
        else:
            max_score_gap = 0.0
            max_rel_rank_err = 0.0
            for score_val, rep_rank in reported_rank_pairs:
                expected_rank, _ = _score_to_rank_and_percentile(target_rank_table, score_val)
                expected_score = _rank_or_percentile_to_score(target_rank_table, rank=rep_rank)
                rel_err = abs(rep_rank - expected_rank) / max(expected_rank, 100)
                score_gap = abs(score_val - expected_score) if expected_score is not None else 0.0
                max_rel_rank_err = max(max_rel_rank_err, rel_err)
                max_score_gap = max(max_score_gap, score_gap)

            pass_score_tol = max(3.0, 0.005 * scale_ref)
            warn_score_tol = max(8.0, 0.0125 * scale_ref)
            if max_score_gap <= pass_score_tol and max_rel_rank_err <= 0.12:
                status_1 = "passed"
                detail_1 = f"分数与报告位次双向自洽（最大等效分差 {max_score_gap:.2f}，位次相对误差 {max_rel_rank_err:.1%}）。"
            elif max_score_gap <= warn_score_tol and max_rel_rank_err <= 0.25:
                status_1 = "warning"
                detail_1 = f"分数与报告位次存在轻度偏差（最大等效分差 {max_score_gap:.2f}，位次相对误差 {max_rel_rank_err:.1%}）。"
            else:
                status_1 = "failed"
                detail_1 = f"分数与报告位次严重不自洽（最大等效分差 {max_score_gap:.2f}，位次相对误差 {max_rel_rank_err:.1%}）。"
            results["score_rank_consistency"] = CrossValidationCheckResult(
                check_name="score_rank_consistency",
                status=status_1,
                detail=detail_1,
                metrics={
                    "pair_count": len(reported_rank_pairs),
                    "max_score_gap": round(max_score_gap, 2),
                    "max_relative_rank_error": round(max_rel_rank_err, 4),
                },
            )

    # Check 2: Inter-school hierarchy ordering check
    if not ctx.peer_school_hierarchy or (center_value is None and center_rank is None):
        results["inter_school_hierarchy"] = CrossValidationCheckResult(
            check_name="inter_school_hierarchy",
            status="skipped_no_baseline",
            detail="未提供校际梯队基准约束或当前无有效估计值，显式跳过校际序关系校验。",
        )
    else:
        severe_violations: list[str] = []
        minor_violations: list[str] = []
        checked_peers = 0
        for peer in ctx.peer_school_hierarchy:
            if center_rank is not None and peer.peer_rank is not None:
                checked_peers += 1
                # Lower rank number = stronger school
                if peer.relation == "higher_than_target":
                    inversion = peer.peer_rank - center_rank
                else:
                    inversion = center_rank - peer.peer_rank
                if inversion > peer.tolerance_rank * 2.5:
                    severe_violations.append(f"{peer.peer_school_name}(位次倒挂 {inversion})")
                elif inversion > peer.tolerance_rank:
                    minor_violations.append(f"{peer.peer_school_name}(轻度倒挂 {inversion})")
            elif not is_rank_metric and center_value is not None and peer.peer_score is not None:
                if (
                    peer.peer_score_full_mark is not None
                    and target_full_mark is not None
                    and abs(peer.peer_score_full_mark - target_full_mark) > 1.0
                ):
                    continue
                checked_peers += 1
                if peer.relation == "higher_than_target":
                    inversion_s = center_value - peer.peer_score
                else:
                    inversion_s = peer.peer_score - center_value
                if inversion_s > peer.tolerance_score * 2.5:
                    severe_violations.append(f"{peer.peer_school_name}(分值倒挂 {inversion_s:.1f})")
                elif inversion_s > peer.tolerance_score:
                    minor_violations.append(f"{peer.peer_school_name}(轻度倒挂 {inversion_s:.1f})")

        if checked_peers == 0:
            results["inter_school_hierarchy"] = CrossValidationCheckResult(
                check_name="inter_school_hierarchy",
                status="skipped_no_baseline",
                detail="校际梯队基准与当前估计口径不可直接比较，显式跳过校际序关系校验。",
            )
        elif severe_violations or len(minor_violations) >= 2:
            results["inter_school_hierarchy"] = CrossValidationCheckResult(
                check_name="inter_school_hierarchy",
                status="failed",
                detail="校际梯队序关系出现反常倒挂：" + "；".join(severe_violations + minor_violations),
                metrics={
                    "checked_peers": checked_peers,
                    "severe_violations": severe_violations,
                    "minor_violations": minor_violations,
                },
            )
        elif minor_violations:
            results["inter_school_hierarchy"] = CrossValidationCheckResult(
                check_name="inter_school_hierarchy",
                status="warning",
                detail="校际梯队序关系存在轻度交叉：" + "；".join(minor_violations),
                metrics={"checked_peers": checked_peers, "minor_violations": minor_violations},
            )
        else:
            results["inter_school_hierarchy"] = CrossValidationCheckResult(
                check_name="inter_school_hierarchy",
                status="passed",
                detail=f"与 {checked_peers} 所参照校梯队序关系一致，无反常倒挂。",
                metrics={"checked_peers": checked_peers},
            )

    # Check 3: 3-year historical rank / percentile trend check
    hist_recent = [
        b
        for b in ctx.historical_baselines
        if (scope.reference_year - 3) <= b.reference_year <= (scope.reference_year - 1)
    ]
    hist_pcts: list[float] = []
    hist_ranks: list[int] = []
    hist_same_scale_scores: list[float] = []
    for b in hist_recent:
        if b.cutoff_percentile is not None:
            hist_pcts.append(b.cutoff_percentile)
        elif b.cutoff_rank is not None:
            hist_ranks.append(b.cutoff_rank)
        elif b.cutoff_score is not None and b.score_full_mark is not None:
            b_table = _find_score_rank_table(
                ctx.score_rank_tables, year=b.reference_year, score_full_mark=b.score_full_mark
            )
            if b_table is not None:
                b_rank, b_pct = _score_to_rank_and_percentile(b_table, b.cutoff_score)
                hist_ranks.append(b_rank)
                if b_pct is not None:
                    hist_pcts.append(b_pct)
            elif not is_rank_metric and target_full_mark is not None and abs(b.score_full_mark - target_full_mark) <= 1.0:
                hist_same_scale_scores.append(b.cutoff_score)

    if center_pct is not None and hist_pcts:
        hist_med_pct = float(median(hist_pcts))
        delta_pp = abs(center_pct - hist_med_pct) * 100.0
        if delta_pp <= 3.0:
            st3, dt3 = "passed", f"与近3年历史百分位中位数({hist_med_pct:.2%})偏差 {delta_pp:.2f}pp，趋势稳定。"
        elif delta_pp <= 7.0:
            st3, dt3 = "warning", f"与近3年历史百分位中位数({hist_med_pct:.2%})偏差 {delta_pp:.2f}pp，存在明显波动。"
        else:
            st3, dt3 = "failed", f"与近3年历史百分位中位数({hist_med_pct:.2%})偏差 {delta_pp:.2f}pp，出现异常大幅波动。"
        results["historical_rank_trend"] = CrossValidationCheckResult(
            check_name="historical_rank_trend",
            status=st3,
            detail=dt3,
            metrics={"historical_median_percentile": round(hist_med_pct, 6), "delta_pp": round(delta_pp, 3)},
        )
    elif center_rank is not None and hist_ranks:
        hist_med_rank = float(median(hist_ranks))
        rel_shift = abs(center_rank - hist_med_rank) / max(hist_med_rank, 100.0)
        if rel_shift <= 0.25:
            st3, dt3 = "passed", f"与近3年历史位次中位数({hist_med_rank:.0f})相对偏差 {rel_shift:.1%}，趋势稳定。"
        elif rel_shift <= 0.45:
            st3, dt3 = "warning", f"与近3年历史位次中位数({hist_med_rank:.0f})相对偏差 {rel_shift:.1%}，波动偏大。"
        else:
            st3, dt3 = "failed", f"与近3年历史位次中位数({hist_med_rank:.0f})相对偏差 {rel_shift:.1%}，异常大幅波动。"
        results["historical_rank_trend"] = CrossValidationCheckResult(
            check_name="historical_rank_trend",
            status=st3,
            detail=dt3,
            metrics={"historical_median_rank": round(hist_med_rank, 1), "relative_shift": round(rel_shift, 4)},
        )
    elif not is_rank_metric and center_value is not None and hist_same_scale_scores:
        hist_med_score = float(median(hist_same_scale_scores))
        delta_score = abs(center_value - hist_med_score)
        if delta_score <= 15.0:
            st3, dt3 = "passed", f"与近3年同分制历史中位数({hist_med_score:.1f})相差 {delta_score:.1f} 分，处于正常区间。"
        elif delta_score <= 28.0:
            st3, dt3 = "warning", f"与近3年同分制历史中位数({hist_med_score:.1f})相差 {delta_score:.1f} 分，波动较大。"
        else:
            st3, dt3 = "failed", f"与近3年同分制历史中位数({hist_med_score:.1f})相差 {delta_score:.1f} 分，异常偏离。"
        results["historical_rank_trend"] = CrossValidationCheckResult(
            check_name="historical_rank_trend",
            status=st3,
            detail=dt3,
            metrics={"historical_median_score": round(hist_med_score, 2), "delta_score": round(delta_score, 2)},
        )
    else:
        results["historical_rank_trend"] = CrossValidationCheckResult(
            check_name="historical_rank_trend",
            status="skipped_no_baseline",
            detail="缺少近3年可比历史位次/基准线，显式跳过历史位次趋势校验。",
        )

    # Check 4: Quota capacity conservation check (N3: require real rank bounds + containment check)
    qctx = ctx.quota_capacity_context
    has_capacity_bounds = qctx is not None and (
        qctx.expected_rank_floor is not None
        or qctx.expected_rank_ceiling is not None
        or qctx.higher_tier_cumulative_quota is not None
    )
    if qctx is None or rank_low is None or rank_high is None or not has_capacity_bounds:
        results["quota_capacity_conservation"] = CrossValidationCheckResult(
            check_name="quota_capacity_conservation",
            status="skipped_no_baseline",
            detail="缺少前序累计计划/理论位次上下界或校准位次，显式跳过招生计划容量守恒校验。",
        )
    else:
        floor = qctx.expected_rank_floor
        ceiling = qctx.expected_rank_ceiling
        if floor is None and qctx.higher_tier_cumulative_quota is not None:
            floor = max(1, int(qctx.higher_tier_cumulative_quota * qctx.yield_rate_min))
        if ceiling is None and qctx.higher_tier_cumulative_quota is not None:
            ceiling = int(
                (qctx.higher_tier_cumulative_quota + qctx.planned_quota) * qctx.yield_rate_max
            ) + max(500, qctx.planned_quota)
        if floor is None:
            floor = 1
        if ceiling is None:
            ceiling = qctx.total_candidates or max(rank_high, floor + qctx.planned_quota * 10)

        warn_margin = max(250, int((ceiling - floor) * 0.20))
        # Containment check: full calibrated rank interval must fit within [floor, ceiling]
        if rank_low >= floor and rank_high <= ceiling:
            st4 = "passed"
            dt4 = f"校准位次 [{rank_low}, {rank_high}] 完整落在招生计划容量合理区间 [{floor}, {ceiling}] 内。"
        elif rank_low >= max(1, floor - warn_margin) and rank_high <= ceiling + warn_margin:
            st4 = "warning"
            dt4 = f"校准位次 [{rank_low}, {rank_high}] 轻度超出招生计划容量区间 [{floor}, {ceiling}]。"
        else:
            st4 = "failed"
            dt4 = f"校准位次 [{rank_low}, {rank_high}] 严重违背招生计划容量守恒区间 [{floor}, {ceiling}]。"
        results["quota_capacity_conservation"] = CrossValidationCheckResult(
            check_name="quota_capacity_conservation",
            status=st4,
            detail=dt4,
            metrics={
                "planned_quota": qctx.planned_quota,
                "expected_rank_floor": floor,
                "expected_rank_ceiling": ceiling,
                "calibrated_rank_interval": [rank_low, rank_high],
                "check_mode": "interval_containment",
            },
        )

    return results
