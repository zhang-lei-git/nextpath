import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.domain.models import Base, DataFact, DataEvidence, DataRelease, DataReleaseItem
from app.domain.schemas import DataReleaseCreate
from app.services.data_service import DataService
from app.services.published_reference_data import PublishedReferenceDataService


@pytest.mark.asyncio
async def test_directory_promotion_is_descriptive_idempotent_and_cross_cohort(tmp_path,monkeypatch):
    engine=create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "directory.db"}')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory=async_sessionmaker(engine,expire_on_commit=False)
    async with factory() as session:
        evidence=DataEvidence(title='原学校库',created_by='test');session.add(evidence);await session.flush()
        source=DataFact(fact_type='school',entity_name='示例高中',field='学校档案',region='西安',reference_year=2026,
            status='approved',created_by='test',evidence_ids=[evidence.id],scope={'school_code':'001','campus':'本部'},
            value={'school_stage':'senior','district':'碑林区','ownership':'公办','short_name':'示高',
                   'historical_admission_lines':{'2026':600},'tags':['未经本次复核标签']})
        session.add(source);await session.flush()
        test_release=DataRelease(name='测试包',region='西安',reference_year=2026,environment='test',
            data_purpose='demo_or_backtest',usable_for_prediction=False,published_by='test')
        session.add(test_release);await session.flush()
        session.add(DataReleaseItem(release_id=test_release.id,fact_id=source.id));await session.commit()
        assert not (await DataService(session).consume('school','西安',2027,'示例高中')).facts
    spec=importlib.util.spec_from_file_location('publish_directory',Path(__file__).parents[1]/'scripts/publish_school_directory.py')
    script=importlib.util.module_from_spec(spec);spec.loader.exec_module(script)
    monkeypatch.setattr(script,'SessionLocal',factory)
    try:
        await script.main();await script.main()
        async with factory() as session:
            data=await DataService(session).consume('school','西安',2027,'示例高中')
            assert len(data.facts)==1
            assert data.facts[0].value['ownership']=='公办'
            assert 'historical_admission_lines' not in data.facts[0].value
            assert 'tags' not in data.facts[0].value
            assert not (await DataService(session).consume('school','西咸新区',2027,'示例高中')).facts
            search=await DataService(session).search_schools('西安',2027,'示高','senior')
            assert len(search.facts)==1
            assert await PublishedReferenceDataService(session).load_historical_bundle('西安',2027) is None
            assert await session.scalar(select(func.count()).select_from(DataRelease))==2
            release=await session.scalar(select(DataRelease).where(DataRelease.data_purpose=='school_directory'))
            assert not release.usable_for_prediction
    finally:
        await engine.dispose()
