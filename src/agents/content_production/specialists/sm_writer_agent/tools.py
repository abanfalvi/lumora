import base64
import io
import os
import time
import wave
from datetime import datetime
from typing import Literal

import fal_client
import httpx
from dotenv import load_dotenv
from langchain.agents.middleware.types import ToolCallRequest
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.messages.utils import get_buffer_string
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.types import Command
from openrouter import OpenRouter, utils
from openrouter.errors import NoResponseError, OpenRouterError
from pydantic import BaseModel, Field

from .....cancellation import raise_if_stopped
from .....media import save_jpeg
from .....models import LIPSYNC_MODEL, chat_model, model_for
from .....paths import influencer_path
from .....usage import tracked_call
from ....persona_summaries import read_persona
from ....skill_loading import SkillLoadingTools
from ...blocked import set_block
from ...content_calendar import calendar_path, find_entry, load_calendar, save_calendar
from ...utils import FileEditingTools
from .state import ContentCreatorState
from .utils import find_media_file, index_media_files

load_dotenv()


class VideoMediaFile(BaseModel):
    """One local media file the video should use."""

    filename: str = Field(
        description="Bare filename of the media file, e.g. sample_1.jpg — no paths; checked to exist before the subagent runs"
    )
    context: str = Field(
        description="What this file shows or is about, and where it should appear in the video"
    )


class VideoBrief(BaseModel):
    """Structured brief for the video creator subagent."""

    goal: str = Field(
        description="What the video is for, who it is for, and what it should communicate"
    )
    media: list[VideoMediaFile] = Field(
        description="The local media files to use, each with its context", default=[]
    )


_KEEP_RECENT_MESSAGES = 12
"""How many of the most recent messages `compress_context` always leaves untouched."""

_MIN_HISTORY_TO_COMPRESS = 6
"""Below this many older messages, compression isn't worth the summarization call."""

_compression_model = chat_model("everyday", temperature=0.2)

_COMPRESSION_PROMPT = """You are compressing the working conversation history of a social-media content writer agent, so it can keep going without losing track of what's already been decided or produced.

Read the conversation below and extract only what's needed to continue the work coherently. Structure your output with these sections, writing "None" where a section has nothing to report:

## POST BRIEF & INTENT
What post is being created and for whom (goal, angle, format).

## PERSONA DETAILS ESTABLISHED
Any persona-specific facts, traits, or phrasing already looked up or decided (from CHARACTER.md / PERSONALITY.md / BACKSTORY.md) that must not be re-derived or contradicted.

## MEDIA GENERATED SO FAR
Every image/video/audio asset created or edited: filename, what it shows, and whether it's been accepted or needs rework.

## CAPTION STATUS
The current caption draft or what's been recorded to CAPTION.md, if any.

## GUARDRAIL FEEDBACK
Any specific issue a guardrail (safety, consistency) flagged that still needs addressing, quoted or closely paraphrased.

## NEXT STEPS
What remains to finish this post.

Respond ONLY with the filled-in sections above — no preamble, no text before or after.

Conversation to compress:
{messages}"""


def _find_safe_cutoff_point(messages: list, cutoff_index: int) -> int:
    "Nudge a cutoff index so it never splits an AIMessage's tool_calls from their ToolMessage replies."
    if cutoff_index >= len(messages) or not isinstance(
        messages[cutoff_index], ToolMessage
    ):
        return cutoff_index

    tool_call_ids = set()
    idx = cutoff_index
    while idx < len(messages) and isinstance(messages[idx], ToolMessage):
        if messages[idx].tool_call_id:
            tool_call_ids.add(messages[idx].tool_call_id)
        idx += 1

    for i in range(cutoff_index - 1, -1, -1):
        msg = messages[i]
        if isinstance(msg, AIMessage) and msg.tool_calls:
            ai_call_ids = {tc.get("id") for tc in msg.tool_calls if tc.get("id")}
            if tool_call_ids & ai_call_ids:
                return i

    return idx


