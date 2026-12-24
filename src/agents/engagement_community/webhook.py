"""Receive Instagram/Threads comment & mention events from Meta and queue them.

Transport only: the subscription handshake, signature verification, and payload
parsing live here. What an event means (dedup, queueing) is in intake.py;
processing happens in the background worker (src/jobs/tasks.py).
"""

import hashlib
import hmac
import json
import logging
import os

from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse

from . import intake

load_dotenv()

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks/meta", tags=["webhooks"])


def _verify_signature(raw_body: bytes, signature_header: str | None) -> bool:
    "Verify the request actually came from Meta, using the app secret to check X-Hub-Signature-256."
    app_secret = os.getenv("META_APP_SECRET")
    if (
        not app_secret
        or not signature_header
        or not signature_header.startswith("sha256=")
    ):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected, provided)


@router.get("")
def verify_webhook(request: Request):
    "Meta's one-time subscription handshake: echo back hub.challenge if hub.verify_token matches."
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    verify_token = os.getenv("META_WEBHOOK_VERIFY_TOKEN") or ""
    if mode == "subscribe" and token and hmac.compare_digest(token, verify_token):
        return PlainTextResponse(challenge or "")
    raise HTTPException(status_code=403, detail="Verification failed")


@router.post("")
async def receive_webhook(request: Request):
    "Verify a Meta notification and queue each change for the engagement agent."
    raw_body = await request.body()
    if not _verify_signature(raw_body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=401, detail="Invalid signature")

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Malformed JSON")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Malformed payload")

    platform = "threads" if payload.get("object") == "threads" else "instagram"
    try:
        for entry in payload.get("entry", []):
            influencer_name = intake.resolve_influencer_name(entry.get("id", ""))
            if not influencer_name:
                continue
            for change in entry.get("changes", []):
                intake.enqueue(influencer_name, platform, change)
    except Exception:
        # A 200 here would lose the event: Meta only redelivers on a failure.
        logger.exception("Could not queue a Meta webhook event")
        raise HTTPException(status_code=500, detail="Could not queue event")

    # Meta expects a fast 200 ack; the queued jobs do the actual work.
    return Response(status_code=200)
