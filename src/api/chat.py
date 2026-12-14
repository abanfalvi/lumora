import asyncio
import importlib
import json
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import db

router = APIRouter(prefix="/api")

_orchestrator = None
_orchestrator_lock = asyncio.Lock()


async def get_orchestrator():
    """Build the orchestrator once, on first use. Importing it connects to
    Postgres and configures Opik, both blocking, so the import runs in a
    worker thread instead of stalling the event loop."""
    global _orchestrator
    async with _orchestrator_lock:
        if _orchestrator is None:
            module = await asyncio.to_thread(importlib.import_module, "src.orchestration.agent")
            _orchestrator = await module.get_orchestrator_agent()
    return _orchestrator


# Context prepended to each user message so the orchestrator knows which
# influencer the chat is about; stripped again when history is shown.
_CONTEXT_PREFIX = re.compile(r"^\[(?:Active influencer|New influencer project):[^\]\n]*\]\n\n")


def _one_line(text: str) -> str:
    return " ".join(text.replace("[", "(").replace("]", ")").split())


def _with_context(influencer: dict, text: str) -> str:
    if influencer["slug"]:
        return f"[Active influencer: {influencer['slug']}]\n\n{text}"
    context = f"New influencer project: {_one_line(influencer['name'])} (no persona exists yet)"
    if influencer["description"]:
        context += f"; brief: {_one_line(influencer['description'])}"
    return f"[{context}]\n\n{text}"


def _content_to_text(content) -> str:
    """Reasoning models return content as typed blocks; only the "text"
    blocks are the answer."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    parts.append(part.get("text", ""))
            else:
                parts.append(str(part))
        return "\n".join(p for p in parts if p)
    return str(content) if content else ""


def _tool_call_event(call: dict) -> dict:
    return {"type": "tool_call", "name": call.get("name", "tool"), "args": call.get("args") or {}}


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


# ---------- influencers ----------

class InfluencerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=2000)


@router.get("/influencers")
def list_influencers():
    return db.list_influencers()


@router.post("/influencers", status_code=201)
def create_influencer(body: InfluencerIn):
    return db.create_influencer(body.name.strip(), body.description.strip())


@router.get("/influencers/{influencer_id}")
def get_influencer(influencer_id: int):
    influencer = db.get_influencer(influencer_id)
    if influencer is None:
        raise HTTPException(404, "Influencer not found")
    return influencer


@router.get("/influencers/{influencer_id}/avatar")
def get_avatar(influencer_id: int):
    path = db.avatar_path(get_influencer(influencer_id)["slug"])
    if path is None:
        raise HTTPException(404, "No sample image yet")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.delete("/influencers/{influencer_id}", status_code=204)
def delete_influencer(influencer_id: int):
    db.delete_influencer(influencer_id)


# ---------- chats ----------

@router.get("/influencers/{influencer_id}/chats")
def list_chats(influencer_id: int):
    return db.list_chats(influencer_id)


@router.post("/influencers/{influencer_id}/chats", status_code=201)
def create_chat(influencer_id: int):
    if db.get_influencer(influencer_id) is None:
        raise HTTPException(404, "Influencer not found")
    return db.create_chat(influencer_id)


@router.get("/chats/{chat_id}")
def get_chat(chat_id: int):
    chat = db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    return chat


@router.delete("/chats/{chat_id}", status_code=204)
def delete_chat(chat_id: int):
    db.delete_chat(chat_id)


@router.get("/chats/{chat_id}/messages")
async def get_messages(chat_id: int):
    chat = get_chat(chat_id)
    agent = await get_orchestrator()
    snapshot = await agent.aget_state({"configurable": {"thread_id": chat["thread_id"]}})
    items = []
    for message in (snapshot.values or {}).get("messages", []):
        kind = message.__class__.__name__
        if kind == "AIMessage":
            for call in getattr(message, "tool_calls", None) or []:
                items.append(_tool_call_event(call))
            content = _content_to_text(message.content)
            if content:
                items.append({"type": "message", "role": "assistant", "content": content})
        elif kind == "HumanMessage":
            content = _CONTEXT_PREFIX.sub("", _content_to_text(message.content), count=1)
            items.append({"type": "message", "role": "user", "content": content})
    return items


# ---------- human review of a new persona ----------

def _paused_persona_workflow(thread_id: str):
    """The persona workflow's state for this chat, or None when nothing waits for review."""
    from ..agents.persona_identity.persona_workflow import persona_gen_workflow
    from ..orchestration.tools import persona_workflow_config

    snapshot = persona_gen_workflow.get_state(persona_workflow_config(thread_id))
    return snapshot if snapshot.interrupts else None


