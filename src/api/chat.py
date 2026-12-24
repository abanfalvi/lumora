import asyncio
import importlib
import json
import logging
import re
from functools import partial

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..jobs import store as job_store
from . import db, turns

logger = logging.getLogger(__name__)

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
            module = await asyncio.to_thread(
                importlib.import_module, "src.orchestration.agent"
            )
            _orchestrator = await module.get_orchestrator_agent()
    return _orchestrator


# Context prepended to each user message so the orchestrator knows which
# influencer the chat is about; stripped again when history is shown.
_CONTEXT_PREFIX = re.compile(
    r"^\[(?:Active influencer|New influencer project):[^\]\n]*\]\n\n"
)


def _one_line(text: str) -> str:
    return " ".join(text.replace("[", "(").replace("]", ")").split())


def _with_context(influencer: dict, text: str) -> str:
    if influencer["slug"]:
        return f"[Active influencer: {influencer['slug']}]\n\n{text}"
    context = f"New influencer project: {_one_line(influencer['name'])} (no persona exists yet)"
    if influencer["description"]:
        context += f"; brief: {_one_line(influencer['description'])}"
    return f"[{context}]\n\n{text}"


async def apply_chat_context(
    agent, config: dict, values: dict, influencer: dict, text: str
) -> str:
    """Tell the orchestrator which influencer the chat is about, for a message
    about to be sent to it: saves her name and voice to the thread's state, for
    the tools, and returns the message with the context line, for the model."""
    if influencer["slug"]:
        persona = {"influencer_name": influencer["slug"]}
        # Only the chat that made the persona has her voice in its state; any other reads her files.
        voice = db.persona_voice(influencer["slug"])
        if voice:
            persona["voice_name"] = voice
        if any(values.get(key) != value for key, value in persona.items()):
            await agent.aupdate_state(config, persona)
    return _with_context(influencer, text)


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
    return {
        "type": "tool_call",
        "name": call.get("name", "tool"),
        "args": call.get("args") or {},
    }


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


def _transcript(messages: list) -> list[dict]:
    """The checkpointed messages as the rows the chat shows."""
    items = []
    for message in messages:
        kind = message.__class__.__name__
        if kind == "AIMessage":
            for call in getattr(message, "tool_calls", None) or []:
                items.append(_tool_call_event(call))
            content = _content_to_text(message.content)
            if content:
                items.append(
                    {"type": "message", "role": "assistant", "content": content}
                )
        elif kind == "HumanMessage":
            content = _CONTEXT_PREFIX.sub(
                "", _content_to_text(message.content), count=1
            )
            if content.startswith(("[Background job #", "[Scheduled routine #")):
                # Automated deliveries and routine firings; the orchestrator's
                # reply to them is what the user should see.
                continue
            items.append({"type": "message", "role": "user", "content": content})
    return items


def _chat_transcript(messages: list, logged: list[dict]) -> list[dict]:
    """The chat as it looked while its turns ran: logged turns are replayed from
    the log, and anything said before the log began comes from the checkpoint."""
    start = next(
        (turn["earlier"] for turn in logged if turn["earlier"] is not None), None
    )
    items = _transcript(messages if start is None else messages[:start])
    for turn in logged:
        if turn["text"]:  # a background turn has no user message
            items.append({"type": "message", "role": "user", "content": turn["text"]})
        items.extend(turn["events"])
    return items


def record_background_turn(
    thread_id: str, messages: list, message_id: str, error: str | None = None
) -> None:
    """Log a run the worker made on a chat's thread. A chat is replayed from its
    turn log, so a run that isn't logged never shows. `message_id` is the
    automated message that started the run."""
    chat = db.get_chat_by_thread(thread_id)
    if chat is None:
        return
    start = next(
        index for index, message in enumerate(messages) if message.id == message_id
    )
    run = []
    for message in messages[start + 1 :]:
        if message.__class__.__name__ == "HumanMessage":
            break  # a later turn, which has its own log
        run.append(message)
    events = [item for item in _transcript(run) if item.get("role") != "user"]
    if error:
        events.append({"type": "error", "message": error})
    db.record_background_turn(chat["id"], start, events)
    db.touch_chat(chat["id"])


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
    return FileResponse(
        path, headers={"Cache-Control": "public, max-age=31536000, immutable"}
    )


@router.delete("/influencers/{influencer_id}", status_code=204)
async def delete_influencer(influencer_id: int):
    job_store.delete_influencer_routines(
        influencer_id
    )  # first, so no new run starts a chat
    for chat in db.list_chats(influencer_id):
        await turns.stop(chat["id"])
        job_store.delete_chat_audit(chat["id"])
    db.delete_influencer(influencer_id)


# ---------- chats ----------


@router.get("/influencers/{influencer_id}/chats")
def list_chats(influencer_id: int):
    return db.list_chats(influencer_id)


@router.post("/influencers/{influencer_id}/chats", status_code=201)
def create_chat(influencer_id: int):
    if db.get_influencer(influencer_id) is None:
        raise HTTPException(404, "Influencer not found")
    chat = db.create_chat(influencer_id)
    job_store.register_audit(chat["thread_id"], chat["id"])
    return chat


@router.get("/chats/{chat_id}")
def get_chat(chat_id: int):
    chat = db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    return chat


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: int):
    await turns.stop(chat_id)
    job_store.delete_chat_audit(chat_id)
    db.delete_chat(chat_id)


