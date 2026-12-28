from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.data_repository import DataRepository


@dataclass(frozen=True)
class PublishedSchoolReference:
    name: str
    score: float
    source: str
    reference_year: int = 0
    rank: int | None = None
    candidate_count: int | None = None
    plan: int | None = None
    previous_year_plan: int | None = None
    batch: str | None = None
    anomaly: bool = False
    admission_type: str | None = None
    school_code: str | None = None
    campus: str | None = None
    rank_kind: str | None = None
    target_plan: int | None = None
    target_plan_base: int | None = None
    fact_id: str | None = None


@dataclass(frozen=True)
class PublishedReferenceData:
    reference_year: int
    release_id: str | None = None
    rank_source: str | None = None
    rank_points: tuple[tuple[float, int], ...] = ()
    school_references: tuple[PublishedSchoolReference, ...] = ()
    policy_summary: str | None = None
    rank_full_mark: float | None = None
    candidate_count: int | None = None
    release_ids: tuple[str, ...] = ()
    candidate_count_range: tuple[int, int] | None = None
    candidate_count_confidence: str = "unknown"
    curve_reference_years: tuple[int, ...] = ()
    target_candidate_count: int | None = None
    population_evidence_ids: tuple[str, ...] = ()
    school_plans: tuple[dict, ...] = ()
    population_basis: str | None = None
    require_compatible_curve: bool = False
    public_control_line_score: float | None = None

    @property
    def has_any_fact(self) -> bool:
        return bool(self.rank_points or self.school_references or self.policy_summary or self.school_plans)


