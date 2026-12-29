import ipaddress
import hashlib
import json
import difflib
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse
from uuid import uuid4
from zipfile import ZipFile

import httpx
from fastapi import HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.domain.models import (
    CollectionJob,
    CollectionRun,
    DataEvidence,
    DataFact,
    DataGap,
    DataIngestion,
    DataRelease,
    DataSource,
    GovernanceRuleVersion,
    OperationAlert,
    ProcessingStep,
    SourceSnapshot,
)
from app.domain.schemas import (
    ConsumerDataResponse,
    ConsumerFact,
    DataFactCreate,
    DataFactRead,
    DataFactReview,
    DataGapCreate,
    DataGapRead,
    DataGapUpdate,
    DataReleaseCreate,
    DataReleaseRead,
    DataSourceCreate,
    DataSourceRead,
    DataSourceUpdate,
    EvidenceCreate,
    EvidenceRead,
    FactLineageRead,
    GovernanceRuleCreate,
    GovernanceRuleRead,
    OperationAlertRead,
    OperationAlertUpdate,
    CollectionJobCreate,
    CollectionJobRead,
    CollectionJobUpdate,
    CollectionReprocessRequest,
    CollectionRunDetail,
    CollectionRunRead,
    DataIngestionRead,
    AdmissionImportCreate,
    ProcessingStepRead,
    SourceSnapshotRead,
)
from app.repositories.data_repository import DataRepository

if TYPE_CHECKING:
    from app.services.evidence_calibration.public_search_radar import (
        PublicSearchClient,
        PublicSearchRadarConfig,
    )

PUBLIC_SEARCH_RADAR_COLLECTION_TYPE = "public_search_radar"


