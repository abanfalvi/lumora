"""The provider registry — the one place a new connector gets added."""

from __future__ import annotations

from .base import SchedulingProvider
from .buffer import BufferProvider

PROVIDERS: dict[str, type[SchedulingProvider]] = {
    "buffer": BufferProvider,
}


def get_provider(name: str) -> SchedulingProvider:
    try:
        return PROVIDERS[name]()
    except KeyError:
        raise KeyError(
            f"Unknown provider: {name!r}. Known: {sorted(PROVIDERS)}"
        ) from None


def list_providers() -> list[SchedulingProvider]:
    return [cls() for cls in PROVIDERS.values()]