async def _pending_review(chat_id: int):
    chat = get_chat(chat_id)
    # Built first, so two requests never import the agent modules at the same time.
    await get_orchestrator()
    return await asyncio.to_thread(_paused_persona_workflow, chat["thread_id"])


@router.get("/chats/{chat_id}/review")
async def get_review(chat_id: int):
    snapshot = await _pending_review(chat_id)
    if snapshot is None:
        return {"review": None}
    values = snapshot.values
    summaries = values.get("profile_summaries") or {}
    approved = values.get("approved_profiles") or []
    profiles = []
    for key in ("CHARACTER", "PERSONALITY", "BACKSTORY"):
        fields = summaries.get(key) or {}
        if isinstance(fields, str):  # a summary that came from the cache is JSON text
            fields = json.loads(fields)
        profiles.append({"key": key, "approved": key in approved, "fields": fields})
    images = db.sample_paths(values.get("influencer_name"))
    return {"review": {
        "id": snapshot.interrupts[0].id,
        "influencer_name": values.get("influencer_name", ""),
        "profiles": profiles,
        "images": [
            f"/api/chats/{chat_id}/review/images/{index}?v={int(path.stat().st_mtime)}"
            for index, path in enumerate(images)
        ],
    }}


@router.get("/chats/{chat_id}/review/images/{index}")
async def get_review_image(chat_id: int, index: int):
    snapshot = await _pending_review(chat_id)
    images = db.sample_paths(snapshot.values.get("influencer_name")) if snapshot else []
    if not 0 <= index < len(images):
        raise HTTPException(404, "No such sample image")
    return FileResponse(images[index])


class MessageIn(BaseModel):
    content: str = Field(min_length=1)


@router.post("/chats/{chat_id}/messages")
async def send_message(chat_id: int, body: MessageIn):
    chat = get_chat(chat_id)
    influencer = db.get_influencer(chat["influencer_id"])
    text = body.content.strip()
    if chat["title"] == "New chat":
        db.touch_chat(chat_id, title=text[:60] + ("…" if len(text) > 60 else ""))
    else:
        db.touch_chat(chat_id)

    async def events():
        config = {"configurable": {"thread_id": chat["thread_id"]}}
        try:
            agent = await get_orchestrator()
            snapshot = await agent.aget_state(config)
            values = snapshot.values or {}
            if influencer["slug"] and values.get("influencer_name") != influencer["slug"]:
                await agent.aupdate_state(config, {"influencer_name": influencer["slug"]})
            seen = len(values.get("messages", []))
            outcome: dict = {}

            async for mode, data in agent.astream(
                {"messages": [("user", _with_context(influencer, text))]},
                config=config,
                stream_mode=["values", "custom"],
            ):
                if mode == "values":
                    outcome = data
                    messages = data.get("messages", [])
                    for message in messages[seen:]:
                        for call in getattr(message, "tool_calls", None) or []:
                            yield _sse(_tool_call_event(call))
                    seen = len(messages)
                elif mode == "custom" and isinstance(data, dict) and data.get("step"):
                    yield _sse({"type": "step", "name": str(data["step"]).removeprefix("call_")})

            if not outcome:
                raise RuntimeError("The orchestrator finished without returning a response.")
            reply = _content_to_text(outcome["messages"][-1].content).strip()
            yield _sse({
                "type": "message",
                "role": "assistant",
                "content": reply or "(no text reply — see the steps above for what ran)",
            })

            # The persona workflow picks the influencer's folder name itself;
            # the first time it does, tie that persona to this project.
            new_slug = outcome.get("influencer_name")
            if new_slug and not influencer["slug"]:
                db.link_influencer(influencer["id"], new_slug)
                yield _sse({"type": "influencer_linked", "slug": new_slug})
        except Exception as exc:
            yield _sse({"type": "error", "message": f"Something went wrong talking to the orchestrator: {exc}"})
        finally:
            db.touch_chat(chat_id)
        yield _sse({"type": "done"})

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