class DataService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        public_search_client: "PublicSearchClient | None" = None,
    ) -> None:
        self.session = session
        self.repository = DataRepository(session)
        self.public_search_client = public_search_client

    async def create_source(self, payload: DataSourceCreate) -> DataSourceRead:
        source = await self.repository.add_source(DataSource(**payload.model_dump()))
        await self.session.commit()
        return DataSourceRead.model_validate(source)

    async def list_sources(self) -> list[DataSourceRead]:
        return [DataSourceRead.model_validate(source) for source in await self.repository.list_sources()]

    async def source_references(self, source_id):
        from sqlalchemy import select, func
        source = await self.repository.get_source(source_id)
        if not source:
            raise HTTPException(404, '未找到数据来源')
        return {name: await self.session.scalar(select(func.count()).select_from(model).where(model.source_id == source_id))
                for name,model in [('evidence',DataEvidence),('jobs',CollectionJob),('ingestions',DataIngestion),('alerts',OperationAlert)]}

    async def update_source(self, source_id, payload: DataSourceUpdate):
        from sqlalchemy import update
        source=await self.repository.get_source(source_id)
        if not source:raise HTTPException(404,'未找到数据来源')
        for key,value in payload.model_dump().items():setattr(source,key,value)
        if not source.is_active:
            await self.session.execute(update(CollectionJob).where(CollectionJob.source_id==source_id).values(is_active=False))
        await self.session.commit();return DataSourceRead.model_validate(source)

    async def remove_source(self, source_id):
        references=await self.source_references(source_id)
        if any(references.values()):raise HTTPException(409,'已有业务引用，请停用来源以保留追溯')
        source=await self.repository.get_source(source_id)
        await self.session.delete(source);await self.session.commit();return {'deleted':True}

    async def create_governance_rule(
        self, payload: GovernanceRuleCreate, actor: str
    ) -> GovernanceRuleRead:
        if payload.name == '大模型服务':
            raise HTTPException(status_code=422, detail='请在发布与技术配置中维护大模型服务')
        self._validate_governance_rules(payload.rules)
        try:
            rule = await self.repository.add_governance_rule(GovernanceRuleVersion(
                **payload.model_dump(), created_by=actor
            ))
            await self.session.commit()
        except IntegrityError as error:
            await self.session.rollback()
            raise HTTPException(status_code=409, detail="治理规则版本已存在") from error
        return GovernanceRuleRead.model_validate(rule)

    async def list_governance_rules(self) -> list[GovernanceRuleRead]:
        return [
            GovernanceRuleRead.model_validate(rule)
            for rule in await self.repository.list_governance_rules()
        ]

    async def _require_governance_rule(
        self, version: str
    ) -> GovernanceRuleVersion:
        rule = await self.repository.governance_rule_by_version(version)
        if not rule:
            raise HTTPException(status_code=422, detail="治理规则版本不存在")
        if rule.status != "active":
            raise HTTPException(status_code=422, detail="治理规则版本未启用")
        return rule

    @staticmethod
    def _validate_governance_rules(rules: dict) -> None:
        for key in ("field_aliases", "entity_aliases"):
            aliases = rules.get(key, {})
            if not isinstance(aliases, dict) or not all(
                isinstance(source, str) and isinstance(target, str)
                for source, target in aliases.items()
            ):
                raise HTTPException(status_code=422, detail=f"{key} 必须是字符串映射")
        allowed = rules.get("allowed_fact_types", [])
        if not isinstance(allowed, list) or any(
            item not in {"school", "admission", "policy"} for item in allowed
        ):
            raise HTTPException(status_code=422, detail="allowed_fact_types 包含不支持的数据类别")

    async def list_alerts(
        self, *, status: str | None = None, severity: str | None = None
    ) -> list[OperationAlertRead]:
        return [
            OperationAlertRead.model_validate(alert)
            for alert in await self.repository.list_alerts(status=status, severity=severity)
        ]

    async def update_alert(
        self, alert_id: str, payload: OperationAlertUpdate
    ) -> OperationAlertRead:
        alert = await self.repository.get_alert(alert_id)
        if not alert:
            raise HTTPException(status_code=404, detail="未找到运营告警")
        if payload.resolution_note:
            alert.details={**alert.details,'resolution_note':payload.resolution_note,'resolved_at':datetime.now(timezone.utc).isoformat()}
        alert.status = payload.status
        alert.resolved_at = datetime.now(timezone.utc) if payload.status == "resolved" else None
        await self.session.commit()
        await self.session.refresh(alert)
        return OperationAlertRead.model_validate(alert)

    async def create_or_increment_gap(
        self, payload: DataGapCreate, *, commit: bool = True
    ) -> DataGapRead:
        target_school = payload.details.get("target_school")
        occurrence_key = payload.details.get("occurrence_key") or hashlib.sha256(
            json.dumps(payload.model_dump(), sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:16]
        matches = await self.repository.matching_open_gaps(
            region=payload.region,
            junior_school=payload.junior_school,
            class_type_standard=payload.class_type_standard,
            assessment_stage=payload.assessment_stage,
            gap_type=payload.gap_type,
        )
        gap = next(
            (
                item for item in matches
                if (item.details or {}).get("target_school") == target_school
            ),
            None,
        )
        if gap:
            current_details = gap.details or {}
            occurrence_keys = list(current_details.get("occurrence_keys", []))
            is_new_occurrence = occurrence_key not in occurrence_keys
            if is_new_occurrence:
                occurrence_keys.append(occurrence_key)
            if is_new_occurrence:
                gap.affected_users += payload.affected_users
            gap.details = {
                **current_details,
                **payload.details,
                "occurrence_keys": occurrence_keys[-500:],
            }
            gap.priority_score = self._gap_priority(
                gap.gap_type, gap.affected_users, gap.details
            )
            await self.session.flush()
            await self.session.refresh(gap)
        else:
            details = {**payload.details, "occurrence_key": occurrence_key, "occurrence_keys": [occurrence_key]}
            gap = await self.repository.add_gap(DataGap(
                **payload.model_dump(exclude={"details"}), details=details,
                priority_score=self._gap_priority(payload.gap_type, payload.affected_users, details),
            ))
        if commit:
            await self.session.commit()
        return DataGapRead.model_validate(gap)

    async def list_gaps(self, status: str | None = None) -> list[DataGapRead]:
        return [
            DataGapRead.model_validate(item)
            for item in await self.repository.list_gaps(status)
        ]

    async def update_gap(self, gap_id: str, payload: DataGapUpdate) -> DataGapRead:
        gap = await self.repository.get_gap(gap_id)
        if not gap:
            raise HTTPException(status_code=404, detail="未找到数据缺口")
        if payload.stage=='done':
            if not payload.release_id or not payload.resolution_note:raise HTTPException(422,'完成补数须关联发布版本和消费验证说明')
            release=await self.session.get(DataRelease,payload.release_id)
            if not release or release.environment!='production':raise HTTPException(422,'请选择已发布生产资料版本')
            if release.region!=gap.region:raise HTTPException(422,'发布资料与缺口地区不一致')
        gap.details={**gap.details,**{key:value for key,value in payload.model_dump(exclude={'status'},exclude_none=True).items()}}
        gap.status = payload.status
        gap.resolved_at = datetime.now(timezone.utc) if payload.status == "resolved" else None
        await self.session.commit()
        await self.session.refresh(gap)
        return DataGapRead.model_validate(gap)

    @staticmethod
    def _gap_priority(gap_type: str, affected_users: int, details: dict) -> float:
        base = {
            "annual_distribution": 90,
            "scoring_scheme": 88,
            "policy": 85,
            "school_boundary": 82,
            "junior_school_mapping": 76,
            "class_type_mapping": 68,
            "assessment_calibration": 64,
        }.get(gap_type, 50)
        impact = min(30, affected_users * 2)
        uncertainty = min(15, float(details.get("uncertainty_pp", 0) or 0))
        return round(base + impact + uncertainty, 2)

    async def create_evidence(self, payload: EvidenceCreate, actor: str) -> EvidenceRead:
        if payload.source_id and not await self.repository.get_source(payload.source_id):
            raise HTTPException(status_code=404, detail="未找到数据来源")
        evidence = await self.repository.add_evidence(DataEvidence(**payload.model_dump(), created_by=actor))
        await self.session.commit()
        return await self._evidence_read(evidence)

    async def list_evidence(self, source_id: str | None = None) -> list[EvidenceRead]:
        evidence = await self.repository.list_evidence(source_id)
        return [await self._evidence_read(record) for record in evidence]

    async def ingest_document(
        self,
        *,
        source_id: str | None,
        title: str,
        file: UploadFile,
        actor: str,
    ) -> DataIngestionRead:
        if source_id and not await self.repository.get_source(source_id):
            raise HTTPException(status_code=404, detail="未找到数据来源")
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in {".xlsx", ".txt", ".md", ".csv", ".json", ".docx", ".pdf", ".png", ".jpg", ".jpeg", ".webp"}:
            raise HTTPException(status_code=415, detail="支持图片、TXT、MD、CSV、JSON、DOCX 和 PDF 文件")
        content = await file.read(settings.max_upload_size + 1)
        if len(content) > settings.max_upload_size:
            raise HTTPException(status_code=413, detail="文件不能超过 10MB")
        digest = hashlib.sha256(content).hexdigest()
        prior = next((item for item in await self.repository.list_ingestions()
            if item.file_path and Path(item.file_path).name == digest + suffix and item.source_id == source_id), None)
        if prior and prior.extraction_text:
            return self._ingestion_read(prior)
        stored_name = f"data-evidence/{digest}{suffix}"
        destination = settings.upload_dir / stored_name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
            import asyncio
            from app.services.ocr_service import recognize_image
            try:
                from app.services.usage_service import measured_ocr
                result = await measured_ocr(self.session,content,operation='material_ocr',recognize=recognize_image,
                    metadata={'content_hash':hashlib.sha256(content).hexdigest(),'cost_scope':'shared_operations'})
                extracted_text, extraction_error = result.text, None
            except Exception:
                extracted_text, extraction_error = None, "图片已保存，文字识别未完成。可粘贴文字或人工整理后提交，不必重复上传。"
        else:
            extracted_text, extraction_error = self._extract_document_text(content, suffix)
            if suffix == '.pdf' and not (extracted_text or '').strip():
                import asyncio
                from app.services.ocr_service import recognize_image
                try:
                    import pypdfium2 as pdfium
                    from io import BytesIO
                    document = pdfium.PdfDocument(content)
                    if len(document) > 20:
                        raise ValueError('扫描PDF超过20页，请拆分后上传')
                    pages = []
                    for index in range(len(document)):
                        page = document[index]
                        image = page.render(scale=1.5).to_pil()
                        buffer = BytesIO(); image.save(buffer, format='PNG')
                        try:
                            from app.services.usage_service import measured_ocr
                            result = await measured_ocr(self.session,buffer.getvalue(),operation='material_pdf_ocr',recognize=recognize_image,
                                metadata={'content_hash':hashlib.sha256(content).hexdigest(),'page':index+1,'cost_scope':'shared_operations'})
                            pages.append(result.text)
                        except Exception:
                            raise
                    document.close()
                    extracted_text, extraction_error = '\n'.join(pages), None
                except Exception:
                    extraction_error = '扫描PDF原件已保存，文字识别未完成；可粘贴正文或拆分页后重试。'
        evidence = await self.repository.add_evidence(DataEvidence(
            source_id=source_id,
            title=title,
            file_path=stored_name,
            excerpt=self._excerpt(extracted_text),
            created_by=actor,
        ))
        ingestion = await self.repository.add_ingestion(DataIngestion(
            source_id=source_id,
            evidence_id=evidence.id,
            ingestion_type="document",
            title=title,
            original_filename=file.filename,
            file_path=stored_name,
            extraction_text=extracted_text,
            suggested_facts=self._suggest_facts(extracted_text),
            status="extracted" if extracted_text else "captured",
            error_message=extraction_error,
            created_by=actor,
        ))
        if extracted_text:
            job = CollectionJob(id=f'upload-{ingestion.id}', name=title, region='西安', extraction_hint=None,
                                governance_rule_version=None, source_id=source_id)
            candidates = await self._create_automatic_candidates(job, evidence, extracted_text,
                self._suggest_facts(extracted_text), actor, governance_seed=hashlib.sha256(content).hexdigest())
            if candidates:
                ingestion.status = 'pending_review'
        await self.session.commit()
        return self._ingestion_read(ingestion)

    async def create_collection_job(self, payload: CollectionJobCreate) -> CollectionJobRead:
        if payload.source_id and not await self.repository.get_source(payload.source_id):
            raise HTTPException(status_code=404, detail="未找到数据来源")
        if payload.governance_rule_version:
            await self._require_governance_rule(payload.governance_rule_version)
        if payload.collection_type == PUBLIC_SEARCH_RADAR_COLLECTION_TYPE:
            self._validate_radar_target_url(payload.target_url)
        else:
            self._validate_collect_url(payload.target_url)
        if payload.source_id and payload.is_active and not (await self.repository.get_source(payload.source_id)).is_active:
            raise HTTPException(409,"来源已停用")
        job = await self.repository.add_collection_job(CollectionJob(**payload.model_dump()))
        await self.session.commit()
        return CollectionJobRead.model_validate(job)

    async def list_collection_jobs(self) -> list[CollectionJobRead]:
        return [CollectionJobRead.model_validate(item) for item in await self.repository.list_collection_jobs()]

    async def update_collection_job(
        self, job_id: str, payload: CollectionJobUpdate
    ) -> CollectionJobRead:
        job = await self.repository.get_collection_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="未找到采集任务")
        changes = payload.model_dump(exclude_unset=True)
        if job.archived and changes.get("is_active"):
            raise HTTPException(409,"归档任务不能重新启用")
        requires_active=changes.get("is_active",job.is_active)
        source_id=changes.get("source_id",job.source_id)
        if requires_active and source_id:
            source=await self.repository.get_source(source_id)
            if source and not source.is_active:raise HTTPException(409,"来源已停用")
        required_fields = {
            "name", "target_url", "collection_type", "interval_minutes", "timeout_seconds",
            "max_retries", "rate_limit_per_minute", "parser_key", "priority", "is_active",
        }
        if any(changes.get(field) is None for field in required_fields if field in changes):
            raise HTTPException(status_code=422, detail="采集任务的必填配置不能设为空")
        if "source_id" in changes and changes["source_id"]:
            if not await self.repository.get_source(changes["source_id"]):
                raise HTTPException(status_code=404, detail="未找到数据来源")
        if changes.get("target_url"):
            effective_collection_type = changes.get("collection_type", job.collection_type)
            if effective_collection_type == PUBLIC_SEARCH_RADAR_COLLECTION_TYPE:
                self._validate_radar_target_url(changes["target_url"])
            else:
                self._validate_collect_url(changes["target_url"])
        if changes.get("governance_rule_version"):
            await self._require_governance_rule(changes["governance_rule_version"])
        updated = await self.repository.update_collection_job(job, changes)
        await self.session.commit()
        return CollectionJobRead.model_validate(updated)

    async def remove_collection_job(self, job_id):
        from sqlalchemy import select, func
        job=await self.repository.get_collection_job(job_id)
        if not job:raise HTTPException(404,'未找到采集任务')
        running=await self.session.scalar(select(func.count()).select_from(CollectionRun).where(CollectionRun.job_id==job_id,CollectionRun.status=='running'))
        if running:raise HTTPException(409,'任务正在运行，请稍后处理')
        history=await self.session.scalar(select(func.count()).select_from(CollectionRun).where(CollectionRun.job_id==job_id))
        if history:
            job.is_active=False;job.archived=True
        else:await self.session.delete(job)
        await self.session.commit();return {'deleted':not bool(history),'archived':bool(history),'runs':history}

    async def run_collection_job(
        self,
        job_id: str,
        actor: str,
        *,
        trigger_type: str = "manual",
        attempt: int = 1,
        search_client: "PublicSearchClient | None" = None,
        radar_config: "PublicSearchRadarConfig | None" = None,
        repo_root: Path | None = None,
        extract_mode: str | None = None,
        llm_client: Any = None,
    ) -> DataIngestionRead:
        job = await self.repository.get_collection_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="未找到采集任务")
        source=await self.repository.get_source(job.source_id) if job.source_id else None
        if job.archived or (source and not source.is_active):
            raise HTTPException(409,"采集任务或来源已停用")
        if not job.is_active and trigger_type == "scheduled":
            raise HTTPException(status_code=409, detail="采集任务已停用")
        now = datetime.now(timezone.utc)
        recent = await self.repository.recent_runs_for_job(job.id)
        if any(item.status == 'running' and item.started_at and (now - (item.started_at.replace(tzinfo=timezone.utc) if item.started_at.tzinfo is None else item.started_at)).total_seconds() < job.timeout_seconds + 60 for item in recent):
            raise HTTPException(status_code=409, detail='该任务正在运行，请查看运行记录')
        run = await self.repository.add_collection_run(CollectionRun(
            job_id=job.id,
            trigger_type=trigger_type,
            status="running",
            idempotency_key=f"{job.id}:{uuid4()}",
            attempt=attempt,
            started_at=now,
            scheduled_at=now if trigger_type == "scheduled" else None,
        ))
        if job.collection_type == PUBLIC_SEARCH_RADAR_COLLECTION_TYPE:
            return await self._run_public_search_radar_job(
                job=job,
                run=run,
                actor=actor,
                search_client=search_client or self.public_search_client,
                radar_config=radar_config,
                repo_root=repo_root,
                extract_mode=extract_mode,
                llm_client=llm_client,
            )
        try:
            self._validate_collect_url(job.target_url)
            async with httpx.AsyncClient(timeout=job.timeout_seconds, follow_redirects=False) as client:
                response = await client.get(job.target_url, headers={"User-Agent": "NextPath-DataCollector/0.1"})
                if response.status_code >= 400:
                    raise RuntimeError(f"访问返回 HTTP {response.status_code}")
                if 300 <= response.status_code < 400:
                    raise RuntimeError("采集地址发生跳转，需要运营人员确认最终地址")
                content_type = response.headers.get("content-type", "")
                if "html" not in content_type and "text" not in content_type and "json" not in content_type:
                    raise RuntimeError("当前只采集网页、文本或 JSON 内容")
                attachments = await self._capture_attachments(
                    client,
                    base_url=str(response.url),
                    html=response.text if "html" in content_type else "",
                )
            content = response.content
            if len(content) > settings.max_upload_size:
                raise RuntimeError("采集页面超过 10MB")
            # Ignore scripts and decorative markup when deciding whether
            # business content changed; raw response is still preserved.
            semantic_content = self._html_to_text(response.text).encode() if 'html' in content_type else content
            content_hash = hashlib.sha256(semantic_content).hexdigest()
            attachment_hashes = sorted(
                item["content_hash"] for item in attachments if item.get("content_hash")
            )
            attachment_hash = (
                hashlib.sha256("|".join(attachment_hashes).encode()).hexdigest()
                if attachment_hashes else None
            )
            structure = "|".join(re.findall(r"</?([a-zA-Z0-9]+)", response.text))
            structure_hash = hashlib.sha256(structure.encode()).hexdigest() if structure else None
            previous = await self.repository.latest_snapshot_for_job(job.id)
            unchanged = bool(
                previous
                and previous.content_hash == content_hash
                and previous.attachment_hash == attachment_hash
            )
            change_type = "unchanged" if unchanged else "changed" if previous else "new"
            suffix = ".json" if "json" in content_type else ".html" if "html" in content_type else ".txt"
            stored_name = f"data-snapshots/{content_hash}{suffix}"
            destination = settings.upload_dir / stored_name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                destination.write_bytes(content)
            text_diff = self._build_text_diff(previous, response.text, content_type)
            structure_changed = bool(previous and previous.structure_hash != structure_hash)
            snapshot = await self.repository.add_snapshot(SourceSnapshot(
                run_id=run.id,
                source_url=job.target_url,
                final_url=str(response.url),
                response_status=response.status_code,
                content_hash=content_hash,
                attachment_hash=attachment_hash,
                structure_hash=structure_hash,
                storage_path=stored_name,
                change_type=change_type,
                diff_summary={
                    "previous_hash": previous.content_hash if previous else None,
                    "current_hash": content_hash,
                    "structure_changed": structure_changed,
                    "text_diff": text_diff,
                    "attachments": attachments,
                    "attachments_added": self._attachment_hash_difference(attachments, previous, added=True),
                    "attachments_removed": self._attachment_hash_difference(attachments, previous, added=False),
                },
            ))
            await self._record_step(
                run.id, snapshot.id, "capture", "succeeded",
                output_payload={
                    "content_hash": content_hash,
                    "attachment_hash": attachment_hash,
                    "attachment_count": len(attachments),
                    "change_type": change_type,
                    "bytes": len(content),
                },
            )
            if structure_changed and (
                text_diff.get("similarity") is None or text_diff["similarity"] < 0.75
            ):
                await self.repository.add_alert(OperationAlert(
                    alert_type="source_structure_changed",
                    severity="medium",
                    source_id=job.source_id,
                    job_id=job.id,
                    run_id=run.id,
                    title=f"来源结构显著变化：{job.name}",
                    details={
                        "target_url": job.target_url,
                        "similarity": text_diff.get("similarity"),
                        "added_count": text_diff.get("added_count", 0),
                        "removed_count": text_diff.get("removed_count", 0),
                    },
                ))

            if change_type == "unchanged":
                ingestion = await self.repository.add_ingestion(DataIngestion(
                    source_id=job.source_id,
                    ingestion_type="web",
                    title=job.name,
                    source_url=job.target_url,
                    status="unchanged",
                    extraction_text=None,
                    suggested_facts=[],
                    created_by=actor,
                ))
                run.status = "unchanged"
                run.item_count = 1
                run.changed_count = 0
                run.finished_at = datetime.now(timezone.utc)
                job.last_run_at = run.finished_at
                job.last_status = "unchanged"
                job.last_message = "来源内容无变化，未重复治理。"
                await self._resolve_collection_failure_alerts(job.id)
                await self.session.commit()
                return self._ingestion_read(ingestion)

            extracted_text = self._html_to_text(response.text)
            attachment_text = self._extract_attachment_text(attachments)
            if attachment_text:
                extracted_text = f"{extracted_text}\n{attachment_text}".strip()
            evidence = await self.repository.add_evidence(DataEvidence(
                source_id=job.source_id,
                title=f"{job.name} · {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                url=job.target_url,
                excerpt=self._excerpt(extracted_text),
                created_by=actor,
            ))
            snapshot.evidence_id = evidence.id
            suggestions = self._suggest_facts(extracted_text, job.extraction_hint)
            ingestion = await self.repository.add_ingestion(DataIngestion(
                source_id=job.source_id,
                evidence_id=evidence.id,
                ingestion_type="web",
                title=job.name,
                source_url=job.target_url,
                extraction_text=extracted_text,
                suggested_facts=suggestions,
                status="extracted",
                created_by=actor,
            ))
            await self._record_step(
                run.id, snapshot.id, "extract", "succeeded",
                processor_version=f"parser:{job.parser_key}",
                output_payload={
                    "characters": len(extracted_text),
                    "attachment_count": len(attachments),
                    "suggestion_count": len(suggestions),
                },
            )
            candidates = await self._create_automatic_candidates(
                job,
                evidence,
                extracted_text,
                suggestions,
                actor,
                governance_seed=f"{content_hash}:{attachment_hash or '-'}",
                run_id=run.id,
            )
            await self._record_step(
                run.id, snapshot.id, "normalize", "succeeded",
                processor_version=job.governance_rule_version or "governance-baseline-v1",
                output_payload={"candidate_fact_ids": [item.id for item in candidates]},
            )
            run.status = "pending_review" if candidates else "normalized"
            run.item_count = 1
            run.changed_count = 1
            run.finished_at = datetime.now(timezone.utc)
            job.last_run_at = run.finished_at
            job.last_status = run.status
            job.last_message = f"已保存证据、治理材料和 {len(candidates)} 条候选事实：{ingestion.id}"
            await self._resolve_collection_failure_alerts(job.id)
            await self.session.commit()
            if job.collection_type == 'web_list':
                # Discover relevant detail pages on the same approved host.
                # Each child remains a normal traceable, independently retryable job.
                links = []
                for href, label in re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', response.text, flags=re.I | re.S):
                    title = self._html_to_text(label)
                    url = urljoin(job.target_url, href)
                    if urlparse(url).hostname == urlparse(job.target_url).hostname and re.search('中考|中招|招生|录取|初中学业', title):
                        if url != job.target_url and url not in [u for u, _ in links]:
                            links.append((url, title))
                known = {j.target_url for j in await self.repository.list_collection_jobs()}
                for url, title in links[:10]:
                    if url in known:
                        continue
                    child = await self.create_collection_job(CollectionJobCreate(name=title[:160], target_url=url,
                        source_id=job.source_id, region=job.region, is_active=False,
                        parser_key=job.parser_key, governance_rule_version=job.governance_rule_version))
                    try:
                        await self.run_collection_job(child.id, actor)
                    except HTTPException:
                        pass
            return self._ingestion_read(ingestion)
        except (httpx.HTTPError, RuntimeError, ValueError, OSError, socket.gaierror) as error:
            finished_at = datetime.now(timezone.utc)
            run.status = "failed"
            run.error_message = str(error)
            run.finished_at = finished_at
            await self._record_step(run.id, None, "capture", "failed", error_message=str(error))
            recent_runs = await self.repository.recent_runs_for_job(job.id)
            consecutive_failures = 0
            for recent in recent_runs:
                if recent.status != "failed":
                    break
                consecutive_failures += 1
            if consecutive_failures >= 2:
                await self.repository.add_alert(OperationAlert(
                    alert_type="collection_failed",
                    severity="high" if consecutive_failures >= 3 else "medium",
                    source_id=job.source_id,
                    job_id=job.id,
                    run_id=run.id,
                    title=f"连续 {consecutive_failures} 次采集失败：{job.name}",
                    details={
                        "error": str(error),
                        "target_url": job.target_url,
                        "consecutive_failures": consecutive_failures,
                    },
                ))
            job.last_run_at = finished_at
            job.last_status = "failed"
            job.last_message = str(error)
            await self.session.commit()
            raise HTTPException(status_code=422, detail=f"采集失败：{error}") from error

    async def _run_public_search_radar_job(
        self,
        *,
        job: CollectionJob,
        run: CollectionRun,
        actor: str,
        search_client: "PublicSearchClient | None" = None,
        radar_config: "PublicSearchRadarConfig | None" = None,
        repo_root: Path | None = None,
        extract_mode: str | None = None,
        llm_client: Any = None,
    ) -> DataIngestionRead:
        from app.services.evidence_calibration.public_search_radar import (
            PublicSearchRadarConfig,
            parse_job_radar_overrides,
            run_public_search_radar,
        )

        job_id = job.id
        job_name = job.name
        job_source_id = job.source_id
        job_target_url = job.target_url
        run_id = run.id
        run_trigger_type = run.trigger_type
        run_attempt = run.attempt
        run_started_at = run.started_at
        run_scheduled_at = run.scheduled_at

        overrides = parse_job_radar_overrides(job.extraction_hint)
        if extract_mode in ("llm", "rule"):
            overrides["extract_mode"] = extract_mode
        active_config = radar_config or PublicSearchRadarConfig.from_settings(overrides=overrides)
        input_payload = {
            "provider": getattr(search_client, "provider_name", None) or active_config.provider,
            "reference_year": active_config.reference_year,
            "admission_type": active_config.admission_type,
            "district": active_config.district,
            "max_schools_per_run": active_config.max_schools_per_run,
            "max_results_per_school": active_config.max_results_per_school,
            "extract_mode": active_config.extract_mode,
        }
        try:
            report = await run_public_search_radar(
                self.session,
                config=active_config,
                search_client=search_client,
                llm_client=llm_client,
                repo_root=repo_root,
                commit=False,
            )
        except Exception as error:
            finished_at = datetime.now(timezone.utc)
            error_text = (str(error).strip() or type(error).__name__)[:2000]
            # Roll back any partial writes from the failed radar pass and re-query using
            # snapshotted scalar IDs only (never touch expired ORM instances after rollback).
            await self.session.rollback()
            refreshed_job = await self.repository.get_collection_job(job_id)
            existing_run = await self.repository.get_collection_run(run_id)
            if existing_run is None:
                failed_run = await self.repository.add_collection_run(CollectionRun(
                    id=run_id,
                    job_id=job_id,
                    trigger_type=run_trigger_type,
                    status="failed",
                    idempotency_key=f"{job_id}:{uuid4()}",
                    attempt=run_attempt,
                    started_at=run_started_at,
                    scheduled_at=run_scheduled_at,
                    finished_at=finished_at,
                    error_message=error_text,
                ))
            else:
                failed_run = existing_run
                failed_run.status = "failed"
                failed_run.error_message = error_text
                failed_run.finished_at = finished_at
            await self._record_step(
                failed_run.id,
                None,
                PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                "failed",
                processor_version=f"public-search-radar:{input_payload['provider']}",
                input_payload=input_payload,
                error_message=error_text,
            )
            recent_runs = await self.repository.recent_runs_for_job(job_id)
            consecutive_failures = 0
            for recent_item in recent_runs:
                if recent_item.status != "failed":
                    break
                consecutive_failures += 1
            if consecutive_failures >= 2:
                await self.repository.add_alert(OperationAlert(
                    alert_type="collection_failed",
                    severity="high" if consecutive_failures >= 3 else "medium",
                    source_id=job_source_id,
                    job_id=job_id,
                    run_id=failed_run.id,
                    title=f"连续 {consecutive_failures} 次采集失败：{job_name}",
                    details={
                        "error": error_text,
                        "target_url": job_target_url,
                        "consecutive_failures": consecutive_failures,
                    },
                ))
            if refreshed_job is not None:
                refreshed_job.last_run_at = finished_at
                refreshed_job.last_status = "failed"
                refreshed_job.last_message = f"公开搜索雷达执行失败：{error_text[:1900]}"
            await self.session.commit()
            raise HTTPException(status_code=422, detail=f"公开搜索雷达执行失败：{error_text}") from error

        finished_at = datetime.now(timezone.utc)
        summary_dict = report.to_run_summary_dict()
        summary_message = report.format_summary_message()

        if report.status == "skipped_unconfigured":
            run.status = "skipped_unconfigured"
            run.item_count = 0
            run.changed_count = 0
            run.error_message = report.skip_reason
            run.finished_at = finished_at
            await self._record_step(
                run.id,
                None,
                PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                "skipped_unconfigured",
                processor_version=f"public-search-radar:{report.provider}",
                input_payload=input_payload,
                output_payload=summary_dict,
                error_message=report.skip_reason,
            )
            ingestion = await self.repository.add_ingestion(DataIngestion(
                source_id=job.source_id,
                ingestion_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                title=job.name,
                source_url=job.target_url,
                status="skipped_unconfigured",
                extraction_text=json.dumps(summary_dict, ensure_ascii=False),
                suggested_facts=[],
                error_message=report.skip_reason,
                created_by=actor,
            ))
            job.last_run_at = finished_at
            job.last_status = "skipped_unconfigured"
            job.last_message = summary_message[:2000]
            await self.session.commit()
            return self._ingestion_read(ingestion)

        error_summary = (
            "; ".join(
                f"{item.school_name}: {item.error_type}: {item.error_message}"
                for item in report.school_errors
            )[:1900]
            if report.school_errors
            else None
        )

        if report.status == "failed":
            run.status = "failed"
            run.item_count = report.search_results_count
            run.changed_count = 0
            run.error_message = error_summary
            run.finished_at = finished_at
            await self._record_step(
                run.id,
                None,
                PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
                "failed",
                processor_version=f"public-search-radar:{report.provider}",
                input_payload=input_payload,
                output_payload=summary_dict,
                error_message=error_summary,
            )
            recent_runs = await self.repository.recent_runs_for_job(job.id)
            consecutive_failures = 0
            for recent_item in recent_runs:
                if recent_item.status != "failed":
                    break
                consecutive_failures += 1
            if consecutive_failures >= 2:
                await self.repository.add_alert(OperationAlert(
                    alert_type="collection_failed",
                    severity="high" if consecutive_failures >= 3 else "medium",
                    source_id=job.source_id,
                    job_id=job.id,
                    run_id=run.id,
                    title=f"连续 {consecutive_failures} 次采集失败：{job.name}",
                    details={
                        "error": error_summary,
                        "target_url": job.target_url,
                        "consecutive_failures": consecutive_failures,
                    },
                ))
            job.last_run_at = finished_at
            job.last_status = "failed"
            job.last_message = summary_message[:2000]
            await self.session.commit()
            raise HTTPException(status_code=422, detail=f"公开搜索雷达全部检索失败：{error_summary}")

        run.status = report.status
        run.item_count = report.search_results_count
        run.changed_count = report.inserted_valid_count
        run.error_message = error_summary
        run.finished_at = finished_at
        await self._record_step(
            run.id,
            None,
            PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
            report.status,
            processor_version=f"public-search-radar:{report.provider}",
            input_payload=input_payload,
            output_payload=summary_dict,
            error_message=error_summary,
        )
        ingestion = await self.repository.add_ingestion(DataIngestion(
            source_id=job.source_id,
            ingestion_type=PUBLIC_SEARCH_RADAR_COLLECTION_TYPE,
            title=job.name,
            source_url=job.target_url,
            status=report.status,
            extraction_text=json.dumps(summary_dict, ensure_ascii=False),
            suggested_facts=[],
            error_message=error_summary,
            created_by=actor,
        ))
        job.last_run_at = finished_at
        job.last_status = report.status
        job.last_message = summary_message[:2000]
        await self._resolve_collection_failure_alerts(job.id)
        await self.session.commit()
        return self._ingestion_read(ingestion)

    async def list_collection_runs(
        self, *, job_id: str | None = None, status: str | None = None
    ) -> list[CollectionRunRead]:
        return [
            CollectionRunRead.model_validate(item)
            for item in await self.repository.list_collection_runs(job_id=job_id, status=status)
        ]

    async def collection_run_detail(self, run_id: str) -> CollectionRunDetail:
        run = await self.repository.get_collection_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="未找到采集运行")
        snapshots = await self.repository.snapshots_for_run(run_id)
        steps = await self.repository.steps_for_run(run_id)
        return CollectionRunDetail(
            **CollectionRunRead.model_validate(run).model_dump(),
            snapshots=[SourceSnapshotRead.model_validate(item) for item in snapshots],
            steps=[ProcessingStepRead.model_validate(item) for item in steps],
        )

    async def retry_collection_run(self, run_id: str, actor: str) -> DataIngestionRead:
        previous = await self.repository.get_collection_run(run_id)
        if not previous:
            raise HTTPException(status_code=404, detail="未找到采集运行")
        if previous.status != "failed":
            raise HTTPException(status_code=409, detail="只有失败的采集运行可以重试")
        job = await self.repository.get_collection_job(previous.job_id)
        if not job:
            raise HTTPException(status_code=404, detail="未找到采集任务")
        if previous.attempt >= job.max_retries + 1:
            raise HTTPException(status_code=409, detail="已达到该任务允许的最大重试次数")
        return await self.run_collection_job(
            job.id,
            actor,
            trigger_type="retry",
            attempt=previous.attempt + 1,
        )

    async def reprocess_collection_run(
        self,
        run_id: str,
        payload: CollectionReprocessRequest,
        actor: str,
    ) -> DataIngestionRead:
        previous = await self.repository.get_collection_run(run_id)
        if not previous:
            raise HTTPException(status_code=404, detail="未找到采集运行")
        snapshots = await self.repository.snapshots_for_run(run_id)
        if not snapshots:
            raise HTTPException(status_code=409, detail="该运行没有可重新治理的原始快照")
        original = snapshots[-1]
        job = await self.repository.get_collection_job(previous.job_id)
        if not job:
            raise HTTPException(status_code=404, detail="未找到采集任务")
        if payload.governance_rule_version:
            await self._require_governance_rule(payload.governance_rule_version)
        now = datetime.now(timezone.utc)
        run = await self.repository.add_collection_run(CollectionRun(
            job_id=job.id,
            trigger_type="reprocess",
            status="running",
            idempotency_key=f"{job.id}:reprocess:{uuid4()}",
            started_at=now,
        ))
        snapshot = await self.repository.add_snapshot(SourceSnapshot(
            run_id=run.id,
            source_url=original.source_url,
            final_url=original.final_url,
            response_status=original.response_status,
            content_hash=original.content_hash,
            attachment_hash=original.attachment_hash,
            structure_hash=original.structure_hash,
            storage_path=original.storage_path,
            change_type="reprocessed",
            diff_summary={
                **(original.diff_summary or {}),
                "reprocessed_from_run_id": previous.id,
                "reprocessed_from_snapshot_id": original.id,
            },
        ))
        try:
            await self._record_step(
                run.id,
                snapshot.id,
                "capture",
                "succeeded",
                output_payload={"reused_snapshot_id": original.id},
            )
            extracted_text = self._extract_snapshot_text(snapshot)
            if not extracted_text:
                raise RuntimeError("原始快照没有可提取的文本")
            evidence = await self.repository.add_evidence(DataEvidence(
                source_id=job.source_id,
                title=f"{job.name} · 重新治理 · {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                url=original.final_url or original.source_url,
                file_path=original.storage_path,
                excerpt=self._excerpt(extracted_text),
                created_by=actor,
            ))
            snapshot.evidence_id = evidence.id
            suggestions = self._suggest_facts(extracted_text, job.extraction_hint)
            ingestion = await self.repository.add_ingestion(DataIngestion(
                source_id=job.source_id,
                evidence_id=evidence.id,
                ingestion_type="reprocess",
                title=job.name,
                file_path=original.storage_path,
                source_url=original.final_url or original.source_url,
                extraction_text=extracted_text,
                suggested_facts=suggestions,
                status="extracted",
                created_by=actor,
            ))
            parser_key = payload.parser_key or job.parser_key
            rule_version = payload.governance_rule_version or job.governance_rule_version
            await self._record_step(
                run.id,
                snapshot.id,
                "extract",
                "succeeded",
                processor_version=f"parser:{parser_key}",
                input_payload={"source_run_id": previous.id},
                output_payload={"characters": len(extracted_text), "suggestion_count": len(suggestions)},
            )
            candidates = await self._create_automatic_candidates(
                job,
                evidence,
                extracted_text,
                suggestions,
                actor,
                governance_seed=f"{original.content_hash}:{original.attachment_hash or '-'}",
                governance_rule_version=rule_version,
                run_id=run.id,
            )
            await self._record_step(
                run.id,
                snapshot.id,
                "normalize",
                "succeeded",
                processor_version=rule_version or "governance-baseline-v1",
                input_payload={"source_run_id": previous.id},
                output_payload={"candidate_fact_ids": [item.id for item in candidates]},
            )
            run.status = "pending_review" if candidates else "normalized"
            run.item_count = 1
            run.changed_count = 0
            run.finished_at = datetime.now(timezone.utc)
            await self.session.commit()
            return self._ingestion_read(ingestion)
        except (RuntimeError, ValueError, OSError) as error:
            run.status = "failed"
            run.error_message = str(error)
            run.finished_at = datetime.now(timezone.utc)
            await self._record_step(
                run.id, snapshot.id, "reprocess", "failed", error_message=str(error)
            )
            await self.session.commit()
            raise HTTPException(status_code=422, detail=f"重新治理失败：{error}") from error

    async def list_ingestions(self) -> list[DataIngestionRead]:
        return [self._ingestion_read(item) for item in await self.repository.list_ingestions()]

    async def _record_step(
        self,
        run_id: str,
        snapshot_id: str | None,
        step_name: str,
        status: str,
        *,
        processor_version: str | None = None,
        input_payload: dict | None = None,
        output_payload: dict | None = None,
        error_message: str | None = None,
    ) -> ProcessingStep:
        now = datetime.now(timezone.utc)
        return await self.repository.add_processing_step(ProcessingStep(
            run_id=run_id,
            snapshot_id=snapshot_id,
            step_name=step_name,
            status=status,
            processor_version=processor_version,
            input_payload=input_payload or {},
            output_payload=output_payload or {},
            error_message=error_message,
            started_at=now,
            finished_at=now,
        ))

    async def _resolve_collection_failure_alerts(self, job_id: str) -> None:
        now = datetime.now(timezone.utc)
        for alert in await self.repository.open_alerts_for_job(job_id, "collection_failed"):
            alert.status = "resolved"
            alert.resolved_at = now

    async def _create_automatic_candidates(
        self,
        job: CollectionJob,
        evidence: DataEvidence,
        extracted_text: str,
        suggestions: list[dict],
        actor: str,
        *,
        governance_seed: str,
        governance_rule_version: str | None = None,
        run_id: str | None = None,
    ) -> list[DataFact]:
        if not job.region:
            return []
        year_match = re.search(r"20\d{2}", extracted_text[:2000])
        if not year_match:
            return []
        reference_year = int(year_match.group())
        if not 2020 <= reference_year <= 2100:
            return []
        rule_version = governance_rule_version or job.governance_rule_version or "governance-baseline-v1"
        rule = None
        if rule_version != "governance-baseline-v1":
            rule = await self._require_governance_rule(rule_version)
        rule_config = rule.rules if rule else {}
        field_aliases = rule_config.get("field_aliases", {})
        entity_aliases = rule_config.get("entity_aliases", {})
        allowed_fact_types = set(rule_config.get("allowed_fact_types", []))
        entity_name = entity_aliases.get(job.name, job.name)
        candidates = []
        seen = set()
        for suggestion in suggestions:
            entity_name = entity_aliases.get(suggestion.get('entity_name', job.name), suggestion.get('entity_name', job.name))
            fact_type = suggestion.get("fact_type")
            field = field_aliases.get(suggestion.get("field"), suggestion.get("field"))
            key = (entity_name, fact_type, field)
            if fact_type not in {"school", "admission", "policy"} or not field or key in seen:
                continue
            if allowed_fact_types and fact_type not in allowed_fact_types:
                continue
            seen.add(key)
            governance_key = hashlib.sha256(
                f"{governance_seed}:{rule_version}:{entity_name}:{fact_type}:{field}".encode()
            ).hexdigest()
            existing = await self.repository.find_automatic_fact(
                fact_type=fact_type,
                entity_name=entity_name,
                field=field,
                region=job.region,
                reference_year=reference_year,
                governance_key=governance_key,
            )
            if existing:
                continue
            candidate_value = suggestion.get('value') or {
                "summary": self._excerpt(extracted_text),
                "extraction_reason": suggestion.get("reason"),
            }
            matching = await self.repository.matching_facts(
                fact_type=fact_type,
                entity_name=entity_name,
                field=field,
                region=job.region,
                reference_year=reference_year,
            )
            conflicts = [
                item for item in matching
                if item.scope.get("governance_key") != governance_key and item.value != candidate_value
            ]
            candidate = await self.repository.add_fact(DataFact(
                fact_type=fact_type,
                entity_name=entity_name,
                field=field,
                region=job.region,
                reference_year=reference_year,
                scope={
                    **suggestion.get('scope', {}),
                    "auto_extracted": True,
                    "needs_entity_review": True,
                    "collection_job_id": job.id,
                    "governance_key": governance_key,
                    "governance_rule_version": rule_version,
                    "conflict_fact_ids": [item.id for item in conflicts],
                },
                value=candidate_value,
                evidence_ids=[evidence.id],
                confidence="observation",
                status="pending_review",
                review_note="自动治理候选，发布前必须核对实体、字段和值。",
                created_by=actor,
            ))
            candidates.append(candidate)
            if conflicts:
                await self.repository.add_alert(OperationAlert(
                    alert_type="data_conflict",
                    severity="high" if any(item.status == "approved" for item in conflicts) else "medium",
                    source_id=job.source_id,
                    job_id=job.id,
                    run_id=run_id,
                    title=f"数据冲突：{entity_name} · {field}",
                    details={
                        "candidate_fact_id": candidate.id,
                        "conflict_fact_ids": [item.id for item in conflicts],
                        "reference_year": reference_year,
                        "region": job.region,
                    },
                ))
        return candidates

    async def create_fact(self, payload: DataFactCreate, actor: str) -> DataFactRead:
        from app.services.junior_school_position import STRUCTURE_FIELD, CohortStructure
        if payload.fact_type == 'school' and payload.field == STRUCTURE_FIELD:
            from pydantic import ValidationError
            try:
                structure = CohortStructure.model_validate(payload.value)
            except ValidationError as error:
                raise HTTPException(422, '请核对初中届别、校区、班型人数和比例区间') from error
            if not payload.evidence_ids or payload.scope.get('campus') != structure.campus:
                raise HTTPException(422, '初中年级结构须关联证据和适用校区')
        evidence = await self.repository.get_evidence(payload.evidence_ids)
        if len(evidence) != len(set(payload.evidence_ids)):
            raise HTTPException(status_code=422, detail="存在未登记的证据，不能创建候选事实")
        fact = await self.repository.add_fact(DataFact(**payload.model_dump(), created_by=actor))
        await self.session.commit()
        return DataFactRead.model_validate(fact)

    async def import_admissions(self, payload: AdmissionImportCreate, actor: str) -> list[DataFactRead]:
        """Atomic, evidence-linked intake. Existing published facts are never overwritten."""
        if payload.source_id and not await self.repository.get_source(payload.source_id):
            raise HTTPException(status_code=404, detail="未找到数据来源")
        keys = [(r.school.strip(), r.campus.strip(), r.batch.strip(), r.admission_type) for r in payload.rows]
        if len(await self.repository.get_evidence(payload.evidence_ids)) != len(set(payload.evidence_ids)):
            raise HTTPException(status_code=422, detail="关联的原始资料不存在，请重新选择")
        if len(set(keys)) != len(keys):
            raise HTTPException(status_code=422, detail="同一表格包含学校、校区、批次和招生方式均相同的重复行，请先核对")
        if any(r.score > r.full_mark or not r.school.strip() or not r.campus.strip() or not r.batch.strip() for r in payload.rows):
            raise HTTPException(status_code=422, detail="学校、校区、批次不能为空，录取分数不能超过满分")
        existing = await self.repository.list_facts(None)
        import_key = hashlib.sha256(payload.model_dump_json().encode()).hexdigest()
        previous = [f for f in existing if f.scope.get('import_key') == import_key]
        if previous:
            return [DataFactRead.model_validate(f) for f in previous]
        evidence = await self.repository.add_evidence(DataEvidence(
            source_id=payload.source_id, title=payload.title, url=payload.source_url,
            excerpt=payload.excerpt or None, created_by=actor,
        ))
        facts = []
        for row in payload.rows:
            scope = dict(campus=row.campus.strip(), batch=row.batch.strip(), admission_type=row.admission_type)
            scope['import_key'] = import_key
            if row.school_code:
                scope['school_code'] = row.school_code
            value = dict(score=row.score, full_mark=row.full_mark, source=payload.title,
                         published_on=payload.published_on.isoformat(), evidence_kind='reported_admission')
            if row.rank:
                value.update(rank=row.rank, rank_kind='reported_unverified')
            conflicts = [f.id for f in existing if f.entity_name == row.school.strip()
                         and f.reference_year == payload.reference_year and f.region == payload.region
                         and f.field == '录取参考线' and all(f.scope.get(k) in (None, scope.get(k)) for k in ('campus', 'batch', 'admission_type'))]
            if conflicts:
                scope['conflict_fact_ids'] = conflicts
            fact = await self.repository.add_fact(DataFact(
                fact_type='admission', entity_name=row.school.strip(), field='录取参考线',
                region=payload.region, reference_year=payload.reference_year, scope=scope, value=value,
                evidence_ids=list(dict.fromkeys([evidence.id, *payload.evidence_ids])), confidence='observation', status='pending_review',
                review_note=f"已有同口径记录，需核对差异：{', '.join(conflicts)}" if conflicts else None,
                created_by=actor,
            ))
            facts.append(fact)
        await self.session.commit()
        return [DataFactRead.model_validate(f) for f in facts]

    async def list_facts(self, status: str | None = None) -> list[DataFactRead]:
        return [DataFactRead.model_validate(fact) for fact in await self.repository.list_facts(status)]

    async def review_fact(self, fact_id: str, payload: DataFactReview, actor: str) -> DataFactRead:
        fact = await self.repository.get_fact(fact_id)
        if not fact:
            raise HTTPException(status_code=404, detail="未找到候选事实")
        if payload.decision == 'approved' and fact.scope.get('model_collection_key'):
            corrected = payload.corrected
            if (not corrected or corrected.scope.get('needs_entity_review') or corrected.scope.get('missing_fields')
                or not set(fact.evidence_ids).issubset(corrected.evidence_ids) or not (payload.note or '').strip()):
                raise HTTPException(422, '请关联原件并填写核对说明，完成业务口径核对后再通过')
        if payload.corrected:
            if fact.status != 'pending_review':
                raise HTTPException(status_code=409, detail="已审核事实不可原地修改，请新建修正候选")
            previous = dict(entity_name=fact.entity_name, field=fact.field, value=fact.value, scope=fact.scope)
            changes = payload.corrected.model_dump()
            if len(await self.repository.get_evidence(payload.corrected.evidence_ids)) != len(set(payload.corrected.evidence_ids)):
                raise HTTPException(status_code=422, detail='修改引用的证据不存在')
            changes['scope'] = {**changes['scope'], 'correction_history': [*(fact.scope.get('correction_history') or []),
                {'before': previous, 'actor': actor, 'at': datetime.now(timezone.utc).isoformat()}]}
            for key, value in changes.items():
                setattr(fact, key, value)
        reviewed = await self.repository.review_fact(fact, payload.decision, payload.note, actor)
        await self.session.commit()
        return DataFactRead.model_validate(reviewed)

    async def publish_release(self, payload: DataReleaseCreate, actor: str) -> DataReleaseRead:
        requested_ids = list(dict.fromkeys(payload.fact_ids))
        facts = []
        for fact_id in requested_ids:
            fact = await self.repository.get_fact(fact_id)
            if not fact:
                raise HTTPException(status_code=404, detail=f"未找到候选事实：{fact_id}")
            facts.append(fact)

        invalid_facts = [fact for fact in facts if fact.status != "approved"]
        if invalid_facts:
            raise HTTPException(status_code=422, detail="只能发布已审核通过的事实")
        if payload.data_purpose == 'school_directory' and any(f.fact_type != 'school' for f in facts):
            raise HTTPException(status_code=422, detail="学校资料版本只能包含学校资料")
        for fact in facts:
            if fact.scope.get('missing_fields') or fact.scope.get('needs_entity_review') or fact.scope.get('conflict_fact_ids'):
                raise HTTPException(status_code=422, detail=f"{fact.entity_name}仍有待核对字段，请先核对修改再发布")
            if fact.field == '一分一段参考点':
                from app.services.curve_calibration import validate_curve
                points = tuple(tuple(p) for p in fact.value.get('points', []))
                candidates = fact.value.get('candidate_count')
                warnings = validate_curve(points, fact.value.get('max_score', 0), candidates)
                if candidates is None and fact.value.get('population_basis') == 'rank_coordinate_only':
                    warnings = [warning for warning in warnings if not warning.startswith('缺少全体考生人数')]
                if warnings:
                    raise HTTPException(status_code=422,detail='；'.join(warnings))
        mismatched_facts = [
            fact for fact in facts if fact.region != payload.region or fact.reference_year != payload.reference_year
        ]
        if mismatched_facts:
            raise HTTPException(status_code=422, detail="发布版本的地区和年度必须与事实一致")

        if payload.base_release_id:
            base = await self.session.get(DataRelease, payload.base_release_id)
            if not base or base.region != payload.region or base.reference_year != payload.reference_year or base.environment != payload.environment:
                raise HTTPException(status_code=422, detail='基础版本的地区、年度及环境必须相同')
            if base.data_purpose != payload.data_purpose:
                raise HTTPException(status_code=422, detail='基础版本的发布用途必须相同')
            previous = []
            for kind in ('school','admission','policy'):
                previous.extend(await self.repository.facts_in_release(base.id, kind))
            def key(fact):
                return (fact.fact_type, fact.entity_name, fact.field,
                        *(fact.scope.get(k) for k in ('campus','batch','admission_type','school_code')))
            replacements = {key(f) for f in facts}
            facts = [f for f in previous if f.id not in payload.remove_fact_ids and key(f) not in replacements] + facts

        canonical = [f for f in facts if f.field == '录取参考线' and f.scope.get('canonical_admission') is True]
        if canonical:
            from app.services.position_engine import PositionEngine
            curves = {f.id: f for f in facts if f.field == '一分一段参考点' and f.fact_type == 'admission'}
            if len(curves) > 1:
                raise HTTPException(422, '每个年度预测版本只可使用一份分段参考')
            keys = set()
            for fact in canonical:
                scope, value = fact.scope, fact.value
                key = tuple(scope.get(k) for k in ('admission_unit', 'school_code', 'campus', 'batch', 'admission_type'))
                if not all(isinstance(v, str) and v.strip() for v in key) or key in keys:
                    raise HTTPException(422, '录取参考缺少唯一的招生身份或存在同口径重复')
                keys.add(key)
                kind, rank, score = value.get('rank_kind'), value.get('rank'), value.get('score')
                if kind == 'verified_actual':
                    known_count = next((curve.value.get('candidate_count') for curve in curves.values()
                                        if curve.scope.get('admission_unit') == scope.get('admission_unit')), None)
                    if (type(rank) is not int or rank <= 0 or fact.confidence not in ('official', 'verified')
                            or (known_count is not None and rank > known_count)
                            or scope['admission_type'] != '统招' or scope['batch'] not in ('第一批次', '第二批次', '正常批', '普通批')):
                        raise HTTPException(422, '实录位次需要已核实的正常批统招记录')
                    continue
                if kind is None and rank is None:
                    continue
                if kind != 'curve_derived':
                    raise HTTPException(422, '请标明已采用位次的来源')
                curve = curves.get(value.get('rank_curve_fact_id'))
                if not curve or curve.scope.get('admission_unit') != scope.get('admission_unit'):
                    raise HTTPException(422, '录取位次须引用本版本内同招生单元的分段表')
                points = tuple(tuple(p) for p in curve.value['points'])
                if (value.get('full_mark') != curve.value.get('max_score') or type(rank) is not int
                        or type(score) not in (float, int) or PositionEngine(points).estimate(score).rank != rank):
                    raise HTTPException(422, '录取参考位次与对应分段表不一致')

        release = await self.repository.add_release(
            DataRelease(
                name=payload.name,
                region=payload.region,
                reference_year=payload.reference_year,
                environment=payload.environment,
                data_purpose=payload.data_purpose,
                usable_for_prediction=payload.usable_for_prediction,
                valid_from=payload.valid_from,
                valid_until=payload.valid_until,
                notes=payload.notes,
                published_at=datetime.now(timezone.utc),
                published_by=actor,
            ),
            facts,
        )
        now = datetime.now(timezone.utc)
        if (payload.environment == 'production' and payload.data_purpose == 'forecast'
            and payload.usable_for_prediction and (not payload.valid_from or payload.valid_from <= now)
            and (not payload.valid_until or payload.valid_until > now)):
            from app.services.student_service import StudentService
            await StudentService(self.session).queue_reference_refresh(payload.region, payload.reference_year)
        elif (payload.environment == 'production' and payload.data_purpose == 'school_directory'
              and (not payload.valid_from or payload.valid_from <= now)
              and (not payload.valid_until or payload.valid_until > now)):
            from app.services.junior_school_position import STRUCTURE_FIELD
            from app.services.student_service import StudentService
            for cohort, school in {(fact.value.get('cohort_year'), fact.entity_name)
                                   for fact in facts if fact.field == STRUCTURE_FIELD and fact.value.get('cohort_year')}:
                await StudentService(self.session).queue_reference_refresh(payload.region, cohort_year=cohort, junior_school=school)
        await self.session.commit()
        return self._release_read(release, len(facts))

    async def list_releases(self) -> list[DataReleaseRead]:
        releases = await self.repository.list_releases()
        return [self._release_read(release, await self.repository.release_fact_count(release.id)) for release in releases]

    async def release_facts(self, release_id: str) -> list[DataFactRead]:
        release = await self.session.get(DataRelease, release_id)
        if not release:
            raise HTTPException(status_code=404, detail="未找到发布版本")
        return [DataFactRead.model_validate(fact) for fact in await self.repository.all_facts_in_release(release_id)]

    async def fact_lineage(self, fact_id: str) -> FactLineageRead:
        fact = await self.repository.get_fact(fact_id)
        if not fact:
            raise HTTPException(status_code=404, detail="未找到数据事实")
        evidence_records = await self.repository.get_evidence(fact.evidence_ids)
        snapshots = await self.repository.snapshots_for_evidence(fact.evidence_ids)
        steps = await self.repository.steps_for_runs(list(dict.fromkeys(
            snapshot.run_id for snapshot in snapshots
        )))
        releases = await self.repository.releases_for_fact(fact.id)
        return FactLineageRead(
            fact=DataFactRead.model_validate(fact),
            evidence=[await self._evidence_read(item) for item in evidence_records],
            snapshots=[SourceSnapshotRead.model_validate(item) for item in snapshots],
            steps=[ProcessingStepRead.model_validate(item) for item in steps],
            releases=[
                self._release_read(item, await self.repository.release_fact_count(item.id))
                for item in releases
            ],
        )

    async def consume(
        self,
        fact_type: str,
        region: str,
        reference_year: int,
        entity_name: str | None = None,
    ) -> ConsumerDataResponse:
        if fact_type == 'school':
            facts = await self.repository.published_school_facts(region, reference_year, entity_name)
            releases = await self.repository.latest_releases_before(region, reference_year + 1)
            seen = set()
            for release in releases:
                for fact in await self.repository.facts_in_release(release.id, 'admission', entity_name):
                    if entity_name and fact.field in {'录取参考线', '招生计划'}:
                        key = (fact.reference_year, fact.field, str(fact.scope))
                        if key not in seen:
                            facts.append(fact)
                            seen.add(key)
            canonical = {(f.reference_year, f.entity_name, f.scope.get('school_code'), f.scope.get('campus'))
                         for f in facts if f.field == '录取参考线' and f.scope.get('canonical_admission') is True}
            facts = [f for f in facts if not (
                f.field == '录取参考线' and f.scope.get('canonical_admission') is not True
                and f.scope.get('admission_type') in (None, '统招', '统招参考')
                and any(f.reference_year == year and f.entity_name == name
                        and f.scope.get('school_code') in (None, code) and f.scope.get('campus') in (None, campus)
                        for year, name, code, campus in canonical)
            )]
            return ConsumerDataResponse(release=None, facts=[await self._consumer_fact(f) for f in facts])
        release = await self.repository.latest_release(region, reference_year)
        if not release:
            return ConsumerDataResponse(release=None, facts=[])
        facts = await self.repository.facts_in_release(release.id, fact_type, entity_name)
        consumer_facts = [await self._consumer_fact(fact) for fact in facts]
        return ConsumerDataResponse(
            release=self._release_read(release, len(facts)),
            facts=consumer_facts,
        )

    async def published_rank_curves_by_year(
        self,
        region: str,
        before_year: int,
    ) -> dict[int, tuple[float | None, tuple[tuple[float, int], ...]]]:
        """Return published per-year score-to-rank curves ({year: (max_score, points)})."""
        releases = await self.repository.latest_releases_before(region, before_year)
        curves: dict[int, tuple[float | None, tuple[tuple[float, int], ...]]] = {}
        for release in releases:
            if release.reference_year in curves:
                continue
            for fact in await self.repository.facts_in_release(release.id, "admission"):
                if fact.field != "一分一段参考点":
                    continue
                raw_points = fact.value.get("points") or []
                parsed = [
                    (float(point[0]), int(point[1]))
                    for point in raw_points
                    if isinstance(point, (list, tuple)) and len(point) == 2
                ]
                if len(parsed) >= 2:
                    max_score = fact.value.get("max_score")
                    curves[release.reference_year] = (
                        float(max_score) if isinstance(max_score, (int, float)) else None,
                        tuple(sorted(parsed, reverse=True)),
                    )
                    break
        return curves

    async def search_schools(
        self,
        region: str,
        reference_year: int,
        query: str,
        school_stage: str,
    ) -> ConsumerDataResponse:
        release = await self.repository.latest_release(region, reference_year)
        normalized_query = self._normalize_school_name(query)
        # School profiles can be published once and remain useful across a cohort.
        # Only published production facts may be used, including for search.
        if not release:
            release = await self.repository.latest_release_before(region, reference_year + 1)
        facts = await self.repository.published_school_facts(region, reference_year)
        candidates = []
        for fact in facts:
            fact_stage = fact.value.get("school_stage")
            if fact_stage != school_stage:
                continue
            names = [fact.entity_name, fact.value.get("short_name", ""),*fact.value.get('aliases',[])]
            normalized_names = [self._normalize_school_name(name) for name in names if name]
            if not any(normalized_query in name for name in normalized_names):
                continue
            ranking = min(
                0 if normalized_query == name else 1 if name.startswith(normalized_query) else 2
                for name in normalized_names
            )
            candidates.append((ranking, fact))
        matched = [fact for _, fact in sorted(candidates, key=lambda item: (item[0], item[1].entity_name))[:12]]
        return ConsumerDataResponse(
            release=self._release_read(release, len(matched)) if release else None,
            facts=[await self._consumer_fact(fact) for fact in matched],
        )

    async def school_options(self, region, reference_year, rank, query="", band="nearby", rank_low=None, rank_high=None,
                             *, district='', ownership=''):
        from app.services.published_reference_data import PublishedReferenceDataService
        from app.services.school_library_service import SchoolLibraryService
        from app.services.school_reference import school_districts
        directory = await SchoolLibraryService(self.session).schools(region, reference_year)
        available_filters = {
            field: sorted({school[field] for school in directory if school[field]})
            for field in ('district', 'ownership')
        }
        available_filters['district'] = school_districts(available_filters['district'])
        eligible = {}
        normalized_query = self._normalize_school_name(query)
        for school in directory:
            if (district and school['district'] != district) or (ownership and school['ownership'] != ownership):
                continue
            if any(normalized_query in self._normalize_school_name(value) for value in
                   [school['name'], school['school_code'], *school['aliases']]):
                eligible.setdefault(school['name'], []).append(school)
        browse = band == 'all' or (rank is None and rank_low is None)

        from app.services.evidence_calibration.guardrails import (
            CalibratedFactGuardrailResolver,
            build_school_guardrail,
            resolve_full_mark_for_year,
        )
        from app.services.scoring_scheme import scoring_scheme_for_region

        scheme = scoring_scheme_for_region('西安城六区' if region == '西安' else region, reference_year)

        async def response(rows, no_curve='', *, fallback_year=None):
            if browse:
                present = {row['name'] for row in rows}
                rows.extend(dict(name=name, district=schools[0]['district'], ownership=schools[0]['ownership'],
                                 school_code=schools[0]['school_code'] if len(schools) == 1 else None,
                                 campus=schools[0]['campus'] if len(schools) == 1 else None)
                            for name, schools in eligible.items() if name not in present)
            calibrated_map = await CalibratedFactGuardrailResolver(self.session).load_for_schools(
                school_names=[row['name'] for row in rows],
                school_codes=[row['school_code'] for row in rows if row.get('school_code')],
                region=region,
                max_reference_year=reference_year,
            )
            enriched_rows = []
            for row in rows:
                fact = (
                    calibrated_map.get(row['school_code'])
                    if row.get('school_code') and row['school_code'] in calibrated_map
                    else calibrated_map.get(row['name'])
                )
                row_year = row.get('reference_year') or fallback_year or reference_year
                view = build_school_guardrail(
                    fact,
                    school_name=row['name'],
                    school_code=row.get('school_code'),
                    campus=row.get('campus'),
                    region=region,
                    fallback_year=row_year,
                    fallback_admission_type='统招',
                    fallback_full_mark=resolve_full_mark_for_year(row_year, region),
                    audience='parent',
                )
                if not browse and view.ranking_excluded:
                    # D-grade / frozen_anomaly schools must not enter rank-matched recommendations.
                    continue
                dumped = view.model_dump(mode='json')
                enriched = {
                    **row,
                    'confidence_grade': view.confidence_grade,
                    'confidence_label': view.confidence_label,
                    'display_value_mode': view.display_value_mode,
                    'display_score_text': view.display_score_text,
                    'caliber_tags': dumped['caliber_tags'],
                    'safety_anchor_eligible': view.safety_anchor_eligible,
                    'safety_guardrail_warning': view.safety_guardrail_warning,
                    'evidence_disclosure': dumped['evidence_disclosure'],
                    'ranking_excluded': view.ranking_excluded,
                }
                if view.ranking_excluded:
                    enriched['rank_range'] = None
                enriched_rows.append(enriched)
            return {'schools': enriched_rows, 'filters': available_filters, 'rank': rank,
                    'message': '' if enriched_rows else no_curve or '没有符合条件的学校，可调整区域、办学性质或排名'}

        data = await PublishedReferenceDataService(self.session).load_historical_bundle(region, reference_year)
        if not data or not data.candidate_count or not data.rank_points:
            return await response([], '该招生单元的录取位置数据尚未补齐')
        if not scheme:
            return await response([], '该招生单元尚未配置计分方案')
        # Read the same active parameters used by prediction, not arbitrary new defaults.
        from app.repositories.analysis_repository import AnalysisRepository
        repo = AnalysisRepository(self.session)
        annual = await repo.active_model(region, 'annual_distribution')
        boundary_version = await repo.active_model(region, 'school_boundary')
        from app.services.prediction import BaselinePredictionEngine, PredictionInput
        prediction = BaselinePredictionEngine(data, annual_distribution_parameters=annual.parameters if annual else None,
                                              school_boundary_parameters=boundary_version.parameters if boundary_version else None)
        curve = prediction._annual_curve(
            PredictionInput(total_score=0, class_rank=None, target_school=None, analysis_year=reference_year,
                            admission_region='西安城六区' if region == '西安' else region))
        if not curve:
            return await response([], '暂缺有效位次曲线')
        names = set()
        for school in data.school_references:
            if not school.rank or not school.candidate_count:
                continue
            if school.name in eligible or (not district and not ownership and normalized_query in self._normalize_school_name(school.name)):
                names.add(school.name)
        rows = []
        for name in sorted(names):
            boundary = prediction._school_boundary(name, curve.candidate_count)
            if not boundary:
                continue
            center = round(sum(boundary.rank_range)/2)
            center_rank = (rank_low + rank_high) / 2 if rank_low is not None else rank
            distance = abs(center-center_rank) if center_rank else 0
            if rank_low is not None and band == 'nearby':
                if boundary.rank_range[1] < rank_low or boundary.rank_range[0] > rank_high:
                    continue
            elif rank and band == 'nearby' and distance > curve.candidate_count * .08:
                continue
            metadata = eligible.get(name, [{}])[0]
            rows.append(dict(name=name, rank_range=boundary.rank_range, reference_year=data.reference_year,
                             district=metadata.get('district'), ownership=metadata.get('ownership'),
                             school_code=metadata.get('school_code') if len(eligible.get(name, [])) == 1 else None,
                             campus=metadata.get('campus') if len(eligible.get(name, [])) == 1 else None,
                             distance=distance, note='历年录取位置推算，供择校参考，不代表录取承诺'))
        return await response(sorted(rows, key=lambda row: (row['distance'], row['name'])), fallback_year=data.reference_year)

    async def _consumer_fact(self, fact: DataFact) -> ConsumerFact:
        evidence = [await self._evidence_read(record) for record in await self.repository.get_evidence(fact.evidence_ids)]
        return ConsumerFact(
            id=fact.id,
            fact_type=fact.fact_type,
            entity_name=fact.entity_name,
            field=fact.field,
            region=fact.region,
            reference_year=fact.reference_year,
            scope=fact.scope,
            value=fact.value,
            confidence=fact.confidence,
            evidence=evidence,
        )

    async def _evidence_read(self, evidence: DataEvidence) -> EvidenceRead:
        source = await self.repository.source_for_evidence(evidence)
        return EvidenceRead(
            id=evidence.id,
            source_id=evidence.source_id,
            title=evidence.title,
            url=evidence.url,
            file_path=evidence.file_path,
            excerpt=evidence.excerpt,
            captured_at=evidence.captured_at,
            source_name=source.name if source else None,
            source_type=source.source_type if source else None,
        )

    @staticmethod
    def _ingestion_read(ingestion: DataIngestion) -> DataIngestionRead:
        return DataIngestionRead.model_validate(ingestion)

    async def _capture_attachments(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        html: str,
    ) -> list[dict]:
        if not html:
            return []
        supported = {".pdf", ".docx", ".xlsx", ".xls", ".csv", ".json", ".txt", ".md", ".png", ".jpg", ".jpeg"}
        base_host = urlparse(base_url).hostname
        candidates = []
        for raw_url in re.findall(r"href\s*=\s*['\"]([^'\"]+)['\"]", html, flags=re.I):
            absolute_url = urljoin(base_url, raw_url)
            parsed = urlparse(absolute_url)
            suffix = Path(parsed.path).suffix.lower()
            if suffix not in supported or parsed.hostname != base_host or absolute_url in candidates:
                continue
            candidates.append(absolute_url)
            if len(candidates) >= 10:
                break

        attachments = []
        for attachment_url in candidates:
            suffix = Path(urlparse(attachment_url).path).suffix.lower()
            item = {"url": attachment_url, "suffix": suffix}
            try:
                self._validate_collect_url(attachment_url)
                content_parts = []
                content_size = 0
                async with client.stream(
                    "GET",
                    attachment_url,
                    headers={"User-Agent": "NextPath-DataCollector/0.1"},
                ) as response:
                    if response.status_code >= 400 or 300 <= response.status_code < 400:
                        raise RuntimeError(f"附件访问返回 HTTP {response.status_code}")
                    declared_size = int(response.headers.get("content-length", "0") or 0)
                    if declared_size > settings.max_upload_size:
                        raise RuntimeError("附件超过 10MB")
                    async for chunk in response.aiter_bytes():
                        content_size += len(chunk)
                        if content_size > settings.max_upload_size:
                            raise RuntimeError("附件超过 10MB")
                        content_parts.append(chunk)
                    content_type = response.headers.get("content-type")
                content = b"".join(content_parts)
                content_hash = hashlib.sha256(content).hexdigest()
                stored_name = f"data-attachments/{content_hash}{suffix}"
                destination = settings.upload_dir / stored_name
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.exists():
                    destination.write_bytes(content)
                item.update({
                    "content_hash": content_hash,
                    "storage_path": stored_name,
                    "size": content_size,
                    "content_type": content_type,
                })
            except (httpx.HTTPError, RuntimeError, ValueError, OSError, socket.gaierror) as error:
                item["error"] = str(error)
            attachments.append(item)
        return attachments

    @staticmethod
    def _attachment_hash_difference(
        attachments: list[dict], previous: SourceSnapshot | None, *, added: bool
    ) -> list[str]:
        current = {item["content_hash"] for item in attachments if item.get("content_hash")}
        previous_items = (previous.diff_summary or {}).get("attachments", []) if previous else []
        old = {item["content_hash"] for item in previous_items if item.get("content_hash")}
        return sorted(current - old if added else old - current)

    def _build_text_diff(
        self,
        previous: SourceSnapshot | None,
        current_text: str,
        content_type: str,
    ) -> dict:
        if not previous or not previous.storage_path:
            return {"similarity": None, "added": [], "removed": []}
        previous_path = settings.upload_dir / previous.storage_path
        if not previous_path.exists():
            return {"similarity": None, "added": [], "removed": []}
        previous_raw = previous_path.read_text(encoding="utf-8", errors="replace")
        if "html" in content_type:
            previous_raw = self._html_to_text(previous_raw)
            current_text = self._html_to_text(current_text)
        previous_parts = self._diff_parts(previous_raw)
        current_parts = self._diff_parts(current_text)
        matcher = difflib.SequenceMatcher(a=previous_parts, b=current_parts, autojunk=False)
        added = []
        removed = []
        for operation, left_start, left_end, right_start, right_end in matcher.get_opcodes():
            if operation in {"insert", "replace"}:
                added.extend(current_parts[right_start:right_end])
            if operation in {"delete", "replace"}:
                removed.extend(previous_parts[left_start:left_end])
        return {
            "similarity": round(matcher.ratio(), 4),
            "added": added[:12],
            "removed": removed[:12],
            "added_count": len(added),
            "removed_count": len(removed),
        }

    @staticmethod
    def _diff_parts(value: str) -> list[str]:
        return [
            part.strip()
            for part in re.split(r"(?<=[。！？；.!?;])|\n+", value)
            if part.strip()
        ][:2000]

    def _extract_attachment_text(self, attachments: list[dict]) -> str:
        extracted = []
        for item in attachments:
            storage_path = item.get("storage_path")
            if not storage_path:
                continue
            path = settings.upload_dir / storage_path
            if not path.exists():
                continue
            text_value, _ = self._extract_document_text(path.read_bytes(), path.suffix.lower())
            if text_value:
                extracted.append(text_value)
        return "\n".join(extracted)

    def _extract_snapshot_text(self, snapshot: SourceSnapshot) -> str:
        if not snapshot.storage_path:
            return ""
        path = settings.upload_dir / snapshot.storage_path
        if not path.exists():
            raise RuntimeError("原始快照文件不存在")
        content = path.read_bytes()
        if path.suffix.lower() == ".html":
            extracted = self._html_to_text(content.decode("utf-8", errors="replace"))
        else:
            extracted, error = self._extract_document_text(content, path.suffix.lower())
            if error and not extracted:
                raise RuntimeError(error)
            extracted = extracted or ""
        attachment_text = self._extract_attachment_text(
            (snapshot.diff_summary or {}).get("attachments", [])
        )
        return f"{extracted}\n{attachment_text}".strip()

    @staticmethod
    def _extract_document_text(content: bytes, suffix: str) -> tuple[str | None, str | None]:
        try:
            if suffix in {".txt", ".md", ".csv", ".json"}:
                return content.decode("utf-8", errors="replace"), None
            if suffix == ".xlsx":
                from xml.etree import ElementTree as ET
                from io import BytesIO, StringIO
                import csv
                ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
                output = StringIO()
                writer = csv.writer(output)
                with ZipFile(BytesIO(content)) as archive:
                    if sum(i.file_size for i in archive.infolist()) > 50 * 1024 * 1024:
                        return None, '解压后的文件过大，请拆分表格'
                    strings = []
                    if 'xl/sharedStrings.xml' in archive.namelist():
                        strings = [''.join(si.itertext()) for si in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
                    for sheet in sorted(n for n in archive.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n)):
                        root = ET.fromstring(archive.read(sheet))
                        for row in root.findall('.//s:row', ns):
                            cells = {}
                            for cell in row:
                                address = re.match(r'[A-Z]+', cell.get('r', 'A')).group()
                                index = 0
                                for char in address:
                                    index = index * 26 + ord(char) - 64
                                value = cell.find('s:v', ns)
                                text = value.text if value is not None else ''.join(cell.itertext())
                                if cell.get('t') == 's' and text:
                                    text = strings[int(text)]
                                cells[index - 1] = text or ''
                            if cells and max(cells) < 500:
                                writer.writerow([cells.get(i, '') for i in range(max(cells) + 1)])
                return output.getvalue(), None
            if suffix == ".docx":
                with ZipFile(__import__("io").BytesIO(content)) as archive:
                    xml = archive.read("word/document.xml").decode("utf-8", errors="replace")
                return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", xml)).strip(), None
            if suffix == ".pdf":
                try:
                    from pypdf import PdfReader
                    reader = PdfReader(__import__("io").BytesIO(content))
                    return "\n".join(page.extract_text() or "" for page in reader.pages), None
                except ImportError:
                    return None, "PDF 已保存，当前服务未安装文本提取组件，待后续解析。"
        except Exception as error:
            return None, f"文件已保存，但文本提取失败：{error}"
        return None, None

    @staticmethod
    def _html_to_text(value: str) -> str:
        no_script = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", value, flags=re.I)
        no_script = re.sub(r'</(?:tr|p|div|li|h[1-6])\s*>|<br\s*/?>', '\n', no_script, flags=re.I)
        return '\n'.join(re.sub(r'\s+',' ',line).strip() for line in re.sub(r"<[^>]+>", " ", no_script).splitlines() if line.strip())

    @staticmethod
    def _excerpt(value: str | None) -> str | None:
        return value[:3900] if value else None

    @staticmethod
    def _suggest_facts(text: str | None, hint: str | None = None) -> list[dict]:
        if not text:
            return []
        hints = []
        # Extract explicit counts only. Unit/cohort interpretation remains an
        # operator review, never inferred from a city-wide article title.
        for match in re.finditer(r'(九年级|八年级)(?:考生|学生)?\s*([0-9]{3,7})\s*人',text):
            grade=9 if match.group(1)=='九年级' else 8
            hints.append({'fact_type':'admission','field':f'{match.group(1)}人数',
                'value':{'count':int(match.group(2)),'kind':'reported_count','source':'原文明确人数，待核对统计范围'},
                'scope':{'grade':grade,'missing_fields':['admission_unit','metric','cohort_year']},
                'reason':'原文明确列出年级和人数，需核对报名/实考、届别与招生单元'})
        for match in re.finditer(r'([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z（）()·\d]{2,60}(?:中学|高中|学校))\s*[,，\t :：]\s*(\d{2,3}(?:\.\d+)?)\s*(?:分|[,，\t\n]|$)', text):
            name, score = match.group(1), float(match.group(2))
            hints.append({'fact_type':'admission', 'field':'录取参考线', 'entity_name':name,
                          'value':{'score':score, 'source':'原始资料自动抽取，待核验'},
                          'scope':{'missing_fields':['campus','batch','admission_type','full_mark']},
                          'reason':'原文明确列出学校与分数，请核对口径'})
        if hints:
            return hints[:200]
        for marker, fact_type, field in (
            ("一分一段", "admission", "一分一段参考点"),
            ("招生计划", "admission", "招生计划"),
            ("录取", "admission", "录取参考线"),
            ("志愿", "policy", "中招政策摘要"),
            ("学校", "school", "学校档案"),
        ):
            if marker in text:
                hints.append({"fact_type": fact_type, "field": field, "reason": f"文本包含“{marker}”，需要人工结构化和交叉核验。"})
        if hint:
            hints.insert(0, {"fact_type": "manual", "field": "采集说明", "reason": hint})
        return hints[:6]

    @staticmethod
    def _validate_collect_url(value: str) -> None:
        from urllib.parse import urlparse
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("采集地址必须是 HTTP 或 HTTPS 公网地址")
        addresses = socket.getaddrinfo(parsed.hostname, None, type=socket.SOCK_STREAM)
        for item in addresses:
            address = ipaddress.ip_address(item[4][0])
            if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
                raise ValueError("采集地址不能指向内网或本机")

    @staticmethod
    def _validate_radar_target_url(value: str) -> None:
        from urllib.parse import urlparse
        stripped = (value or "").strip()
        if (
            not stripped
            or len(stripped) > 1024
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in stripped)
        ):
            raise ValueError("公开搜索雷达任务地址必须是有效的 HTTP 或 HTTPS 地址")
        parsed = urlparse(stripped)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if parsed.scheme not in {"http", "https"} or not host or ".." in host or host.startswith("."):
            raise ValueError("公开搜索雷达任务地址必须是有效的 HTTP 或 HTTPS 地址")
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            raise ValueError("公开搜索雷达任务地址不能指向本机或内网")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and (
            address.is_private or address.is_loopback or address.is_link_local or address.is_reserved
        ):
            raise ValueError("公开搜索雷达任务地址不能指向本机或内网")

    @staticmethod
    def _normalize_school_name(value: str) -> str:
        normalized = value.replace(" ", "").lower()
        for source, target in (("第一", "一"), ("第二", "二"), ("第三", "三"), ("第四", "四"), ("第五", "五"), ("附属", "附")):
            normalized = normalized.replace(source, target)
        return normalized

    @staticmethod
    def _release_read(release: DataRelease, fact_count: int) -> DataReleaseRead:
        return DataReleaseRead(
            id=release.id,
            name=release.name,
            region=release.region,
            reference_year=release.reference_year,
            environment=release.environment,
            data_purpose=release.data_purpose,
            usable_for_prediction=release.usable_for_prediction,
            valid_from=release.valid_from,
            valid_until=release.valid_until,
            notes=release.notes,
            published_at=release.published_at,
            fact_count=fact_count,
        )
