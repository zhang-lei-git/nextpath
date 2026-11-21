from uuid import uuid4
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from app.domain.models import UsageEvent, GovernanceRuleVersion
from app.core.config import settings
from sqlalchemy import func, select
from fastapi import HTTPException
import asyncio
from time import perf_counter


async def measured_ocr(session, content, *, operation, recognize, owner_id=None, metadata=None):
    # An allowance rejection is not a provider request and must not consume
    # quota or appear as another potentially billed OCR invocation.
    await check_ocr_budget(session)
    started = perf_counter()
    trace_id = str(uuid4())
    info = {'trace_id':trace_id, 'input_bytes':len(content), **(metadata or {})}
    try:
        result = await asyncio.wait_for(asyncio.to_thread(recognize, content), timeout=30)
    except Exception as error:
        await record_usage(session,operation=operation,provider='aliyun-general',owner_id=owner_id,
            status='failed',metadata={**info,'duration_ms':round((perf_counter()-started)*1000),
                'billing_status':'unknown_pending_reconciliation','error_type':type(error).__name__},request_id=trace_id)
        raise
    await record_usage(session,operation=operation,provider='aliyun-general',owner_id=owner_id,
        request_id=getattr(result,'request_id',None) or trace_id,
        metadata={**info,'provider_request_id':getattr(result,'request_id',None),
            'duration_ms':round((perf_counter()-started)*1000), 'billing_status':'estimated_pending_reconciliation'})
    return result

async def check_ocr_budget(session):
    start = datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    calls = await session.scalar(select(func.count(UsageEvent.id)).where(UsageEvent.provider=='aliyun-general', UsageEvent.created_at >= start))
    if (calls or 0) >= settings.ocr_daily_call_limit:
        raise HTTPException(status_code=429, detail='今日图片识别额度已用完，可手动录入或保存资料稍后处理')

async def record_usage(session: AsyncSession, *, operation: str, provider: str, owner_id: str | None = None,
                       input_units: int = 0, output_units: int = 0, unit_type: str = "unit",
                       estimated_cost: float = 0, price_version: str | None = None, status: str = "succeeded",
                       metadata: dict | None = None, request_id: str | None = None) -> UsageEvent:
    if provider == 'aliyun-general':
        unit_type, input_units = 'image', 1
        price = getattr(settings, 'ocr_price_per_image', None)
        pricing = await session.scalar(select(GovernanceRuleVersion).where(GovernanceRuleVersion.name=='服务计价', GovernanceRuleVersion.status=='active').order_by(GovernanceRuleVersion.created_at.desc()).limit(1))
        if pricing and isinstance(pricing.rules.get('ocr_price_per_image'), (int,float)):
            price = pricing.rules['ocr_price_per_image']
            price_version = pricing.version
        if price is not None:
            estimated_cost, price_version = price, price_version or getattr(settings, 'ocr_price_version', 'configured')
    event = UsageEvent(owner_id=owner_id, operation=operation, provider=provider,
        request_id=request_id or str(uuid4()), input_units=max(0, int(input_units)), output_units=max(0, int(output_units)),
        unit_type=unit_type, estimated_cost=max(0, float(estimated_cost)), price_version=price_version,
        status=status, metadata_json=metadata or {}, created_at=datetime.now(timezone.utc))
    session.add(event)
    await session.flush()
    return event
