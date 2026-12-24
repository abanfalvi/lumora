"""Saving generated media."""

import io
from pathlib import Path

from PIL import Image


def save_jpeg(data: bytes, path: str | Path) -> None:
    """Write an image as a real JPEG. Image models can ignore the requested format, and a file
    whose contents don't match its `.jpg` name is rejected when it is sent back as a reference."""
    with Image.open(io.BytesIO(data)) as image:
        if image.format == "JPEG":
            Path(path).write_bytes(data)  # kept as it is, not compressed again
        else:
            image.convert("RGB").save(path, "JPEG", quality=95)