class PublishedReferenceDataService:
    """Reads only facts included in the latest published release."""

    def __init__(self, session: AsyncSession) -> None:
        self.repository = DataRepository(session)

    async def load(
        self, region: str, reference_year: int, *, as_of: datetime | None = None
    ) -> PublishedReferenceData | None:
        release = await self.repository.latest_release(region, reference_year, as_of=as_of)
        return await self._from_release(release, reference_year) if release else None

    async def load_latest_historical(
        self, region: str, before_year: int, *, as_of: datetime | None = None
    ) -> PublishedReferenceData | None:
        """Only returns data that existed before the student's target examination year."""
        release = await self.repository.latest_release_before(region, before_year, as_of=as_of)
        return await self._from_release(release, release.reference_year) if release else None

    async def load_historical_bundle(
        self, region: str, before_year: int, *, as_of: datetime | None = None, limit: int = 5
    ) -> PublishedReferenceData | None:
        releases = await self.repository.latest_releases_before(region, before_year, as_of=as_of, limit=limit)
        datasets = [await self._from_release(release, release.reference_year) for release in releases]
        datasets = [item for item in datasets if item]
        if not datasets:
            return None
        latest = next((item for item in datasets if item.rank_points), datasets[0])
        curve_source = next((item for item in datasets if item.rank_points and item.candidate_count
                             and max(rank for _, rank in item.rank_points) <= item.candidate_count), latest)
        max_rank = max((rank for _, rank in curve_source.rank_points), default=0)
        declared = curve_source.candidate_count
        if declared and declared >= max_rank:
            candidate_count, count_range, confidence = declared, (declared, declared), "declared"
            if curve_source.population_basis == 'estimated_from_reference_table':
                count_range, confidence = None, 'historical_working_estimate'
        else:
            # This is a numerical rank-axis normalizer, NOT an estimate of the
            # entire cohort. A truncated curve supplies a lower bound only;
            # it cannot justify either a total or a percentage uplift.
            candidate_count, count_range, confidence = max_rank or None, None, "rank_coordinate_only"
        # Only released, scope-matched observations/estimates may replace the
        # conditional rank coordinate. City-wide figures cannot stand in for
        # the independent 城六区 admission unit.
        population_evidence_ids = []
        population_release_ids = []
        target_population = None
        target_range = None
        for year in (curve_source.reference_year, before_year):
            release = await self.repository.latest_release(region, year, as_of=as_of)
            if not release:
                continue
            facts = await self.repository.facts_in_release(release.id, 'admission')
            facts = [fact for fact in facts if fact.field == '考生规模'
                     and fact.scope.get('admission_unit') == region
                     and fact.scope.get('grade') == 9 and fact.scope.get('cohort_year') == year
                     and fact.scope.get('metric') in {'exam_participants', 'eligible_candidates'}
                     and fact.value.get('kind') in ({'actual'} if year == curve_source.reference_year else {'actual', 'reviewed_estimate'})]
            # Conflicting released totals must be reconciled in governance,
            # never resolved by the ordering of database rows.
            signatures = {(str(fact.value.get('count')), str(fact.value.get('range'))) for fact in facts}
            if len(signatures) > 1:
                continue
            for fact in facts:
                if fact.field != '考生规模' or fact.scope.get('admission_unit') != region:
                    continue
                if (fact.scope.get('grade') != 9 or fact.scope.get('cohort_year') != year
                    or fact.scope.get('metric') not in {'exam_participants', 'eligible_candidates'}
                    or fact.value.get('kind') not in {'actual', 'reviewed_estimate'}):
                    continue
                count = fact.value.get('count')
                if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                    continue
                if year == curve_source.reference_year and fact.value.get('kind') == 'actual' and count >= max_rank:
                    candidate_count, count_range, confidence = count, (count, count), 'released_actual_history'
                    population_evidence_ids.extend(fact.evidence_ids)
                    population_release_ids.append(release.id)
                elif year == before_year:
                    bounds = fact.value.get('range', [count,count])
                    if not isinstance(bounds,list) or len(bounds)!=2 or any(isinstance(v,bool) or not isinstance(v,int) for v in bounds) or not 0 < bounds[0] <= count <= bounds[1]:
                        continue
                    target_population, target_range = count, tuple(bounds)
                    population_evidence_ids.extend(fact.evidence_ids)
                    population_release_ids.append(release.id)
        # A target population alone cannot repair an unknown historical
        # denominator: target / truncated cumulative rank is not a growth ratio.
        if confidence == 'rank_coordinate_only':
            target_population, target_range = None, None
        if target_population is not None:
            count_range = target_range
        plans = [plan for dataset in datasets for plan in dataset.school_plans]
        target_release = await self.repository.latest_release(region, before_year, as_of=as_of)
        if target_release:
            target_dataset = await self._from_release(target_release, before_year)
            if target_dataset:
                plans.extend(target_dataset.school_plans)
        target_plans = [plan for plan in plans if plan['year'] == before_year]
        def attach_plan(reference):
            # Identity must match a unique admission route; ambiguous names remain unresolved.
            matches = [plan for plan in plans if plan['year'] <= before_year and plan['name'] == reference.name
                       and (not reference.school_code or plan.get('school_code') == reference.school_code)
                       and (not reference.campus or plan.get('campus') == reference.campus)]
            def unique_plan(year):
                rows = [plan for plan in matches if plan['year'] == year and plan.get('school_code') and plan.get('campus')]
                return rows[0]['plan'] if len(rows) == 1 else None
            # Do not attach scoped plans to unresolved legacy identities when multiple campus codes occur.
            identities={(plan['school_code'],plan['campus']) for plan in matches if plan.get('school_code') and plan.get('campus')}
            if len(identities)>1:return reference
            historical_plan = unique_plan(reference.reference_year)
            previous_plan = unique_plan(reference.reference_year - 1)
            # Apply only the target-year plan against the latest observed year. A past
            # expansion is already reflected in its subsequent actual cutoff.
            return replace(reference, plan=historical_plan or reference.plan,
                           previous_year_plan=previous_plan or reference.previous_year_plan,
                           target_plan=unique_plan(before_year), target_plan_base=historical_plan)
        references = []
        for item in datasets:
            for ref in item.school_references:
                ref = replace(ref, candidate_count=candidate_count) if item.reference_year == curve_source.reference_year else ref
                references.append(attach_plan(ref))
        return PublishedReferenceData(
            reference_year=curve_source.reference_year,
            release_id=curve_source.release_id,
            rank_source=curve_source.rank_source,
            rank_points=curve_source.rank_points,
            school_references=tuple(references),
            policy_summary=latest.policy_summary,
            rank_full_mark=curve_source.rank_full_mark,
            candidate_count=candidate_count,
            release_ids=tuple(dict.fromkeys([item.release_id for item in datasets if item.release_id] + population_release_ids + ([target_release.id] if target_plans and target_release else []))),
            candidate_count_range=count_range,
            candidate_count_confidence=confidence,
            curve_reference_years=tuple(item.reference_year for item in datasets if item.rank_points),
            target_candidate_count=target_population,
            population_evidence_ids=tuple(dict.fromkeys(population_evidence_ids)),
            school_plans=tuple(plans),
            population_basis=curve_source.population_basis,
            require_compatible_curve=curve_source.require_compatible_curve,
            public_control_line_score=(
                curve_source.public_control_line_score
                if curve_source.public_control_line_score is not None
                else latest.public_control_line_score
            ),
        )

    async def _from_release(self, release, reference_year: int) -> PublishedReferenceData | None:
        admissions = await self.repository.facts_in_release(release.id, "admission")
        policies = await self.repository.facts_in_release(release.id, "policy")
        rank_points: tuple[tuple[float, int], ...] = ()
        rank_source: str | None = None
        rank_full_mark: float | None = None
        candidate_count: int | None = None
        population_basis: str | None = None
        require_compatible_curve = False
        curve_fact_id = None
        school_references: list[PublishedSchoolReference] = []
        plan_by_school: dict[tuple, tuple[int | None, int | None]] = {}
        school_plans = []
        public_control_line_score: float | None = None
        control_line_priority = 99

        for fact in admissions:
            if fact.field == "普高录取控制线":
                raw_score = fact.value.get("score")
                if isinstance(raw_score, (float, int)) and not isinstance(raw_score, bool) and float(raw_score) > 0:
                    conf_prio = {"official": 0, "verified": 1, "observation": 2}.get(fact.confidence, 3)
                    if conf_prio < control_line_priority:
                        public_control_line_score = float(raw_score)
                        control_line_priority = conf_prio
            elif fact.field == "一分一段参考点":
                curve_fact_id = fact.id
                points = fact.value.get("points", [])
                parsed_points = []
                for point in points:
                    if isinstance(point, list | tuple) and len(point) == 2:
                        parsed_points.append((float(point[0]), int(point[1])))
                rank_points = tuple(sorted(parsed_points, reverse=True))
                rank_source = fact.value.get("source") or "已发布一分一段参考数据"
                max_score = fact.value.get("max_score")
                rank_full_mark = float(max_score) if isinstance(max_score, (float, int)) else None
                base = fact.value.get("candidate_count")
                candidate_count = int(base) if isinstance(base, (float, int)) else None
                population_basis = fact.value.get("population_basis")
                require_compatible_curve = fact.value.get("require_compatible_curve") is True
            elif fact.field == "招生计划":
                if fact.scope.get('admission_type') == '统招' and fact.scope.get('school_code') and fact.scope.get('campus'):
                    count = fact.value.get('plan')
                    if isinstance(count,int) and not isinstance(count,bool) and count > 0:
                        school_plans.append(dict(year=reference_year,name=fact.entity_name,school_code=fact.scope['school_code'],campus=fact.scope['campus'],plan=count))
                plan_key = (fact.entity_name, fact.scope.get("school_code"), fact.scope.get("campus"), fact.scope.get("admission_type"))
                plan_by_school[plan_key] = (
                    int(fact.value["plan"]) if isinstance(fact.value.get("plan"), (float, int)) else None,
                    int(fact.value["previous_year_plan"]) if isinstance(fact.value.get("previous_year_plan"), (float, int)) else None,
                )

        allowed_batches = ('第一批次', '第二批次', '正常批', '普通批')
        def scoped_unified(fact):
            return fact.scope.get('admission_type') == '统招' and (
                fact.scope.get('batch') in allowed_batches
                or (fact.scope.get('evidence_kind') == 'cross_checked_public_reference'
                    and fact.scope.get('school_code') and fact.scope.get('campus'))
            )
        verified_names = {fact.entity_name for fact in admissions
                          if fact.field == '录取参考线' and 'score' in fact.value
                          and scoped_unified(fact)}
        for fact in admissions:
            admission_type = fact.scope.get('admission_type')
            if fact.field == "录取参考线" and "score" in fact.value and (
                scoped_unified(fact)
                or (fact.scope.get('canonical_admission') is True and admission_type == '历史录取参考')
                or (not admission_type and fact.entity_name not in verified_names)
            ):
                score = float(fact.value["score"])
                rank = None
                stored_rank = fact.value.get("rank")
                if (fact.scope.get("admission_type") == "统招" and fact.scope.get('batch') in allowed_batches
                    and fact.value.get("rank_kind") == "verified_actual" and fact.confidence in ("official", "verified")
                    and type(stored_rank) is int and stored_rank > 0
                    and (not candidate_count or stored_rank <= candidate_count)):
                    rank=stored_rank
                    rank_kind="verified_actual"
                elif fact.scope.get('canonical_admission') is True:
                    rank_kind = None
                    if (fact.value.get('rank_kind') == 'curve_derived' and fact.value.get('rank_curve_fact_id') == curve_fact_id
                        and curve_fact_id and type(stored_rank) is int and stored_rank > 0
                        and (not candidate_count or stored_rank <= candidate_count)):
                        rank, rank_kind = stored_rank, 'curve_derived'
                elif len(rank_points) >= 2:
                    from app.services.position_engine import PositionEngine
                    rank = PositionEngine(rank_points).estimate(score).rank
                    rank_kind="curve_derived"
                else:
                    rank_kind=None
                plan_key = (fact.entity_name, fact.scope.get("school_code"), fact.scope.get("campus"), admission_type)
                plan, previous_plan = plan_by_school.get(plan_key, (None, None))
                school_references.append(
                    PublishedSchoolReference(
                        name=fact.entity_name,
                        score=score,
                        source=fact.value.get("source") or "已发布学校招录参考数据",
                        reference_year=reference_year,
                        rank=rank,
                        candidate_count=candidate_count,
                        plan=plan,
                        previous_year_plan=previous_plan,
                        batch=fact.scope.get("batch"),
                        anomaly=bool(fact.scope.get("anomaly")),
                        admission_type=admission_type,
                        school_code=fact.scope.get("school_code"), campus=fact.scope.get("campus"),
                        rank_kind=rank_kind if rank is not None else None,
                        fact_id=fact.id,
                    )
                )

        policy_summary = next(
            (
                fact.value.get("summary")
                for fact in policies
                if fact.field == "中招政策摘要" and fact.value.get("summary")
            ),
            None,
        )
        data = PublishedReferenceData(
            reference_year=reference_year,
            release_id=release.id,
            rank_source=rank_source,
            rank_points=rank_points,
            school_references=tuple(school_references),
            policy_summary=policy_summary,
            rank_full_mark=rank_full_mark,
            candidate_count=candidate_count,
            school_plans=tuple(school_plans),
            population_basis=population_basis,
            require_compatible_curve=require_compatible_curve,
            public_control_line_score=public_control_line_score,
        )
        return data if data.has_any_fact else None
