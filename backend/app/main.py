from contextlib import asynccontextmanager
import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.api.routes.health import router as health_router
from app.api.routes.parent_feedback import router as parent_feedback_router
from app.core.config import settings
from app.core.database import engine
from app.core.migrations import upgrade_database


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(upgrade_database)
    from app.core.database import SessionLocal
    from app.services.analysis_model_service import AnalysisModelService
    async with SessionLocal() as session:
        await AnalysisModelService(session).initialize_baselines()
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin for origin in settings.allowed_origins if origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Demo-User"],
)
app.include_router(health_router, prefix="/api")
app.include_router(api_router, prefix=settings.api_prefix)
app.include_router(parent_feedback_router, prefix=settings.api_prefix)
