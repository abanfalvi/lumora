"""OpenRouter's model lists, reduced to what the model picker needs: what each model takes in and
puts out, and what it costs."""

import ssl
from concurrent.futures import ThreadPoolExecutor

import httpx

API = "https://openrouter.ai/api/v1"

# The app generates 720p video without audio. First match wins: (price key, dollars per unit, unit).
_VIDEO_PRICES = (
    ("duration_seconds_without_audio_720p", 1, "second"),
    ("duration_seconds_720p", 1, "second"),
    ("duration_seconds_without_audio", 1, "second"),
    ("duration_seconds_with_audio_720p", 1, "second"),
    ("duration_seconds", 1, "second"),
    ("duration_seconds_with_audio", 1, "second"),
    ("cents_per_video_output_second_720p", 0.01, "second"),
    ("cents_per_second_output_720p", 0.01, "second"),
    ("cents_per_second_output", 0.01, "second"),
    ("cents_per_second_output_low_720p", 0.01, "second"),
    ("video_tokens_without_audio", 1_000_000, "1M video tokens"),
    ("video_tokens", 1_000_000, "1M video tokens"),
)


def _money(dollars: float) -> str:
    if dollars == 0:
        return "free"
    return "$" + f"{dollars:.{2 if dollars >= 1 else 6}f}".rstrip("0").rstrip(".")


def _span(costs: list[float], unit: str) -> str:
    """One price, or the range across a model's tiers."""
    if unit == "token":
        costs, unit = [cost * 1_000_000 for cost in costs], "1M tokens"
    low, high = _money(min(costs)), _money(max(costs))
    text = low if low == high else f"{low}–{high}"
    return text if text == "free" else f"{text} / {unit}"


def _token_price(pricing: dict) -> dict:
    def per_million(key):
        cost = float(pricing.get(key, -1))
        return (
            _span([cost], "token") if cost >= 0 else None
        )  # -1: routers price by the model they pick

    return {"input": per_million("prompt"), "output": per_million("completion")}


def _image_price(endpoints: list[dict]) -> dict:
    def describe(side):
        costs: dict[tuple[str, str], list[float]] = {}
        for endpoint in endpoints:
            for line in endpoint["pricing"]:
                kind, _, what = line["billable"].partition("_")
                if kind == side and what != "font":
                    costs.setdefault((what, line["unit"]), []).append(line["cost_usd"])
        parts = [(what, _span(found, unit)) for (what, unit), found in costs.items()]
        if len(parts) > 1:
            return ", ".join(f"{what} {price}" for what, price in parts)
        return parts[0][1] if parts else None

    return {"input": describe("input"), "output": describe("output")}


def _video_price(model: dict) -> dict:
    skus = model.get("pricing_skus") or {}
    output = next(
        (
            f"{_money(float(skus[key]) * scale)} / {unit}"
            for key, scale, unit in _VIDEO_PRICES
            if key in skus
        ),
        None,
    )
    image_cents = skus.get("cents_per_image_input")
    given_image = f"{_money(float(image_cents) / 100)} / image" if image_cents else None
    return {"input": given_image, "output": output}


def _can_make_images(model: dict) -> bool:
    """Edits from reference images and can answer in JPEG."""
    parameters = model["supported_parameters"]
    formats = (parameters.get("output_format") or {}).get("values", ["jpeg"])
    return "input_references" in parameters and "jpeg" in formats


def _can_animate(model: dict) -> bool:
    """Takes a first frame and renders vertical 720p."""
    return (
        "first_frame" in (model.get("supported_frame_images") or [])
        and "720p" in (model.get("supported_resolutions") or [])
        and "9:16" in (model.get("supported_aspect_ratios") or [])
    )


def fetch() -> list[dict]:
    # The operating system's certificates. Antivirus that inspects HTTPS adds its root there,
    # not to the list bundled with Python.
    certificates = ssl.create_default_context()

    def get(path: str, **params) -> dict:
        response = httpx.get(
            f"{API}/{path}", params=params or None, timeout=30, verify=certificates
        )
        response.raise_for_status()
        return response.json()

    def image_price(model_id: str) -> dict | None:
        try:
            return _image_price(get(f"images/models/{model_id}/endpoints")["endpoints"])
        except (httpx.HTTPError, KeyError, ValueError):
            return None  # one missing price doesn't fail the whole list

    listed = get("models", output_modalities="all")["data"]
    image_ids = [
        model["id"] for model in get("images/models")["data"] if _can_make_images(model)
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        image_prices = dict(zip(image_ids, pool.map(image_price, image_ids)))
    video_prices = {
        model["id"]: _video_price(model)
        for model in get("videos/models")["data"]
        if _can_animate(model)
    }
    # Images and video go through their own APIs, so only the models those list count.
    media = {"image": image_prices, "video": video_prices}

    entries = []
    for model in listed:
        model_id = model["id"]
        if model_id.endswith(":batch"):  # answers hours later
            continue
        outputs = [
            output
            for output in model["architecture"]["output_modalities"]
            if output not in media or model_id in media[output]
        ]
        tokens = _token_price(model.get("pricing") or {})
        entries.append(
            {
                "id": model_id,
                "name": model["name"],
                "input": model["architecture"]["input_modalities"],
                "output": outputs,
                "parameters": model.get("supported_parameters") or [],
                "voices": model.get("supported_voices") or [],
                "price": {
                    output: media[output][model_id] if output in media else tokens
                    for output in outputs
                },
            }
        )
    return sorted(entries, key=lambda entry: entry["id"])
