"""What a Meta webhook event means: which influencer it belongs to, its identity
for dedup, and queueing it as a durable background job.

The HTTP layer (webhook.py) only verifies and parses; processing happens in the
worker (src/jobs/tasks.py), so nothing here imports the agent.
"""

import hashlib
import json
import os

from ...jobs import dispatch, store


def resolve_influencer_name(account_id: str) -> str | None:
    """Reverse-lookup which influencer an Instagram/Threads account id belongs to,
    by scanning env vars for a matching *_INSTAGRAM_USER_ID / *_THREADS_USER_ID."""
    for key, value in os.environ.items():
        if value != account_id:
            continue
        if key.endswith("_INSTAGRAM_USER_ID"):
            return key.removesuffix("_INSTAGRAM_USER_ID").lower()
        if key.endswith("_THREADS_USER_ID"):
            return key.removesuffix("_THREADS_USER_ID").lower()
    return None


def event_key(platform: str, change: dict) -> str:
    """A stable identity for one change event: Meta's own id when the payload
    carries one, otherwise a hash of the payload. A redelivery keeps the same key."""
    value = change.get("value") or {}
    native_id = value.get("id") or change.get("id")
    if native_id:
        return f"{platform}:{native_id}"
    digest = hashlib.sha256(json.dumps(change, sort_keys=True).encode()).hexdigest()[
        :16
    ]
    return f"{platform}:hash:{digest}"


def _is_own(influencer_name: str, change: dict) -> bool:
    """Whether the influencer's own account wrote this, as it does when the agent replies.
    Instagram marks such a comment with the account id or with self_ig_scoped_id."""
    author = (change.get("value") or {}).get("from") or {}
    return (
        "self_ig_scoped_id" in author
        or resolve_influencer_name(author.get("id", "")) == influencer_name
    )


def enqueue(influencer_name: str, platform: str, change: dict) -> bool:
    """Claim the event and queue it for the engagement agent.

    Returns False when there is nothing to do: the influencer wrote it, or the event
    was already claimed (a redelivery of something queued or processed before). The
    caller can still ack the provider. Raises when queueing fails, so the caller can fail the
    webhook and make the provider redeliver.
    """
    if _is_own(influencer_name, change):
        return False  # answering it would start a reply loop
    key = event_key(platform, change)
    if not store.claim_event(key, platform, influencer_name):
        return False
    thread_id = f"webhook:{influencer_name}:{change.get('field')}:{key}"
    payload = {
        "influencer_name": influencer_name,
        "platform": platform,
        "field": change.get("field"),
        "change": change,
        "event_key": key,
        "thread_id": thread_id,
    }
    try:
        dispatch.dispatch("engagement_event", payload, callback_thread=thread_id)
    except Exception:
        # The claim without a job would make the redelivery look like a duplicate.
        store.release_event(key)
        raise
    return True