def _find_safe_cutoff(messages: list, keep: int) -> int:
    if len(messages) <= keep:
        return 0
    return _find_safe_cutoff_point(messages, len(messages) - keep)


def _summarize_messages(messages_to_summarize: list) -> str:
    formatted = get_buffer_string(messages_to_summarize)
    response = _compression_model.invoke(_COMPRESSION_PROMPT.format(messages=formatted))
    return (
        response.content if isinstance(response.content, str) else str(response.content)
    )


def update_calendar(
    influencer_name: str,
    aim: Literal["append", "edit"],
    content_id: str,
    to_replace: str = "",
    replace_with: str = "",
    caption_text: str = "",
    is_caption: bool = True,
    url: str = "",
) -> None:
    calendar = load_calendar(influencer_name)
    entry = find_entry(calendar, content_id)
    if is_caption:
        if aim == "edit":
            entry["caption"] = entry["caption"].replace(to_replace, replace_with)
        else:
            entry["caption"] = caption_text
    else:
        entry["asset_links"].append(url)

    save_calendar(influencer_name, calendar)


def _create_image(name: str, prompt: str, path: str, reference_urls: list[str]) -> str:
    "Make a JPEG with the image model, edited from the reference images if there are any. Saves it to `path` and returns its hosted URL."
    model = model_for("image")
    references = [
        {"type": "image_url", "image_url": {"url": url}} for url in reference_urls
    ]
    with OpenRouter(api_key=os.getenv("OPENROUTER_API_KEY", "")) as open_router:
        res = tracked_call(
            name,
            model,
            lambda: open_router.images.generate(
                model=model,
                prompt=prompt,
                input_references=references or None,
                n=1,
                aspect_ratio="1:1",
                output_format="jpeg",
                timeout_ms=90000,
                retries=utils.RetryConfig(
                    "backoff", utils.BackoffStrategy(500, 5000, 1.5, 30000), False
                ),
            ),
            prompt=prompt,
        )
    save_jpeg(base64.b64decode(res.data[0].b64_json), path)
    return fal_client.upload_file(path)


def _wait_for_video(open_router: OpenRouter, job, retries, max_attempts: int = 30):
    "Poll an OpenRouter video job every 10 seconds until it reaches a final status or `max_attempts` runs out. Returns the job as last seen."
    for _ in range(max_attempts):
        if job.status in ("completed", "failed", "cancelled", "expired"):
            break
        time.sleep(10)
        raise_if_stopped()
        job = open_router.video_generation.get_generation(
            job_id=job.id, timeout_ms=30000, retries=retries
        )
    return job


class MediaError(RuntimeError):
    """A media tool could not produce its file, for a reason the agent can act on."""


def on_media_error(exc: Exception, request: ToolCallRequest) -> str | None:
    """Hand a provider's failure back to the agent instead of ending the run. Anything else still raises."""
    if not isinstance(
        exc,
        (
            MediaError,
            OpenRouterError,
            NoResponseError,
            fal_client.FalClientError,
            httpx.HTTPError,
        ),
    ):
        return None
    return (
        f"`{request.tool_call['name']}` failed: {exc}\n"
        "Do not repeat the same call unchanged more than once. If it keeps failing, finish the post "
        "without this asset and say in your response what failed."
    )


