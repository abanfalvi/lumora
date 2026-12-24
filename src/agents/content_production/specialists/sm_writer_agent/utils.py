import threading
from pathlib import Path

from e2b import Sandbox

from .....paths import influencer_path

SANDBOX_CACHE: dict[str, Sandbox] = {}
SANDBOX_CACHE_LOCK = threading.Lock()


def kill_sandbox(sandbox_id: str) -> None:
    """Stop a sandbox. Errors are ignored, because it may already be gone. It also stops by itself at its timeout."""
    if not sandbox_id:
        return
    with SANDBOX_CACHE_LOCK:
        SANDBOX_CACHE.pop(sandbox_id, None)
    try:
        Sandbox.kill(sandbox_id)
    except Exception:  # noqa: BLE001 - nothing useful to do about a sandbox that cannot be stopped
        pass


def create_sandbox(thread_id: str) -> Sandbox:
    """Start the sandbox for one run. The caller puts its id in the agent's state as `sandboxId` and kills it afterwards."""
    sandbox = Sandbox.create(
        allow_internet_access=False,
        template="hyperframes-render",
        timeout=20 * 60,
        lifecycle={"on_timeout": "kill"},
        metadata={"video_creation_thread": thread_id},
        envs={
            "HYPERFRAMES_BROWSER_PATH": "/usr/bin/chromium",
            "PUPPETEER_SKIP_DOWNLOAD": "true",
            "HYPERFRAMES_NO_UPDATE_CHECK": "1",
            "HYPERFRAMES_NO_TELEMETRY": "1",
        },
    )
    with SANDBOX_CACHE_LOCK:
        SANDBOX_CACHE[sandbox.sandbox_id] = sandbox
    return sandbox


def get_live_sandbox(sandbox_id: str) -> Sandbox | None:
    """Connect to a sandbox and verify it still responds; None if it is gone or unreachable.

    Sandboxes auto-kill at their timeout, so a persisted id can point at a dead sandbox.
    The handle is cached on success so the subagent's tools reuse the same connection.
    """
    try:
        sandbox = Sandbox.connect(sandbox_id)
        sandbox.commands.run("true", timeout=10)
    except Exception:
        with SANDBOX_CACHE_LOCK:
            SANDBOX_CACHE.pop(sandbox_id, None)
        return None
    with SANDBOX_CACHE_LOCK:
        SANDBOX_CACHE[sandbox_id] = sandbox
    return sandbox


MEDIA_SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".mp4",
    ".webm",
    ".mov",
    ".mp3",
    ".wav",
    ".m4a",
}


def index_media_files(influencer_name: str) -> dict[str, list[Path]]:
    """Walk the influencer's folder once, mapping each media file's bare name to its path(s).

    A brief names several files, so callers build this index once per brief and look
    each name up in it, instead of walking the folder once per file.
    """
    root = influencer_path(influencer_name)
    index: dict[str, list[Path]] = {}
    if root.is_dir():
        for p in root.rglob("*"):
            if p.is_file() and p.suffix.lower() in MEDIA_SUFFIXES:
                index.setdefault(p.name, []).append(p)
    return index


def find_media_file(
    filename: str, influencer_name: str, index: dict[str, list[Path]] | None = None
) -> Path | str:
    """Find a local media file by bare filename, or return an error string.

    Only the influencer's folder is searched, so a name can never escape into
    arbitrary local paths such as .env. Shared by the parent's brief check and the
    video creator's upload_media. Pass an index from index_media_files to skip the
    folder walk; without one, the folder is walked once for this call.
    """
    if not filename or Path(filename).name != filename:
        return f"Refused: {filename!r} is not a bare filename. Pass just the file name, like sample_1.jpg."
    if Path(filename).suffix.lower() not in MEDIA_SUFFIXES:
        return f"Refused: {filename!r} is not a media file."
    if index is None:
        index = index_media_files(influencer_name)
    matches = index.get(filename, [])
    if not matches:
        return (
            f"Not found: no media file named {filename!r} in the influencer's folders."
        )
    if len(matches) > 1:
        found = ", ".join(str(p) for p in matches)
        return f"Ambiguous: {filename!r} matches several files ({found})."
    return matches[0]
