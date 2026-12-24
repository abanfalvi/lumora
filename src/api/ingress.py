"""Second port that answers only inbound webhook deliveries.

Opt-in via INGRESS_ENABLED=true. Runs on INGRESS_PORT (default 8001).
Everything that is not a webhook route gets a bare 404, so a public
tunnel or port forward exposes nothing else. Modeled on Rakazo's
inbound-only ingress listener (apps/api/src/http/inbound-ingress.ts).
"""

import os

from fastapi import FastAPI, Request
from fastapi.responses import Response

from ..agents.engagement_community.webhook import router as meta_webhook_router

# Path prefixes allowed on the ingress port. Add new webhook receivers here.
INGRESS_ROUTE_PREFIXES = ("/webhooks/",)


def create_ingress_app() -> FastAPI:
    """Build the ingress FastAPI app: webhook routes only, 404 for everything else."""
    app = FastAPI(
        title="Lumora Ingress",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def inbound_only(request: Request, call_next):
        path = request.url.path
        if not any(path.startswith(prefix) for prefix in INGRESS_ROUTE_PREFIXES):
            return Response(status_code=404)
        return await call_next(request)

    app.include_router(meta_webhook_router)
    return app


def ingress_enabled() -> bool:
    return os.getenv("INGRESS_ENABLED", "").strip().lower() in ("true", "1", "yes")


def ingress_port() -> int:
    return int(os.getenv("INGRESS_PORT", "8001"))
