import struct
from types import SimpleNamespace

import httpx
import pytest
from openrouter.errors import OpenRouterDefaultError

from evals.measures import caption_words, mp4_seconds
from src.agents.content_production.specialists.sm_writer_agent import guardrails, tools
from src.agents.content_production.specialists.sm_writer_agent.tools import (
    MediaError,
    on_media_error,
)


def test_a_talking_video_made_from_a_still_is_checked_as_a_video():
    state = {"img_url": ["still.jpg"], "lipsynced": "talk.mp4"}

    assert guardrails._new_media(state) == ("video", "talk.mp4")
    assert guardrails._new_media({"img_url": ["still.jpg"]}) == ("image", ["still.jpg"])


def test_caption_words_counts_only_the_caption():
    entry = "## 2026-01-01 — walk\n- Caption text: Out early — again. #film #walk\n- Media type: image\n"

    assert caption_words(entry) == 3


def test_mp4_seconds_reads_the_movie_header(tmp_path):
    header = b"mvhd" + bytes(4) + bytes(8) + struct.pack(">II", 1000, 7760)
    (tmp_path / "a.mp4").write_bytes(header)

    assert mp4_seconds(tmp_path / "a.mp4") == 7.76


def test_provider_errors_go_back_to_the_agent_and_bugs_still_raise():
    request = SimpleNamespace(tool_call={"name": "lipsync_video_wth_audio"})
    refused = OpenRouterDefaultError(
        "identity verification required", httpx.Response(422)
    )

    assert "identity verification" in on_media_error(refused, request)
    assert on_media_error(MediaError("job failed"), request)
    assert on_media_error(KeyError("influencer_name"), request) is None


def test_lipsync_animates_the_latest_image_even_when_a_video_exists(
    monkeypatch, tmp_path
):
    sent = {}

    def capture(name, model, call, prompt=None):
        return call()

    class Client:
        def __init__(self, **_):
            self.video_generation = self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def generate(self, **kwargs):
            sent.update(kwargs)
            return SimpleNamespace(status="failed", error="stop here")

    monkeypatch.setenv("LUMORA_INFLUENCERS_DIR", str(tmp_path))
    monkeypatch.setattr(tools, "OpenRouter", Client)
    monkeypatch.setattr(tools, "tracked_call", capture)
    runtime = SimpleNamespace(
        state={
            "influencer_name": "zoe",
            "audio_url": "voice.wav",
            "video_url": "clip.mp4",
            "img_url": ["old.jpg", "new.jpg"],
        }
    )

    with pytest.raises(MediaError):
        tools.AgentTools.lipsync_video_wth_audio.func("talk", runtime)

    assert sent["input_references"][1] == {
        "type": "image_url",
        "image_url": {"url": "new.jpg"},
    }