class AgentTools:
    @tool
    @staticmethod
    def generate_image(
        prompt: str, filename: str, runtime: ToolRuntime[None, ContentCreatorState]
    ) -> Command:
        "Generate an image from a text prompt via OpenRouter and save it as '{filename}.jpg' under the influencer's social_contents/images folder. Its hosted URL is recorded on the current CALENDAR.json entry automatically. Returns the image for you to inspect and stores its hosted URL in state as img_url."
        influencer_name = runtime.state.get("influencer_name")
        full_output_path = influencer_path(influencer_name, "social_contents", "images")
        os.makedirs(full_output_path, exist_ok=True)
        today = datetime.now().strftime("%Y%m%d_%H%M%S")
        img_url = _create_image(
            "image.generate", prompt, f"{full_output_path}/{today}_{filename}.jpg", []
        )

        update_calendar(
            influencer_name,
            "append",
            runtime.state.get("content_id"),
            is_caption=False,
            url=img_url,
        )

        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content="Image has been successfully generated and saved",
                        tool_call_id=runtime.tool_call_id,
                    ),
                    HumanMessage(
                        content=[
                            {
                                "type": "text",
                                "text": f"The generated image ({full_output_path}) is the following:",
                            },
                            {
                                "type": "image",
                                "url": img_url,
                                "mime_type": "jpeg",
                            },
                        ]
                    ),
                ],
                "img_url": [img_url],
            }
        )

    @tool
    @staticmethod
    def edit_image(
        prompt: str, filename: str, runtime: ToolRuntime[None, ContentCreatorState]
    ) -> Command:
        "Edit an image per the given prompt, grounded against the influencer's most recently generated images (or, if none exist yet, her locked reference photos), and save the result as '{filename}.jpg' under the influencer's social_contents/images folder. Reference images are fetched automatically — no other tool call needed first. Its hosted URL is recorded on the current CALENDAR.json entry automatically. Returns the edited image for you to inspect and updates its hosted URL in state as img_url."
        influencer_name = runtime.state.get("influencer_name")
        prev_images_folder = influencer_path(
            influencer_name, "social_contents", "images"
        )
        image_urls = []
        os.makedirs(prev_images_folder, exist_ok=True)
        if prev_images_folder.exists():
            # Retrieve the last three images for the agent
            history_files = sorted(prev_images_folder.glob("*.jpg"))[-3:]
            [image_urls.append(fal_client.upload_file(file)) for file in history_files]

        sample_images_folder = influencer_path(influencer_name, "img")
        history_files = sorted(sample_images_folder.glob("*.jpg"))[:3]
        [image_urls.append(fal_client.upload_file(file)) for file in history_files]

        today = datetime.now().strftime("%Y%m%d_%H%M%S")

        edited_url = _create_image(
            "image.edit",
            prompt,
            f"{prev_images_folder}/{today}_{filename}.jpg",
            image_urls,
        )

        update_calendar(
            influencer_name,
            "append",
            runtime.state.get("content_id"),
            is_caption=False,
            url=edited_url,
        )

        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content="Image has been successfully edited and saved",
                        tool_call_id=runtime.tool_call_id,
                    ),
                    HumanMessage(
                        content=[
                            {
                                "type": "text",
                                "text": f"The generated image ({prev_images_folder}) is the following:",
                            },
                            {
                                "type": "image",
                                "url": edited_url,
                                "mime_type": "jpeg",
                            },
                        ]
                    ),
                ],
                "img_url": [edited_url],
            }
        )

    @tool
    @staticmethod
    def generate_video(
        prompt: str,
        filename: str,
        duration: int,
        runtime: ToolRuntime[None, ContentCreatorState],
        from_image: bool = False,
    ) -> Command:
        "Generate a short video from a text prompt via OpenRouter and save it as '{filename}.mp4' under the influencer's social_contents/videos folder. Set from_image=True to animate the most recently generated image (img_url in state) as the video's first frame instead of generating from text alone. duration is in seconds and capped at 10. Its hosted URL is recorded on the current CALENDAR.json entry automatically. Returns the video for you to inspect and stores its hosted URL in state as video_url."
        if duration <= 10:
            raise MediaError("Duration must be max 10 seconds long")
        influencer_name = runtime.state.get("influencer_name")
        full_output_path = influencer_path(influencer_name, "social_contents", "videos")
        os.makedirs(full_output_path, exist_ok=True)
        retries = utils.RetryConfig(
            "backoff", utils.BackoffStrategy(500, 5000, 1.5, 30000), False
        )
        today = datetime.now().strftime("%Y%m%d_%H%M%S")

        with OpenRouter(api_key=os.getenv("OPENROUTER_API_KEY", "")) as open_router:

            def run_video_job():
                job = open_router.video_generation.generate(
                    model=model,
                    prompt=prompt,
                    aspect_ratio="9:16",
                    resolution="720p",
                    frame_images=[
                        {
                            "image_url": {"url": runtime.state.get("img_url")[-1]},
                            "type": "image_url",
                            "frame_type": "first_frame",
                        }
                    ]
                    if from_image
                    else None,
                    duration=duration,
                    timeout_ms=60000,
                    retries=retries,
                    generate_audio=False,
                )

                return _wait_for_video(
                    open_router, job, retries
                )  # ~5 minutes before giving up

            model = model_for("video")
            job = tracked_call("video.generate", model, run_video_job, prompt=prompt)

            if job.status != "completed":
                raise MediaError(
                    f"Video generation for '{filename}' did not complete (status: {job.status}, error: {job.error})"
                )

            video_res = open_router.video_generation.get_video_content(
                job_id=job.id, timeout_ms=60000, retries=retries
            )
            video_res.read()
            video_bytes = video_res.content

            with open(f"{full_output_path}/{today}_{filename}.mp4", "wb") as f:
                f.write(video_bytes)

        video_url = fal_client.upload_file(f"{full_output_path}/{today}_{filename}.mp4")

        update_calendar(
            influencer_name,
            "append",
            runtime.state.get("content_id"),
            is_caption=False,
            url=video_url,
        )

        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content=f"Video has been successfully generated and saved to {full_output_path}/{filename}.mp4",
                        tool_call_id=runtime.tool_call_id,
                    ),
                    HumanMessage(
                        content=[
                            {
                                "type": "text",
                                "text": f"The generated video ({full_output_path}) is the following:",
                            },
                            {
                                "type": "video",
                                "url": video_url,
                                "mime_type": "video/mp4",
                            },
                        ]
                    ),
                ],
                "video_url": video_url,
            }
        )

    @tool
    @staticmethod
    def generate_audio(
        speech_input: str,
        filename: str,
        runtime: ToolRuntime[None, ContentCreatorState],
    ) -> Command:
        "Generate a speech clip for the given text using the influencer's selected voice (voice_name in state) via Gemini TTS, and save it as '{filename}.wav' under the influencer's social_contents/audio folder. Its hosted URL is recorded on the current CALENDAR.json entry automatically. Returns the audio for you to listen to and stores its hosted URL and duration in state as audio_url and audio_duration."
        influencer_name = runtime.state.get("influencer_name")
        full_output_path = influencer_path(influencer_name, "social_contents", "audio")
        os.makedirs(full_output_path, exist_ok=True)
        today = datetime.now().strftime("%Y%m%d_%H%M%S")
        with OpenRouter(
            api_key=os.getenv("OPENROUTER_API_KEY", ""),
        ) as open_router:
            model = model_for("audio")
            res = tracked_call(
                "speech.generate",
                model,
                lambda: open_router.tts.create_speech(
                    input=speech_input,
                    model=model,
                    response_format="pcm",
                    speed=1,
                    voice=runtime.state.get("voice_name"),
                ),
                prompt=speech_input,
            )
            res.read()

            wav_buffer = io.BytesIO()
            with wave.open(wav_buffer, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(24000)
                wav_file.writeframes(res.content)
            wav_bytes = wav_buffer.getvalue()
            audio_duration = len(res.content) / 2 / 24000  # 16-bit mono samples @ 24kHz

            with open(f"{full_output_path}/{today}_{filename}.wav", "wb") as f:
                f.write(wav_bytes)

            audio_b64 = base64.b64encode(wav_bytes).decode("utf-8")

        audio_url = fal_client.upload_file(f"{full_output_path}/{today}_{filename}.wav")

        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content=f"Speech has been successfully generated and saved (duration: {audio_duration:.2f}s)",
                        tool_call_id=runtime.tool_call_id,
                    ),
                    HumanMessage(
                        content=[
                            {
                                "type": "text",
                                "text": f"The generated speech ({full_output_path}) is the following:",
                            },
                            {
                                "type": "audio",
                                "base64": audio_b64,
                                "mime_type": "audio/wav",
                            },
                        ]
                    ),
                ],
                "audio_url": audio_url,
                "audio_duration": audio_duration,
            }
        )

    @tool
    @staticmethod
    def lipsync_video_wth_audio(
        filename: str, runtime: ToolRuntime[None, ContentCreatorState]
    ) -> Command:
        "Make a talking-avatar video from the most recently generated audio (audio_url in state) and the most recently generated image (img_url in state) — a generated video is never used as the input — so the person speaks the audio, and save the result as '{filename}.mp4' under the influencer's social_contents/lipsynced folder. The result is a new clip as long as the audio, not the original footage re-timed. Its hosted URL is recorded on the current CALENDAR.json entry automatically. Returns the synced video for you to inspect and stores its hosted URL in state as lipsynced."
        influencer_name = runtime.state.get("influencer_name")
        full_output_path = influencer_path(
            influencer_name, "social_contents", "lipsynced"
        )
        os.makedirs(full_output_path, exist_ok=True)
        today = datetime.now().strftime("%Y%m%d_%H%M%S")

        audio_url = runtime.state.get("audio_url")
        img_urls = runtime.state.get("img_url")
        if not audio_url:
            raise MediaError(
                "There is no audio to lip-sync to yet. Call generate_audio first."
            )
        if not img_urls:
            raise MediaError(
                "There is no image to animate yet. Call edit_image or generate_image first."
            )
        # A video as the reference is refused for realistic people, so the still is the only input.
        visual = {"type": "image_url", "image_url": {"url": img_urls[-1]}}

        retries = utils.RetryConfig(
            "backoff", utils.BackoffStrategy(500, 5000, 1.5, 30000), False
        )
        with OpenRouter(api_key=os.getenv("OPENROUTER_API_KEY", "")) as open_router:

            def run_avatar_job():
                job = open_router.video_generation.generate(
                    model=LIPSYNC_MODEL,
                    input_references=[
                        {"type": "audio_url", "audio_url": {"url": audio_url}},
                        visual,
                    ],
                    resolution="1080p",
                    timeout_ms=60000,
                    retries=retries,
                )
                return _wait_for_video(
                    open_router, job, retries, max_attempts=60
                )  # ~10 minutes: the clip is as long as the audio

            job = tracked_call("video.lipsync", LIPSYNC_MODEL, run_avatar_job)

            if job.status != "completed":
                raise MediaError(
                    f"Lipsync for '{filename}' did not complete (status: {job.status}, error: {job.error})"
                )

            video_res = open_router.video_generation.get_video_content(
                job_id=job.id, timeout_ms=60000, retries=retries
            )
            video_res.read()

        with open(f"{full_output_path}/{today}_{filename}.mp4", "wb") as f:
            f.write(video_res.content)
        lipsynced_url = fal_client.upload_file(
            f"{full_output_path}/{today}_{filename}.mp4"
        )

        update_calendar(
            influencer_name,
            "append",
            runtime.state.get("content_id"),
            is_caption=False,
            url=lipsynced_url,
        )

        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content=f"Lipsync has been successfully and saved to {full_output_path}/{filename}.mp4",
                        tool_call_id=runtime.tool_call_id,
                    ),
                    HumanMessage(
                        content=[
                            {
                                "type": "text",
                                "text": f"The generated video ({full_output_path}) is the following:",
                            },
                            {
                                "type": "video",
                                "url": lipsynced_url,
                                "mime_type": "video/mp4",
                            },
                        ]
                    ),
                ],
                "lipsynced": lipsynced_url,
            }
        )

    @tool
    @staticmethod
    def call_video_creator_subagent(
        brief: VideoBrief, runtime: ToolRuntime[None, ContentCreatorState]
    ) -> str:
        "Delegate a composed multi-scene video to the video creator subagent as a BACKGROUND JOB — use this, not generate_video, when the post needs a video assembled from existing media files (her photos, generated images, audio) across several scenes with precise timing, captions, or music, or longer than generate_video's 10-second cap. The brief carries the goal plus each media file's bare filename and its context; every filename is checked to exist before the job starts. The subagent runs in a separate worker process and can take many minutes: this call returns immediately with a job number, and when the job ends the video is safety- and character-checked, recorded on this calendar entry, and reported to the orchestrator; the entry cannot be published until then — do not poll for it and do not call this tool again for the same brief; continue with the rest of the post meanwhile. For a single short AI-generated clip from a prompt or an image, use generate_video; for a talking avatar from generated audio, use lipsync_video_wth_audio."
        influencer_name = runtime.state.get("influencer_name") or ""
        problems = []
        index = index_media_files(
            influencer_name
        )  # one folder walk for the whole brief
        for m in brief.media:
            result = find_media_file(m.filename, influencer_name, index)
            if isinstance(result, str):
                problems.append(result)
        if problems:
            return (
                "The brief references media files that could not be used:\n"
                + "\n".join(problems)
                + "\nFix the filenames and call call_video_creator_subagent again."
            )
        content_id = runtime.state.get("content_id")
        calendar = (
            load_calendar(influencer_name)
            if calendar_path(influencer_name).exists()
            else {}
        )
        if find_entry(calendar, content_id) is None:
            return (
                f"No calendar entry {content_id!r} exists, so the video could not be attached to a post. "
                "No job was started; say so in your response."
            )
        thread_id = runtime.config.get("configurable", {}).get("thread_id")
        media_lines = (
            "\n".join(f"- {m.filename}: {m.context}" for m in brief.media)
            or "- (none provided)"
        )
        prompt = (
            f"{brief.goal}\n\n"
            "Media files for this video (bare filenames — copy the ones you need into the sandbox "
            f"with upload_media; full local paths are resolved for you):\n{media_lines}"
        )
        from .....jobs.dispatch import dispatch, root_thread_id
        from .guardrails import VIDEO_PENDING

        # Not publishable until the video is in and checked. Set before the job
        # exists, so a fast job can't finish first and be re-blocked.
        set_block(
            influencer_name,
            content_id,
            VIDEO_PENDING,
            "Its video is still being produced.",
        )
        job_id = dispatch(
            "video_creator",
            payload={
                "prompt": prompt,
                "goal": brief.goal,
                "influencer_name": influencer_name,
                "parent_thread": thread_id,
                "content_id": content_id,
            },
            callback_thread=root_thread_id(thread_id),
        )
        return (
            f"Video creation started as background job #{job_id}. The video creator subagent runs in a "
            "separate worker process and can take many minutes. Do not call this tool again for the same "
            "brief and do not poll for the result — when the job finishes, its outcome is delivered to the "
            "orchestrator automatically. Continue with the rest of the post meanwhile."
        )

    @tool
    @staticmethod
    def read_captions(runtime: ToolRuntime[None, ContentCreatorState]) -> str:
        "Read the influencer's CAPTION.md file content"
        influencer_name = runtime.state.get("influencer_name")
        influencer_folder = influencer_path(influencer_name, "social_contents")
        os.makedirs(influencer_folder, exist_ok=True)
        try:
            return FileEditingTools.read_file(influencer_folder / "CAPTION.md")
        except:
            with open(influencer_folder / "CAPTION.md", "w") as f:
                f.write("")
            return FileEditingTools.read_file(influencer_folder / "CAPTION.md")

    @tool
    @staticmethod
    def append_content(
        content: str, runtime: ToolRuntime[None, ContentCreatorState]
    ) -> str:
        "Append new content to the end of the influencer's CAPTION.md file."
        influencer_name = runtime.state.get("influencer_name")
        influencer_folder = influencer_path(influencer_name, "social_contents")
        update_calendar(
            influencer_name,
            "append",
            runtime.state.get("content_id"),
            caption_text=content,
        )
        return FileEditingTools.append_filecontent(
            content, filepath=influencer_folder / "CAPTION.md"
        )

    @tool
    @staticmethod
    def edit_captions(
        to_replace: str,
        replace_with: str,
        runtime: ToolRuntime[None, ContentCreatorState],
    ) -> str:
        "Replace an exact snippet of text in the influencer's CAPTION.md file with new text"
        influencer_name = runtime.state.get("influencer_name")
        influencer_folder = influencer_path(influencer_name, "social_contents")
        update_calendar(
            influencer_name,
            "edit",
            runtime.state.get("content_id"),
            to_replace,
            replace_with,
        )
        return FileEditingTools.edit_filecontent(
            to_replace, replace_with, filepath=influencer_folder / "CAPTION.md"
        )

    @tool
    @staticmethod
    def read_persona_info(
        identity: Literal["CHARACTER", "PERSONALITY", "BACKSTORY"],
        runtime: ToolRuntime[None, ContentCreatorState],
    ) -> str:
        "Read the influencer's PERSONALITY.md, BACKSTORY.md or CHARACTER.md file content"
        influencer_name = runtime.state.get("influencer_name")

        return read_persona(runtime.store, influencer_name, identity)

    @tool
    @staticmethod
    def compress_context(runtime: ToolRuntime[None, ContentCreatorState]) -> Command:
        "Compress your own conversation history when it's grown overwhelming: too many piled-up generated images/videos/audio, several rounds of guardrail back-and-forth, or you're struggling to find the relevant detail buried earlier in the thread. Condenses everything older into a structured summary (post brief, persona details already established, media generated, caption status, open guardrail feedback, next steps) and keeps only the most recent messages intact. Call it yourself, on your own judgment — there's no fixed schedule for it. Takes no arguments."
        messages = list(runtime.state.get("messages", []))

        if len(messages) < 2:
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            content="Conversation is too short to compress.",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ]
                }
            )

        current_call, history = messages[-1], messages[:-1]

        # Replacing the history while other tool calls of this turn are pending would leave their results orphaned.
        if len(getattr(current_call, "tool_calls", None) or []) > 1:
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            content="Call compress_context on its own, with no other tool calls in the same turn. Nothing was compressed.",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ]
                }
            )

        if len(history) < _MIN_HISTORY_TO_COMPRESS:
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            content="Not enough conversation history yet to make compression worthwhile.",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ]
                }
            )

        cutoff_index = _find_safe_cutoff(history, _KEEP_RECENT_MESSAGES)
        to_summarize, preserved = history[:cutoff_index], history[cutoff_index:]

        if not to_summarize:
            return Command(
                update={
                    "messages": [
                        ToolMessage(
                            content="Nothing old enough to compress yet — recent history is already within the retained window.",
                            tool_call_id=runtime.tool_call_id,
                        )
                    ]
                }
            )

        summary = _summarize_messages(to_summarize)
        summary_message = HumanMessage(
            content=f"Here is a summary of the conversation so far, replacing the earlier messages that were compressed:\n\n{summary}",
            additional_kwargs={"lc_source": "summarization"},
        )

        return Command(
            update={
                "messages": [
                    RemoveMessage(id=REMOVE_ALL_MESSAGES),
                    summary_message,
                    *preserved,
                    current_call,
                    ToolMessage(
                        content=f"Context compressed: {len(to_summarize)} older message(s) condensed into the summary above; {len(preserved)} recent message(s) kept intact.",
                        tool_call_id=runtime.tool_call_id,
                    ),
                ]
            }
        )

    @tool
    @staticmethod
    def load_available_skills() -> list[dict] | str:
        "List the names and descriptions of the personality skills available to load"
        return SkillLoadingTools.load_skill_names(
            r"src\agents\content_production\specialists\sm_writer_agent\skills"
        )

    @tool
    @staticmethod
    def load_skill_content(skill_name: str) -> str:
        "Load the full content of a specific personality skill by name"
        return SkillLoadingTools.load_skill(
            skill_name,
            r"src\agents\content_production\specialists\sm_writer_agent\skills",
        )