@router.get("/chats/{chat_id}/messages")
async def get_messages(chat_id: int):
    chat = get_chat(chat_id)
    agent = await get_orchestrator()
    snapshot = await agent.aget_state(
        {"configurable": {"thread_id": chat["thread_id"]}}
    )
    return _chat_transcript(
        (snapshot.values or {}).get("messages", []), db.list_turns(chat_id)
    )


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
    return {
        "review": {
            "id": snapshot.interrupts[0].id,
            "influencer_name": values.get("influencer_name", ""),
            "profiles": profiles,
            "images": [
                f"/api/chats/{chat_id}/review/images/{index}?v={int(path.stat().st_mtime)}"
                for index, path in enumerate(images)
            ],
        }
    }


@router.get("/chats/{chat_id}/review/images/{index}")
async def get_review_image(chat_id: int, index: int):
    snapshot = await _pending_review(chat_id)
    images = db.sample_paths(snapshot.values.get("influencer_name")) if snapshot else []
    if not 0 <= index < len(images):
        raise HTTPException(404, "No such sample image")
    return FileResponse(images[index])


class MessageIn(BaseModel):
    content: str = Field(min_length=1)
    timezone: str | None = None  # the browser's, for tasks the orchestrator schedules


def _turn_response(events) -> StreamingResponse:
    async def frames():
        async for event in events:
            yield _sse(event)

    return StreamingResponse(
        frames(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


@router.post("/chats/{chat_id}/messages")
async def send_message(chat_id: int, body: MessageIn):
    chat = get_chat(chat_id)
    influencer = db.get_influencer(chat["influencer_id"])
    text = body.content.strip()
    if turns.running(chat_id):
        raise HTTPException(409, "This chat is still working on your previous message.")
    holder = f"api:{chat_id}"
    if not job_store.try_acquire_lease(chat["thread_id"], holder):
        raise HTTPException(
            409, "This chat is busy with a background update. Try again in a moment."
        )
    try:
        if chat["title"] == "New chat":
            db.touch_chat(chat_id, title=db.chat_title(text))
        else:
            db.touch_chat(chat_id)
        job_store.register_audit(
            chat["thread_id"], chat_id
        )  # for chats older than scheduled audits
        turn_id = db.start_turn(chat_id, text)
    except Exception:
        job_store.release_lease(chat["thread_id"], holder)
        raise

    async def events():
        config = {"configurable": {"thread_id": chat["thread_id"]}}
        try:
            agent = await get_orchestrator()
            snapshot = await agent.aget_state(config)
            values = snapshot.values or {}
            message = await apply_chat_context(agent, config, values, influencer, text)
            before = values.get("messages", [])
            seen = len(before)
            outcome: dict = {}
            linked = bool(influencer["slug"])
            db.set_turn_start(turn_id, seen)
            # Only for someone who rejoins the turn: the transcript its other events are added to.
            logged = [turn for turn in db.list_turns(chat_id) if turn["id"] != turn_id]
            history = _chat_transcript(before, logged)
            yield {
                "type": "history",
                "items": [
                    *history,
                    {"type": "message", "role": "user", "content": text},
                ],
            }

            async for mode, data in agent.astream(
                {
                    "messages": [("user", message)],
                    **({"timezone": body.timezone} if body.timezone else {}),
                },
                config=config,
                stream_mode=["values", "custom"],
            ):
                if mode == "values":
                    outcome = data
                    messages = data.get("messages", [])
                    for message in messages[seen:]:
                        for call in getattr(message, "tool_calls", None) or []:
                            yield _tool_call_event(call)
                    seen = len(messages)
                    # The persona workflow picks the influencer's folder name itself;
                    # the first time it does, tie that persona to this project. Done
                    # at once: publishing later in this turn looks up the project's
                    # channel by that name.
                    new_slug = data.get("influencer_name")
                    if new_slug and not linked:
                        linked = True
                        db.link_influencer(influencer["id"], new_slug)
                        yield {"type": "influencer_linked", "slug": new_slug}
                elif mode == "custom" and isinstance(data, dict) and data.get("step"):
                    yield {
                        "type": "step",
                        "name": str(data["step"]).removeprefix("call_"),
                    }

            if not outcome:
                raise RuntimeError(
                    "The orchestrator finished without returning a response."
                )
            reply = _content_to_text(outcome["messages"][-1].content).strip()
            yield {
                "type": "message",
                "role": "assistant",
                "content": reply
                or "(no text reply — see the steps above for what ran)",
            }
        except Exception as exc:
            logger.exception("Turn %s of chat %s failed", turn_id, chat_id)
            yield {
                "type": "error",
                "message": f"Something went wrong talking to the orchestrator: {exc}",
            }
        finally:
            db.touch_chat(chat_id)
            job_store.release_lease(chat["thread_id"], holder)
        yield {"type": "done"}

    try:
        turn = turns.start(
            chat_id, events(), record=partial(db.record_turn_event, turn_id)
        )
    except Exception:
        job_store.release_lease(chat["thread_id"], holder)
        raise
    # The sender already shows the transcript.
    return _turn_response(
        event async for event in turn.follow() if event["type"] != "history"
    )


@router.get("/chats/{chat_id}/stream")
async def rejoin_turn(chat_id: int):
    """The running turn's transcript and then its events from the start, or 204 when nothing is running."""
    turn = turns.running(chat_id)
    return Response(status_code=204) if turn is None else _turn_response(turn.follow())


@router.post("/chats/{chat_id}/stop", status_code=204)
async def stop_turn(chat_id: int):
    await turns.stop(chat_id)
