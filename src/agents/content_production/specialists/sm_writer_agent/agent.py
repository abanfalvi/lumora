# Social Media Content Writer Agent
# Aim: Design the media and text contents to post

from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import (
    ModelFallbackMiddleware,
    TodoListMiddleware,
    ToolCallLimitMiddleware,
    ToolErrorMiddleware,
)

from .....memory_store import shared_memory_store
from .....models import chat_model, fallback_models
from .....tracing import prompt_link, track, versioned_prompt
from ....send_backs import reset_send_backs
from ....turn_guard import TurnGuard
from ...utils import checkpointer
from .guardrails import (
    check_caption_consistency,
    close_review,
    consistency_check_guardrail,
    open_review,
    safe_output_guardrail,
)
from .heard_audio import drop_heard_audio
from .state import ContentCreatorState
from .tools import AgentTools, on_media_error

load_dotenv()

sm_content_writer_model = chat_model(
    "multimodal",
    temperature=0.4,
    max_tokens=4096,
    timeout=120000,
    frequency_penalty=0.3,
)

model_fallback = ModelFallbackMiddleware(*fallback_models("multimodal"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt(
    "sm_content_writer/system", Path(__file__).parent / "SYSTEM_PROMPT.md"
)

all_tools = [
    AgentTools.load_available_skills,
    AgentTools.append_content,
    AgentTools.edit_captions,
    AgentTools.load_skill_content,
    AgentTools.read_captions,
    AgentTools.read_persona_info,
    AgentTools.generate_audio,
    AgentTools.generate_image,
    AgentTools.generate_video,
    AgentTools.lipsync_video_wth_audio,
    AgentTools.edit_image,
    AgentTools.compress_context,
    AgentTools.call_video_creator_subagent,
]

sm_content_writer_agent = create_agent(
    model=sm_content_writer_model,
    tools=all_tools,
    system_prompt=SYSTEM_PROMPT,
    middleware=[
        TurnGuard(),
        prompt_link(SYSTEM_PROMPT_VERSION),
        reset_send_backs,
        open_review,
        close_review,
        safe_output_guardrail,
        consistency_check_guardrail,
        check_caption_consistency,
        drop_heard_audio,
        ToolCallLimitMiddleware(tool_name="generate_video", run_limit=2),
        ToolCallLimitMiddleware(tool_name="lipsync_video_wth_audio", run_limit=2),
        TodoListMiddleware(),
        ToolErrorMiddleware(
            on_error=on_media_error,
            tools=[
                "generate_image",
                "edit_image",
                "generate_video",
                "generate_audio",
                "lipsync_video_wth_audio",
            ],
        ),
        model_fallback,
    ],
    name="sm_content_writer_agent",
    state_schema=ContentCreatorState,
    checkpointer=checkpointer,
    store=shared_memory_store,
)

sm_content_writer_agent = track(sm_content_writer_agent)
