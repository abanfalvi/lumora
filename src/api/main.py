import sys
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

load_dotenv()

from ..agents.engagement_community.webhook import router as meta_webhook_router  # noqa: E402
from ..jobs import store as job_store  # noqa: E402
from . import db, turns  # noqa: E402
from .calendar import router as calendar_router  # noqa: E402
from .chat import router as chat_router  # noqa: E402
from .connectors import router as connectors_router  # noqa: E402
from .jobs import router as jobs_router  # noqa: E402
from .models import router as models_router  # noqa: E402
from .skills import router as skills_router  # noqa: E402


async def _close_checkpointers() -> None:
    """The orchestrator and content-production checkpointers each hold an
    aiosqlite connection on a non-daemon thread, which would keep the server
    process alive after shutdown. Only modules that were loaded need closing."""
    if "src.orchestration.utils" in sys.modules:
        await sys.modules["src.orchestration.utils"].close_checkpointer()
    if "src.agents.content_production.utils" in sys.modules:
        await sys.modules["src.agents.content_production.utils"].close_checkpointer()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    job_store.init_db()
    job_store.release_leases(
        "api:"
    )  # turns of the last server are over, however it stopped
    db.close_unfinished_turns(turns.INTERRUPTED_MESSAGE)
    db.import_existing_influencers()
    yield
    await turns.stop_all()  # before the checkpointers they write to are closed
    await _close_checkpointers()


app = FastAPI(title="Lumora — AI Influencer Agency", lifespan=lifespan)
app.include_router(chat_router)
app.include_router(jobs_router)
app.include_router(skills_router)
app.include_router(models_router)
app.include_router(connectors_router)
app.include_router(calendar_router)
app.include_router(meta_webhook_router)


@app.get("/api/health")
def health():
    return {"ok": True}


FRONTEND_DIST = Path("frontend/dist")
if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
