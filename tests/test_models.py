"""A model picked for a group is the one the running agents send to OpenRouter."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from src import model_catalog, models
from src.api.main import app


def entry(
    id,
    output="text",
    inputs=("text",),
    parameters=("tools",),
    voices=None,
    prompt="0.00000015",
):
    return {
        "id": id,
        "name": id,
        "supported_parameters": list(parameters),
        "supported_voices": voices,
        "architecture": {
            "input_modalities": list(inputs),
            "output_modalities": [output],
        },
        "pricing": {"prompt": prompt, "completion": "0.0000006"},
    }


LISTED = [
    entry("lab/writer"),
    entry("lab/writer:batch"),
    entry("lab/router", prompt="-1"),
    entry("lab/no-tools", parameters=()),
    entry("lab/omni", inputs=("text", "image", "audio", "video")),
    entry("lab/painter", output="image", inputs=("text", "image")),
    entry("lab/vector-painter", output="image", inputs=("text", "image")),
    entry(
        "lab/all-voices",
        output="speech",
        voices=list(models.get_args(models.VOICE_NAMES)),
    ),
    entry("lab/other-voices", output="speech", voices=["alloy"]),
    entry("lab/animator", output="video", inputs=("text", "image")),
    entry("lab/upscaler", output="video", inputs=("text", "image")),
]


def painter(id, formats):
    return {
        "id": id,
        "supported_parameters": {
            "input_references": {},
            "output_format": {"values": formats},
        },
    }


def animator(id, frames, skus):
    return {
        "id": id,
        "supported_frame_images": frames,
        "supported_resolutions": ["720p"],
        "supported_aspect_ratios": ["9:16"],
        "pricing_skus": skus,
    }


PAINTER_PRICING = [
    {"billable": "output_image", "unit": "image", "cost_usd": 0.01},
    {"billable": "output_image", "unit": "image", "cost_usd": 0.04, "variant": "4k"},
]


@pytest.fixture
def openrouter(monkeypatch):
    """What OpenRouter's model lists answer, replaceable per test."""
    reply = {
        "status": 200,
        "models": {"data": LISTED},
        "images/models": {
            "data": [
                painter("lab/painter", ["jpeg", "png"]),
                painter("lab/vector-painter", ["svg"]),
            ]
        },
        "images/models/lab/painter/endpoints": {
            "endpoints": [{"pricing": PAINTER_PRICING}]
        },
        "videos/models": {
            "data": [
                animator(
                    "lab/animator",
                    ["first_frame"],
                    {
                        "cents_per_video_output_second_720p": "3",
                        "cents_per_image_input": "1",
                    },
                ),
                animator("lab/upscaler", None, {}),
            ]
        },
    }
    requests = []

    def get(url, **kwargs):
        path = url.removeprefix(f"{model_catalog.API}/")
        requests.append(path)
        return httpx.Response(
            reply["status"], json=reply.get(path), request=httpx.Request("GET", url)
        )

    monkeypatch.setattr(model_catalog.httpx, "get", get)
    return SimpleNamespace(reply=reply, requests=requests)


@pytest.fixture
def client():
    return TestClient(app)


def groups(response):
    return {group["id"]: group for group in response.json()["groups"]}


def test_refresh_offers_each_group_only_models_that_can_do_its_job(client, openrouter):
    assert all(
        not group["options"] for group in groups(client.get("/api/models")).values()
    )

    refreshed = groups(client.post("/api/models/refresh"))

    assert {
        name: [option["id"] for option in group["options"]]
        for name, group in refreshed.items()
    } == {
        "reasoning": ["lab/omni", "lab/router", "lab/writer"],
        "everyday": ["lab/omni", "lab/router", "lab/writer"],
        "multimodal": ["lab/omni"],
        "image": ["lab/painter"],
        "audio": ["lab/all-voices"],
        "video": ["lab/animator"],
    }
    sent = len(openrouter.requests)
    assert client.get("/api/models").json()["fetched_at"]  # stored, not fetched again
    assert len(openrouter.requests) == sent


def test_each_model_shows_its_input_and_output_price(client, openrouter):
    refreshed = groups(client.post("/api/models/refresh"))
    prices = {
        option["id"]: option["price"]
        for group in refreshed.values()
        for option in group["options"]
    }

    assert prices["lab/writer"] == {
        "input": "$0.15 / 1M tokens",
        "output": "$0.6 / 1M tokens",
    }
    assert prices["lab/router"] == {"input": None, "output": "$0.6 / 1M tokens"}
    assert prices["lab/painter"] == {"input": None, "output": "$0.01–$0.04 / image"}
    assert prices["lab/animator"] == {
        "input": "$0.01 / image",
        "output": "$0.03 / second",
    }


def test_a_failed_refresh_keeps_the_stored_list(client, openrouter):
    client.post("/api/models/refresh")
    openrouter.reply.update(status=500)

    assert client.post("/api/models/refresh").status_code == 502
    assert [o["id"] for o in groups(client.get("/api/models"))["video"]["options"]] == [
        "lab/animator"
    ]


def test_a_selection_reaches_a_model_built_before_it(client, openrouter, monkeypatch):
    built = models.chat_model("everyday", temperature=0.3)
    untouched = models.chat_model("reasoning")
    sent = []

    def send(**params):
        sent.append((params["model"], params.get("temperature")))
        return {
            "model": params["model"],
            "choices": [
                {
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
        }

    for model in (built, untouched):
        monkeypatch.setattr(
            model, "client", SimpleNamespace(chat=SimpleNamespace(send=send))
        )
    client.post("/api/models/refresh")

    built.invoke("hi")
    assert (
        client.put("/api/models/everyday", json={"model": "lab/writer"}).status_code
        == 200
    )
    built.invoke("hi")
    untouched.invoke("hi")

    default = models.GROUPS["everyday"].default
    assert sent == [
        (default, 0.3),
        ("lab/writer", 0.3),
        (models.GROUPS["reasoning"].default, None),
    ]


def test_a_model_that_cannot_do_the_job_is_refused(client, openrouter):
    client.post("/api/models/refresh")

    refused = client.put("/api/models/multimodal", json={"model": "lab/writer"})

    assert refused.status_code == 422
    assert models.model_for("multimodal") == models.GROUPS["multimodal"].default
    assert (
        client.put("/api/models/lipsync", json={"model": "lab/animator"}).status_code
        == 404
    )


def test_a_withdrawn_choice_is_flagged(client, openrouter):
    client.post("/api/models/refresh")
    client.put("/api/models/video", json={"model": "lab/animator"})
    openrouter.reply["models"] = {
        "data": [e for e in LISTED if e["id"] != "lab/animator"]
    }

    video = groups(client.post("/api/models/refresh"))["video"]
    assert (video["model"], video["listed"]) == ("lab/animator", False)


def test_the_orchestrator_endpoint_reports_the_reasoning_group(
    client, monkeypatch, tmp_path
):
    monkeypatch.setattr(models, "DATA_DIR", tmp_path)
    # No catalog fetched yet: the id doubles as the display name.
    default = models.GROUPS["reasoning"].default
    assert client.get("/api/models/orchestrator").json() == {
        "id": default,
        "name": default,
    }


def test_the_orchestrator_endpoint_follows_the_selection(
    client, openrouter, monkeypatch, tmp_path
):
    monkeypatch.setattr(models, "DATA_DIR", tmp_path)
    client.post("/api/models/refresh")
    client.put("/api/models/reasoning", json={"model": "lab/writer"})
    assert client.get("/api/models/orchestrator").json() == {
        "id": "lab/writer",
        "name": "lab/writer",
    }
