from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ModelFallbackMiddleware,
    ToolCallLimitMiddleware,
)
from langchain_openrouter import ChatOpenRouter

from ......memory_store import shared_memory_store
from ......models import VIDEO_CREATOR_MODEL, fallback_models
from ......tracing import prompt_link, track, versioned_prompt
from ....utils import checkpointer
from .middleware import show_render
from .state import CreatorAgentState
from .tools import VideoCreatorTools

load_dotenv()

video_creator_model = ChatOpenRouter(
    model=VIDEO_CREATOR_MODEL,
    temperature=0.3,
    max_tokens=8192,
    # frequency_penalty=0.2,
    reasoning={"effort": "high"},
    timeout=120000,
)

model_fallback = ModelFallbackMiddleware(*fallback_models("multimodal"))

SYSTEM_PROMPT, SYSTEM_PROMPT_VERSION = versioned_prompt(
    "video_creator/system", Path(__file__).parent / "SYSTEM_PROMPT.md"
)

all_tools = [
    VideoCreatorTools.write_code,
    VideoCreatorTools.edit_code,
    VideoCreatorTools.read_file,
    VideoCreatorTools.upload_media,
    VideoCreatorTools.render_video,
    VideoCreatorTools.download_file,
]

video_creator_agent = create_agent(
    model=video_creator_model,
    tools=all_tools,
    system_prompt=SYSTEM_PROMPT,
    middleware=[
        prompt_link(SYSTEM_PROMPT_VERSION),
        show_render,
        model_fallback,
        ToolCallLimitMiddleware(tool_name="render_video", run_limit=5),
        ModelCallLimitMiddleware(run_limit=30),
    ],
    name="video_creator_agent",
    state_schema=CreatorAgentState,
    checkpointer=checkpointer,
    store=shared_memory_store,
)

video_creator_agent = track(video_creator_agent)
