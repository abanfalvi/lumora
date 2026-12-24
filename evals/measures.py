"""Lengths measured from the files, so no model has to estimate them."""

import re
import struct
from pathlib import Path


def mp4_seconds(path: Path) -> float:
    """The duration in an MP4's movie header."""
    data = path.read_bytes()
    start = data.index(b"mvhd") + 4
    if data[start] == 1:  # 64-bit times
        scale, length = struct.unpack(">IQ", data[start + 20 : start + 32])
    else:
        scale, length = struct.unpack(">II", data[start + 12 : start + 20])
    return length / scale


def caption_words(caption_md: str) -> int:
    """Words in the caption itself: not the entry's headings and notes, and not hashtags."""
    found = re.search(
        r"Caption text:(.*?)(?=\n- Media type|\Z)", caption_md, flags=re.DOTALL
    )
    text = found[1] if found else caption_md
    return sum(
        1
        for word in text.split()
        if not word.startswith("#") and any(c.isalnum() for c in word)
    )


def within(value: float, limits: list[float]) -> bool:
    return limits[0] <= value <= limits[1]
