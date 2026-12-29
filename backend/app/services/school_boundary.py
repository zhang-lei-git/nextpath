from dataclasses import dataclass


@dataclass(frozen=True)
class SchoolAdmissionObservation:
    school: str
    reference_year: int
    rank: int
    candidate_count: int
    plan: int | None = None
    previous_year_plan: int | None = None
    batch: str | None = None
    anomaly: bool = False
    target_plan: int | None = None
    target_plan_base: int | None = None
    rank_low: int | None = None
    rank_high: int | None = None
    citywide_plan_ratio: float | None = None


@dataclass(frozen=True)
class SchoolBoundary:
    school: str
    rank_range: tuple[int, int]
    percentile_range: tuple[float, float]
    confidence: str
    observation_count: int
    reasons: tuple[str, ...]


class SchoolBoundaryModel:
    version = "school-boundary-weighted-v1"

    def __init__(self, parameters: dict | None = None) -> None:
        self.parameters = parameters or {}

    def estimate(
        self,
        school: str,
        observations: tuple[SchoolAdmissionObservation, ...],
        target_candidate_count: int,
    ) -> SchoolBoundary | None:
        usable = sorted((item for item in observations if 0 < item.rank <= item.candidate_count), key=lambda item: item.reference_year, reverse=True)
        if not usable or target_candidate_count <= 0:
            return None
        if str(self.parameters.get("boundary_mode", "legacy_v1")) == "supply_heteroscedastic_v2":
            return self._estimate_supply_heteroscedastic_v2(school, usable, target_candidate_count)
        decay = min(1.0, max(0.1, float(self.parameters.get("year_decay", 0.75))))
        weighted: list[tuple[float, float]] = []
        anomaly_count = 0
        for item in usable:
            percentile = item.rank / item.candidate_count * 100
            weight = decay ** (usable[0].reference_year - item.reference_year)
            if item.anomaly:
                weight *= float(self.parameters.get("anomaly_weight", 0.35))
                anomaly_count += 1
            weighted.append((percentile, weight))
        center = sum(value * weight for value, weight in weighted) / sum(weight for _, weight in weighted)
        latest = usable[0]
        plan_change = None
        if latest.target_plan and latest.target_plan_base:
            plan_change = (latest.target_plan - latest.target_plan_base) / latest.target_plan_base
        elif latest.plan and latest.previous_year_plan and self.parameters.get("legacy_historical_plan_adjustment", True):
            plan_change = (latest.plan - latest.previous_year_plan) / latest.previous_year_plan
        if plan_change is not None:
            adjustment = plan_change * float(self.parameters.get("plan_elasticity", 0.7))
            limit = float(self.parameters.get("max_plan_adjustment_ratio", 0.3))
            center *= 1 + max(-limit, min(limit, adjustment))
        center = min(99.99, max(0.01, center))
        deviation = sum(abs(value - center) * weight for value, weight in weighted) / sum(weight for _, weight in weighted)
        half_width = max(float(self.parameters.get("minimum_boundary_width_pp", 0.8)), deviation)
        if len(usable) < int(self.parameters.get("preferred_observation_count", 3)):
            half_width += float(self.parameters.get("sparse_data_extra_width_pp", 1.5))
        if anomaly_count:
            half_width += float(self.parameters.get("anomaly_extra_width_pp", 0.8))
        low = max(0.01, center - half_width)
        high = min(100.0, center + half_width)
        rank_range = (max(1, round(low / 100 * target_candidate_count)), max(1, round(high / 100 * target_candidate_count)))
        reasons = [f"已参考近 {len(usable)} 年录取位置"]
        if plan_change is not None:
            reasons.append("已结合最新招生计划变化")
        if anomaly_count:
            reasons.append("异常年份已降低权重")
        confidence = "high" if len(usable) >= 3 and not anomaly_count else "medium" if len(usable) >= 2 else "low"
        return SchoolBoundary(
            school=school,
            rank_range=rank_range,
            percentile_range=(round(low, 2), round(high, 2)),
            confidence=confidence,
            observation_count=len(usable),
            reasons=tuple(reasons),
        )

    def _estimate_supply_heteroscedastic_v2(
        self,
        school: str,
        usable: list[SchoolAdmissionObservation],
        target_candidate_count: int,
    ) -> SchoolBoundary:
        decay = min(1.0, max(0.1, float(self.parameters.get("year_decay", 0.75))))
        anomaly_weight = float(self.parameters.get("anomaly_weight", 0.35))
        latest = usable[0]
        citywide_ratio = latest.citywide_plan_ratio
        if citywide_ratio is None:
            citywide_ratio = next((item.citywide_plan_ratio for item in usable if item.citywide_plan_ratio is not None), None)
        use_absolute_rank = citywide_ratio is not None

        weighted_ranks: list[tuple[float, float]] = []
        weighted_spreads: list[tuple[float, float]] = []
        anomaly_count = 0
        for item in usable:
            if item.rank_low is not None and item.rank_high is not None and 0 < item.rank_low <= item.rank_high:
                obs_rank = (item.rank_low + item.rank_high) / 2.0
                obs_spread = (item.rank_high - item.rank_low) / 2.0
            else:
                obs_rank = float(item.rank)
                obs_spread = 0.0
            scale = 1.0 if use_absolute_rank else (target_candidate_count / item.candidate_count)
            mapped_rank = obs_rank * scale
            mapped_spread = obs_spread * scale
            weight = decay ** (latest.reference_year - item.reference_year)
            if item.anomaly:
                weight *= anomaly_weight
                anomaly_count += 1
            weighted_ranks.append((mapped_rank, weight))
            weighted_spreads.append((mapped_spread, weight))

        total_weight = sum(weight for _, weight in weighted_ranks)
        r_hist = sum(rank * weight for rank, weight in weighted_ranks) / total_weight
        source_spread_half = sum(spread * weight for spread, weight in weighted_spreads) / total_weight
        historical_deviation = (
            sum(abs(rank - r_hist) * weight for rank, weight in weighted_ranks) / total_weight
            if len(usable) > 1
            else 0.0
        )

        citywide_supply_weight = float(self.parameters.get("citywide_supply_weight", 0.5))
        school_seat_weight = float(self.parameters.get("school_seat_weight", 0.5))
        max_ratio = float(self.parameters.get("max_plan_adjustment_ratio", 0.3))

        effective_ratio = 1.0
        if citywide_ratio is not None and citywide_ratio > 0:
            ratio_delta = max(-max_ratio, min(max_ratio, float(citywide_ratio) - 1.0))
            effective_ratio = 1.0 + ratio_delta

        seat_delta = 0.0
        has_seat_delta = False
        if latest.target_plan is not None and latest.target_plan_base is not None:
            seat_delta = float(latest.target_plan - latest.target_plan_base)
            has_seat_delta = True
        elif latest.plan is not None and latest.previous_year_plan is not None and self.parameters.get("legacy_historical_plan_adjustment", False):
            seat_delta = float(latest.plan - latest.previous_year_plan)
            has_seat_delta = True

        r_center = r_hist * (1.0 + citywide_supply_weight * (effective_ratio - 1.0)) + school_seat_weight * seat_delta
        r_center = min(float(target_candidate_count), max(1.0, r_center))

        min_rank_half_width = float(self.parameters.get("min_rank_half_width", 450.0))
        relative_rank_width = float(self.parameters.get("relative_rank_width", 0.06))
        supply_envelope_weight = float(self.parameters.get("supply_envelope_weight", 1.0))
        supply_envelope_half = supply_envelope_weight * (
            0.5 * abs(r_hist * (effective_ratio - 1.0)) + 0.5 * abs(seat_delta)
        )

        preferred_obs = int(self.parameters.get("preferred_observation_count", 3))
        sparse_extra = 0.0
        if len(usable) < preferred_obs:
            sparse_extra = max(
                float(self.parameters.get("sparse_extra_min_rank", 100.0)),
                float(self.parameters.get("sparse_extra_rank_ratio", 0.02)) * r_center,
            )
        if anomaly_count:
            sparse_extra += max(
                float(self.parameters.get("anomaly_extra_min_rank", 150.0)),
                float(self.parameters.get("anomaly_extra_rank_ratio", 0.03)) * r_center,
            )

        base_half = max(min_rank_half_width, relative_rank_width * r_center, historical_deviation)
        half_rank = base_half + source_spread_half + supply_envelope_half + sparse_extra

        rank_low = max(1, round(r_center - half_rank))
        rank_high = min(target_candidate_count, max(rank_low, round(r_center + half_rank)))
        pct_low = round(max(0.01, rank_low / target_candidate_count * 100.0), 2)
        pct_high = round(min(100.0, max(pct_low, rank_high / target_candidate_count * 100.0)), 2)

        reasons = [f"已参考近 {len(usable)} 年录取位置"]
        if citywide_ratio is not None or has_seat_delta:
            reasons.append("已结合最新招生计划供给变化")
        if source_spread_half > 0:
            reasons.append("已保留多源历史参考区间")
        if anomaly_count:
            reasons.append("异常年份已降低权重")
        confidence = "high" if len(usable) >= 3 and not anomaly_count else "medium" if len(usable) >= 2 else "low"
        return SchoolBoundary(
            school=school,
            rank_range=(rank_low, rank_high),
            percentile_range=(pct_low, pct_high),
            confidence=confidence,
            observation_count=len(usable),
            reasons=tuple(reasons),
        )
