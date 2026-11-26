"""Register the official recurring admissions page without changing existing tasks."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal
from app.domain.schemas import CollectionJobCreate
from app.services.data_service import DataService
from sqlalchemy import select

from app.domain.models import GovernanceRuleVersion
from app.services.model_assisted_collection import CONFIG_NAME, TASK, ModelCollectionConfig, save_config

SOURCE_NAME = '西安市教育局公开发布'
TARGETS = (
    ('西安市教育局普通高中公开资料跟踪', 'https://edu.xa.gov.cn/xxgk/wsbs/ptzxjy/1.html', 'web_list'),
    ('2026年城六区普高控制线原件', 'https://edu.xa.gov.cn/xwzx/tzgg/2077952493749297153.html', 'web_page'),
    ('2026年西安普高分学校招生计划原件', 'https://edu.xa.gov.cn/xwzx/tzgg/2077576360413937666.html', 'web_page'),
)
ACTOR = 'phase-two-deploy'


async def run():
    async with SessionLocal() as session:
        service = DataService(session)
        jobs = await service.repository.list_collection_jobs()
        sources = await service.repository.list_sources()
        source = next((row for row in sources if row.name == SOURCE_NAME and row.source_type == 'official'), None)
        if not source or not source.is_active:
            raise ValueError('已登记教育局来源未启用')
        result = []
        for name, url, collection_type in TARGETS:
            job = next((job for job in jobs if job.target_url == url and job.parser_key == TASK), None)
            created = job is None
            if created:
                job = await service.create_collection_job(CollectionJobCreate(
                    name=name, source_id=source.id, target_url=url,
                    region='西安', data_type='admission', parser_key=TASK, collection_type=collection_type,
                    interval_minutes=1440, timeout_seconds=18,
                    extraction_hint='分段表、普高正常批统招、招生计划与其他渠道分开', priority=70,
                ))
            result.append({'job_id': job.id, 'created': created, 'active': job.is_active})
        configured = await session.scalar(select(GovernanceRuleVersion.id).where(
            GovernanceRuleVersion.name == CONFIG_NAME).limit(1))
        if not configured:
            await save_config(session, ModelCollectionConfig(enabled=True), ACTOR)
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    print(json.dumps(asyncio.run(run()), ensure_ascii=False))
