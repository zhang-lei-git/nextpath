from datetime import datetime, timezone

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.models import (
    CollectionJob,
    CollectionRun,
    DataEvidence,
    DataFact,
    DataGap,
    DataIngestion,
    DataRelease,
    DataReleaseItem,
    DataSource,
    GovernanceRuleVersion,
    OperationAlert,
    ProcessingStep,
    SourceSnapshot,
)


class DataRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_source(self, source: DataSource) -> DataSource:
        self.session.add(source)
        await self.session.flush()
        await self.session.refresh(source)
        return source

    async def get_source(self, source_id: str) -> DataSource | None:
        return await self.session.get(DataSource, source_id)

    async def list_sources(self) -> list[DataSource]:
        return list(await self.session.scalars(select(DataSource).order_by(desc(DataSource.created_at))))

    async def add_evidence(self, evidence: DataEvidence) -> DataEvidence:
        self.session.add(evidence)
        await self.session.flush()
        await self.session.refresh(evidence)
        return evidence

    async def list_evidence(self, source_id: str | None = None) -> list[DataEvidence]:
        statement = select(DataEvidence).order_by(desc(DataEvidence.captured_at))
        if source_id:
            statement = statement.where(DataEvidence.source_id == source_id)
        return list(await self.session.scalars(statement))

    async def add_fact(self, fact: DataFact) -> DataFact:
        self.session.add(fact)
        await self.session.flush()
        await self.session.refresh(fact)
        return fact

    async def open_gap_by_key(self, gap_type: str, key: str) -> DataGap | None:
        rows = list(await self.session.scalars(select(DataGap).where(DataGap.gap_type==gap_type, DataGap.status=='open')))
        return next((row for row in rows if row.details.get('occurrence_key') == key), None)

    async def get_fact(self, fact_id: str) -> DataFact | None:
        return await self.session.get(DataFact, fact_id)

    async def list_facts(self, status: str | None = None) -> list[DataFact]:
        statement = select(DataFact).order_by(desc(DataFact.created_at))
        if status:
            statement = statement.where(DataFact.status == status)
        return list(await self.session.scalars(statement))

    async def find_automatic_fact(
        self,
        *,
        fact_type: str,
        entity_name: str,
        field: str,
        region: str,
        reference_year: int,
        governance_key: str,
    ) -> DataFact | None:
        records = list(await self.session.scalars(
            select(DataFact).where(
                DataFact.fact_type == fact_type,
                DataFact.entity_name == entity_name,
                DataFact.field == field,
                DataFact.region == region,
                DataFact.reference_year == reference_year,
            )
        ))
        return next(
            (record for record in records if record.scope.get("governance_key") == governance_key),
            None,
        )

    async def matching_facts(
        self,
        *,
        fact_type: str,
        entity_name: str,
        field: str,
        region: str,
        reference_year: int,
    ) -> list[DataFact]:
        return list(await self.session.scalars(
            select(DataFact).where(
                DataFact.fact_type == fact_type,
                DataFact.entity_name == entity_name,
                DataFact.field == field,
                DataFact.region == region,
                DataFact.reference_year == reference_year,
                DataFact.status.in_(["pending_review", "approved"]),
            )
        ))

    async def review_fact(self, fact: DataFact, decision: str, note: str | None, reviewer: str) -> DataFact:
        fact.status = decision
        fact.review_note = note
        fact.reviewed_by = reviewer
        fact.reviewed_at = datetime.now(timezone.utc)
        await self.session.flush()
        await self.session.refresh(fact)
        return fact

    async def get_evidence(self, evidence_ids: list[str]) -> list[DataEvidence]:
        if not evidence_ids:
            return []
        records = list(await self.session.scalars(select(DataEvidence).where(DataEvidence.id.in_(evidence_ids))))
        by_id = {record.id: record for record in records}
        return [by_id[evidence_id] for evidence_id in evidence_ids if evidence_id in by_id]

    async def add_release(self, release: DataRelease, facts: list[DataFact]) -> DataRelease:
        self.session.add(release)
        await self.session.flush()
        self.session.add_all([DataReleaseItem(release_id=release.id, fact_id=fact.id) for fact in facts])
        await self.session.flush()
        await self.session.refresh(release)
        return release

    async def latest_release(
        self, region: str, reference_year: int, *, as_of: datetime | None = None
    ) -> DataRelease | None:
        cutoff = as_of or datetime.now(timezone.utc)
        return await self.session.scalar(
            select(DataRelease)
            .where(
                DataRelease.region == region,
                DataRelease.reference_year == reference_year,
                DataRelease.environment == "production",
                DataRelease.data_purpose == "forecast",
                DataRelease.usable_for_prediction.is_(True),
                DataRelease.published_at <= cutoff,
                (DataRelease.valid_from.is_(None) | (DataRelease.valid_from <= cutoff)),
                (DataRelease.valid_until.is_(None) | (DataRelease.valid_until > cutoff)),
            )
            .order_by(desc(DataRelease.published_at))
            .limit(1)
        )

    async def latest_release_before(
        self, region: str, before_year: int, *, as_of: datetime | None = None
    ) -> DataRelease | None:
        cutoff = as_of or datetime.now(timezone.utc)
        return await self.session.scalar(
            select(DataRelease)
            .where(
                DataRelease.region == region,
                DataRelease.reference_year < before_year,
                DataRelease.environment == "production",
                DataRelease.data_purpose == "forecast",
                DataRelease.usable_for_prediction.is_(True),
                DataRelease.published_at <= cutoff,
                (DataRelease.valid_from.is_(None) | (DataRelease.valid_from <= cutoff)),
                (DataRelease.valid_until.is_(None) | (DataRelease.valid_until > cutoff)),
            )
            .order_by(desc(DataRelease.reference_year), desc(DataRelease.published_at))
            .limit(1)
        )

    async def latest_releases_before(
        self, region: str, before_year: int, *, as_of: datetime | None = None, limit: int = 5
    ) -> list[DataRelease]:
        cutoff = as_of or datetime.now(timezone.utc)
        releases = list(await self.session.scalars(
            select(DataRelease)
            .where(
                DataRelease.region == region,
                DataRelease.reference_year < before_year,
                DataRelease.environment == "production",
                DataRelease.data_purpose == "forecast",
                DataRelease.usable_for_prediction.is_(True),
                DataRelease.published_at <= cutoff,
                (DataRelease.valid_from.is_(None) | (DataRelease.valid_from <= cutoff)),
                (DataRelease.valid_until.is_(None) | (DataRelease.valid_until > cutoff)),
            )
            .order_by(desc(DataRelease.reference_year), desc(DataRelease.published_at))
        ))
        latest_by_year: dict[int, DataRelease] = {}
        for release in releases:
            latest_by_year.setdefault(release.reference_year, release)
        return list(latest_by_year.values())[:limit]

    async def list_releases(self) -> list[DataRelease]:
        return list(await self.session.scalars(select(DataRelease).order_by(desc(DataRelease.published_at))))

    async def published_school_facts(self, region: str, year: int, entity_name: str | None = None) -> list[DataFact]:
        """School descriptions persist across cohorts, independently of curves."""
        now = datetime.now(timezone.utc)
        statement = (select(DataFact,DataRelease).join(DataReleaseItem, DataReleaseItem.fact_id == DataFact.id)
            .join(DataRelease, DataRelease.id == DataReleaseItem.release_id)
            .where(DataFact.fact_type == 'school', DataRelease.region == region,
                   DataRelease.reference_year <= year, DataRelease.environment == 'production',
                   ((DataRelease.data_purpose == 'school_directory') |
                    ((DataRelease.data_purpose == 'forecast') & DataRelease.usable_for_prediction.is_(True))),
                   DataRelease.published_at <= now,
                   DataRelease.valid_from.is_(None) | (DataRelease.valid_from <= now),
                   DataRelease.valid_until.is_(None) | (DataRelease.valid_until > now))
            .order_by(desc(DataRelease.reference_year), desc(DataRelease.published_at),desc(DataRelease.id)))
        if entity_name:
            statement = statement.where(DataFact.entity_name == entity_name)
        pairs = list(await self.session.execute(statement))
        versions={}
        rows=[]
        for fact,release in pairs:
            key=(release.reference_year,release.data_purpose)
            versions.setdefault(key,release.id)
            if versions[key]==release.id:rows.append(fact)
        superseded={f.scope.get('supersedes_fact_id') for f in rows if f.scope.get('supersedes_fact_id')}
        latest = {}
        for fact in rows:
            if fact.id in superseded:continue
            latest.setdefault((fact.entity_name, fact.field, fact.scope.get('campus'), fact.scope.get('school_code')), fact)
        return list(latest.values())

    async def release_fact_count(self, release_id: str) -> int:
        return len(list(await self.session.scalars(
            select(DataReleaseItem.id).where(DataReleaseItem.release_id == release_id)
        )))

    async def facts_in_release(self, release_id: str, fact_type: str, entity_name: str | None = None) -> list[DataFact]:
        statement = (
            select(DataFact)
            .join(DataReleaseItem, DataReleaseItem.fact_id == DataFact.id)
            .where(DataReleaseItem.release_id == release_id, DataFact.fact_type == fact_type)
            .order_by(DataFact.entity_name, DataFact.field)
        )
        if entity_name:
            statement = statement.where(DataFact.entity_name == entity_name)
        return list(await self.session.scalars(statement))

    async def approved_facts_for_region(self, region: str, fact_type: str) -> list[DataFact]:
        """Return approved facts for consumer fallback when a year release is absent."""
        return list(await self.session.scalars(
            select(DataFact)
            .where(
                DataFact.region == region,
                DataFact.fact_type == fact_type,
                DataFact.status == "approved",
            )
            .order_by(DataFact.entity_name)
        ))

    async def all_facts_in_release(self, release_id: str) -> list[DataFact]:
        statement = (
            select(DataFact)
            .join(DataReleaseItem, DataReleaseItem.fact_id == DataFact.id)
            .where(DataReleaseItem.release_id == release_id)
            .order_by(DataFact.fact_type, DataFact.entity_name, DataFact.field)
        )
        return list(await self.session.scalars(statement))

    async def releases_for_fact(self, fact_id: str) -> list[DataRelease]:
        return list(await self.session.scalars(
            select(DataRelease)
            .join(DataReleaseItem, DataReleaseItem.release_id == DataRelease.id)
            .where(DataReleaseItem.fact_id == fact_id)
            .order_by(desc(DataRelease.published_at))
        ))

    async def source_for_evidence(self, evidence: DataEvidence) -> DataSource | None:
        return await self.session.get(DataSource, evidence.source_id) if evidence.source_id else None

    async def add_ingestion(self, ingestion: DataIngestion) -> DataIngestion:
        self.session.add(ingestion)
        await self.session.flush()
        await self.session.refresh(ingestion)
        return ingestion

    async def list_ingestions(self) -> list[DataIngestion]:
        return list(await self.session.scalars(select(DataIngestion).order_by(desc(DataIngestion.created_at))))

    async def add_collection_job(self, job: CollectionJob) -> CollectionJob:
        self.session.add(job)
        await self.session.flush()
        await self.session.refresh(job)
        return job

    async def get_collection_job(self, job_id: str) -> CollectionJob | None:
        return await self.session.get(CollectionJob, job_id)

    async def update_collection_job(self, job: CollectionJob, changes: dict) -> CollectionJob:
        for field, value in changes.items():
            setattr(job, field, value)
        await self.session.flush()
        await self.session.refresh(job)
        return job

    async def list_collection_jobs(self) -> list[CollectionJob]:
        return list(await self.session.scalars(select(CollectionJob).order_by(desc(CollectionJob.created_at))))

    async def add_collection_run(self, run: CollectionRun) -> CollectionRun:
        self.session.add(run)
        await self.session.flush()
        await self.session.refresh(run)
        return run

    async def get_collection_run(self, run_id: str) -> CollectionRun | None:
        return await self.session.get(CollectionRun, run_id)

    async def list_collection_runs(
        self, *, job_id: str | None = None, status: str | None = None
    ) -> list[CollectionRun]:
        statement = select(CollectionRun).order_by(
            desc(CollectionRun.started_at), desc(CollectionRun.created_at)
        )
        if job_id:
            statement = statement.where(CollectionRun.job_id == job_id)
        if status:
            statement = statement.where(CollectionRun.status == status)
        return list(await self.session.scalars(statement))

    async def add_snapshot(self, snapshot: SourceSnapshot) -> SourceSnapshot:
        self.session.add(snapshot)
        await self.session.flush()
        await self.session.refresh(snapshot)
        return snapshot

    async def latest_snapshot_for_job(self, job_id: str) -> SourceSnapshot | None:
        return await self.session.scalar(
            select(SourceSnapshot)
            .join(CollectionRun, CollectionRun.id == SourceSnapshot.run_id)
            .where(CollectionRun.job_id == job_id)
            .order_by(desc(SourceSnapshot.captured_at))
            .limit(1)
        )

    async def snapshots_for_run(self, run_id: str) -> list[SourceSnapshot]:
        return list(await self.session.scalars(
            select(SourceSnapshot)
            .where(SourceSnapshot.run_id == run_id)
            .order_by(SourceSnapshot.captured_at)
        ))

    async def snapshots_for_evidence(self, evidence_ids: list[str]) -> list[SourceSnapshot]:
        if not evidence_ids:
            return []
        return list(await self.session.scalars(
            select(SourceSnapshot)
            .where(SourceSnapshot.evidence_id.in_(evidence_ids))
            .order_by(SourceSnapshot.captured_at)
        ))

    async def add_processing_step(self, step: ProcessingStep) -> ProcessingStep:
        self.session.add(step)
        await self.session.flush()
        await self.session.refresh(step)
        return step

    async def steps_for_run(self, run_id: str) -> list[ProcessingStep]:
        return list(await self.session.scalars(
            select(ProcessingStep)
            .where(ProcessingStep.run_id == run_id)
            .order_by(ProcessingStep.created_at)
        ))

    async def steps_for_runs(self, run_ids: list[str]) -> list[ProcessingStep]:
        if not run_ids:
            return []
        return list(await self.session.scalars(
            select(ProcessingStep)
            .where(ProcessingStep.run_id.in_(run_ids))
            .order_by(ProcessingStep.created_at)
        ))

    async def recent_runs_for_job(self, job_id: str, limit: int = 10) -> list[CollectionRun]:
        return list(await self.session.scalars(
            select(CollectionRun)
            .where(CollectionRun.job_id == job_id)
            .order_by(desc(CollectionRun.started_at), desc(CollectionRun.created_at))
            .limit(limit)
        ))

    async def add_alert(self, alert: OperationAlert) -> OperationAlert:
        self.session.add(alert)
        await self.session.flush()
        await self.session.refresh(alert)
        return alert

    async def list_alerts(
        self, *, status: str | None = None, severity: str | None = None
    ) -> list[OperationAlert]:
        statement = select(OperationAlert).order_by(desc(OperationAlert.created_at))
        if status:
            statement = statement.where(OperationAlert.status == status)
        if severity:
            statement = statement.where(OperationAlert.severity == severity)
        return list(await self.session.scalars(statement))

    async def get_alert(self, alert_id: str) -> OperationAlert | None:
        return await self.session.get(OperationAlert, alert_id)

    async def open_alerts_for_job(
        self, job_id: str, alert_type: str
    ) -> list[OperationAlert]:
        return list(await self.session.scalars(
            select(OperationAlert).where(
                OperationAlert.job_id == job_id,
                OperationAlert.alert_type == alert_type,
                OperationAlert.status == "open",
            )
        ))

    async def add_governance_rule(
        self, rule: GovernanceRuleVersion
    ) -> GovernanceRuleVersion:
        self.session.add(rule)
        await self.session.flush()
        await self.session.refresh(rule)
        return rule

    async def list_governance_rules(self) -> list[GovernanceRuleVersion]:
        return list(await self.session.scalars(
            select(GovernanceRuleVersion).order_by(desc(GovernanceRuleVersion.created_at))
        ))

    async def governance_rule_by_version(
        self, version: str
    ) -> GovernanceRuleVersion | None:
        return await self.session.scalar(
            select(GovernanceRuleVersion)
            .where(GovernanceRuleVersion.version == version)
            .limit(1)
        )

    async def add_gap(self, gap: DataGap) -> DataGap:
        self.session.add(gap)
        await self.session.flush()
        await self.session.refresh(gap)
        return gap

    async def get_gap(self, gap_id: str) -> DataGap | None:
        return await self.session.get(DataGap, gap_id)

    async def list_gaps(self, status: str | None = None) -> list[DataGap]:
        statement = select(DataGap).order_by(
            desc(DataGap.priority_score), desc(DataGap.affected_users), desc(DataGap.created_at)
        )
        if status:
            statement = statement.where(DataGap.status == status)
        return list(await self.session.scalars(statement))

    async def matching_open_gaps(
        self,
        *,
        region: str,
        junior_school: str | None,
        class_type_standard: str | None,
        assessment_stage: str | None,
        gap_type: str,
    ) -> list[DataGap]:
        statement = select(DataGap).where(
            DataGap.region == region,
            DataGap.gap_type == gap_type,
            DataGap.status == "open",
        )
        for column, value in (
            (DataGap.junior_school, junior_school),
            (DataGap.class_type_standard, class_type_standard),
            (DataGap.assessment_stage, assessment_stage),
        ):
            statement = statement.where(column == value) if value is not None else statement.where(column.is_(None))
        return list(await self.session.scalars(statement.order_by(desc(DataGap.created_at))))
