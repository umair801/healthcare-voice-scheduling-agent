import structlog
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from datetime import datetime

from core.config import get_settings
from core.logger import logger
from api.voice_router import router as voice_router

settings = get_settings()


# ------------------------------------------------------------------
# Startup and shutdown lifecycle
# ------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "app_starting",
        env=settings.app_env,
        port=settings.app_port,
    )

    # Verify database connectivity against the EHR-pattern schema
    try:
        from core.database import supabase, prefixed_table
        supabase.table(prefixed_table("patients")).select("id").limit(1).execute()
        supabase.table(prefixed_table("audit_log")).select("id").limit(1).execute()
        logger.info("startup_database_connected")
    except Exception as e:
        logger.error("startup_database_failed", error=str(e))

    logger.info("app_ready", base_url=settings.base_url)

    yield

    logger.info("app_shutting_down")


# ------------------------------------------------------------------
# FastAPI application
#
# NOTE (Phase 2 scope): voice_router now exposes the Twilio Voice
# webhook (/voice/incoming-call) and the Media Streams WebSocket
# (/voice/media-stream) carrying the turn-taking/barge-in state
# machine. Identity verification and appointment booking (Phase 3) are
# still wired to a stub reply callback, not the real LangGraph agent
# pipeline yet.
# ------------------------------------------------------------------

app = FastAPI(
    title="Healthcare Voice Scheduling Agent",
    description=(
        "Autonomous AI voice scheduling agent for outpatient clinics. "
        "Handles inbound and outbound calls in English and Spanish, "
        "verifies patient identity, books appointments against an "
        "EHR-pattern data layer, and escalates urgent calls to staff."
    ),
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.app_env != "production" else None,
    redoc_url="/redoc" if settings.app_env != "production" else None,
)


app.include_router(voice_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        settings.base_url,
        settings.base_url.rstrip("/"),
        settings.frontend_url,
        settings.frontend_url.rstrip("/"),
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH"],
    allow_headers=["*"],
)


@app.get("/")
async def root():
    return {
        "service": "Healthcare Voice Scheduling Agent API",
        "version": "0.1.0",
        "status": "live",
        "phase": "1 - EHR-pattern data layer",
        "timestamp": datetime.utcnow().isoformat(),
        "docs": "/docs",
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "timestamp": datetime.utcnow().isoformat(),
    }
