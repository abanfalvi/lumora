import base64
import json
import os
import shlex
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TypeVar

import fal_client
from e2b import CommandExitException, Sandbox
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from ......paths import influencer_path
from ..utils import SANDBOX_CACHE, SANDBOX_CACHE_LOCK, find_media_file
from .state import CreatorAgentState

T = TypeVar("T")

GSAP_PATH = "/usr/local/lib/node_modules/gsap/dist/gsap.min.js"
"""Where the sandbox template installs GSAP."""


def _verify_e2b_connection(api_key: str) -> bool:
    e2b_api_key = os.environ.get(api_key)
    if e2b_api_key is None:
        return False
    return True


def _connect_sandbox(sandbox_id: str, *, refresh: bool = False) -> Sandbox:
    """A handle to a running sandbox, cached. `refresh` replaces the cached handle."""
    if not refresh:
        with SANDBOX_CACHE_LOCK:
            cached = SANDBOX_CACHE.get(sandbox_id)
        if cached is not None:
            return cached
    sandbox = Sandbox.connect(sandbox_id=sandbox_id)
    with SANDBOX_CACHE_LOCK:
        SANDBOX_CACHE[sandbox_id] = sandbox
    return sandbox


def _call_sandbox(
    state: CreatorAgentState, sandbox: Sandbox, op: Callable[[Sandbox], T]
) -> T:
    """Run op(sandbox). If it fails, reconnect once and retry, because the cached handle may be stale.
    A command that exits non-zero is a real result, so it is not retried."""
    try:
        return op(sandbox)
    except CommandExitException:
        raise
    except Exception:
        return op(_connect_sandbox(state["sandbox_id"], refresh=True))


def _open_sandbox(runtime: ToolRuntime[None, CreatorAgentState]) -> Sandbox | str:
    """The sandbox for this run, or an error message the tool can return to the model."""
    if not _verify_e2b_connection("E2B_API_KEY"):
        return "This tool needs the E2B API key, which is missing. Say so in your response."
    sandbox_id = runtime.state.get("sandbox_id")
    if not sandbox_id:  # a bug in the caller, not something the model can fix
        raise RuntimeError(
            "The video creator needs a sandbox_id in its state. Start one with create_sandbox."
        )
    try:
        return _connect_sandbox(sandbox_id)
    except Exception as error:
        return f"Could not connect to the sandbox: {error}. Say so in your response."


def _sandbox_reply(
    runtime: ToolRuntime[None, CreatorAgentState],
    content: str,
    pending_video: str | None = None,
    video_url: str | None = None,
) -> Command:
    """A tool's result: the text for the model and the state this step changed.

    `sandbox_id` is not written back: the caller sets it for the whole run, and a second write
    from another tool call of the same step is an InvalidUpdateError.

    Tools do not attach media to their own ToolMessage. They park it in `pending_video`,
    and the `show_render` middleware sends it as a HumanMessage after all the step's tool
    results. If two tool calls of one step each attached a video, the videos would sit
    between the results, and providers reject that.
    """
    update: dict = {
        "messages": [ToolMessage(content=content, tool_call_id=runtime.tool_call_id)],
    }
    if pending_video is not None:
        update["pending_video"] = pending_video
    if video_url is not None:
        update["video_url"] = video_url
    return Command(update=update)


def _read_render_preview(state: CreatorAgentState, sbx: Sandbox, output: str) -> bytes:
    """The render downscaled for the model to review; the full MP4 if the transcode fails.

    The sandbox ships ffmpeg. A 360px-wide, 15fps, crf-30 copy is a fraction of the
    full render's size, which keeps the base64 out of every later checkpoint small.
    """
    preview = f"{output}.preview.mp4"
    cmd = (
        f"ffmpeg -y -i {shlex.quote(output)} "
        "-vf \"scale='min(360,iw)':-2,fps=15\" "
        "-c:v libx264 -crf 30 -preset veryfast -c:a aac -b:a 48k -ac 1 "
        f"{shlex.quote(preview)}"
    )
    try:
        _call_sandbox(state, sbx, lambda s: s.commands.run(cmd, timeout=180))
        return _call_sandbox(
            state, sbx, lambda s: s.files.read(preview, format="bytes")
        )
    except Exception:
        return _call_sandbox(state, sbx, lambda s: s.files.read(output, format="bytes"))


def _error_findings(payload: dict) -> list[str]:
    """One line per distinct error. `lint` lists its findings at the top level, `check` under each
    of its sections (lint, runtime, layout and so on), and `check` repeats the lint ones."""
    sections = [
        payload,
        *(value for value in payload.values() if isinstance(value, dict)),
    ]
    lines: dict[tuple, str] = {}
    for section in sections:
        for finding in section.get("findings") or []:
            if finding.get("severity") != "error":
                continue
            code, message = finding.get("code"), str(finding.get("message"))[:300]
            where = f" (line {finding['line']})" if finding.get("line") else ""
            hint = (
                f" Fix: {str(finding['fixHint'])[:200]}"
                if finding.get("fixHint")
                else ""
            )
            lines.setdefault((code, message), f"- {code}{where}: {message}{hint}")
    return list(lines.values())


def _stage_error(stage: str, error: CommandExitException) -> str:
    """Turn a failed lint/check/render into text the model can act on.

    With --json the CLI prints one JSON object on stdout. `lint` and `check` report a list of
    findings, a failure of the command itself a code, message and hint. With neither, fall
    back to the output tail.
    """
    out = (error.stdout or "").strip()
    try:
        payload = json.loads(out)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        err = payload.get("error")
        err = err if isinstance(err, dict) else payload
        reasons = _error_findings(payload)[:8]
        reasons += [
            f"{key}: {str(err[key])[:600]}"
            for key in ("code", "message", "hint")
            if err.get(key)
        ]
        if reasons:
            return "\n".join(
                [
                    f"The {stage} step failed (exit {error.exit_code}).",
                    *reasons,
                    "Fix the composition and call render_video again.",
                ]
            )
    tail = (out or error.stderr or "")[-800:]
    return f"The {stage} step failed (exit {error.exit_code}):\n{tail}\nFix the composition and call render_video again."


class VideoCreatorTools:
    @tool
    @staticmethod
    def write_code(
        code: str, path: str, runtime: ToolRuntime[None, CreatorAgentState]
    ) -> Command | str:
        "Write a file in the isolated sandbox, such as a composition HTML file"

        sbx = _open_sandbox(runtime)
        if isinstance(sbx, str):
            return sbx
        try:
            _call_sandbox(runtime.state, sbx, lambda s: s.files.write(path, code))
            return _sandbox_reply(
                runtime,
                f"Saved {path} in the sandbox. Call render_video to render the composition, or read_file to review the file.",
            )
        except Exception as error:
            return _sandbox_reply(runtime, f"Could not write {path}: {error}")

    @tool
    @staticmethod
    def edit_code(
        path: str,
        old_code: str,
        new_code: str,
        runtime: ToolRuntime[None, CreatorAgentState],
    ) -> Command | str:
        "Edit a file in the sandbox by replacing one exact snippet"

        sbx = _open_sandbox(runtime)
        if isinstance(sbx, str):
            return sbx
        try:
            content = _call_sandbox(
                runtime.state, sbx, lambda s: s.files.read(path, format="text")
            )
        except Exception:
            entries = sbx.files.list("/home/user")
            return _sandbox_reply(
                runtime,
                f"File not found: {path}. Files in /home/user: {', '.join(entry.name for entry in entries)}",
            )
        n_matches = content.count(old_code) if old_code else 0
        if n_matches == 0:
            return f"No edit was made. This text was not found in the file: {old_code}. Read the file first."
        if n_matches > 1:
            return f"No edit was made. This text occurs more than once, so give a longer snippet that occurs once: {old_code}"
        updated_content = content.replace(old_code, new_code, 1)
        _call_sandbox(
            runtime.state, sbx, lambda s: s.files.write(path, updated_content)
        )
        return _sandbox_reply(
            runtime,
            f"Saved {path} in the sandbox. Call render_video to render the composition, or read_file to review the file.",
        )

    @tool
    @staticmethod
    def read_file(
        path: str, runtime: ToolRuntime[None, CreatorAgentState]
    ) -> Command | str:
        "Read a text file from the sandbox and return its content. Images, audio and video cannot be read."
        sbx = _open_sandbox(runtime)
        if isinstance(sbx, str):
            return sbx
        try:
            data = bytes(
                _call_sandbox(
                    runtime.state, sbx, lambda s: s.files.read(path, format="bytes")
                )
            )
        except Exception:
            entries = sbx.files.list("/home/user")
            return _sandbox_reply(
                runtime,
                f"File not found: {path}. Files in /home/user: {', '.join(entry.name for entry in entries)}",
            )
        # A media file read as text is hundreds of thousands of tokens that show the model nothing.
        try:
            content = None if b"\0" in data else data.decode("utf-8")
        except UnicodeDecodeError:
            content = None
        if content is None:
            return _sandbox_reply(
                runtime,
                f"{path} is a binary file ({len(data)} bytes), so it cannot be read as text. "
                "Reference it by its path in the composition.",
            )
        return _sandbox_reply(runtime, content)

    @tool
    @staticmethod
    def upload_media(
        filename: str, path: str, runtime: ToolRuntime[None, CreatorAgentState]
    ) -> Command | str:
        """Copy a named media file from this machine into the sandbox.

        Use the exact bare filenames from the brief (like sample_1.jpg). The full local
        path is constructed here — the search is limited to the influencer's folders,
        so you never provide or see full local paths. The brief's files were indexed
        once when this run started (media_index in state), so each upload is a lookup,
        not a folder walk; a not-found answer means something changed mid-run.
        Binary files (images, audio, video) are copied as-is; reference them from the
        composition with a path relative to the project directory.
        """
        sbx = _open_sandbox(runtime)
        if isinstance(sbx, str):
            return sbx
        influencer_name = runtime.state.get("influencer_name") or ""
        stored = runtime.state.get("media_index")
        index = (
            None
            if stored is None
            else {name: [Path(p) for p in paths] for name, paths in stored.items()}
        )
        source = find_media_file(filename, influencer_name, index)
        if isinstance(source, str):
            return _sandbox_reply(runtime, source)
        try:
            data = source.read_bytes()
            _call_sandbox(runtime.state, sbx, lambda s: s.files.write(path, data))
            return _sandbox_reply(
                runtime,
                f"Copied {filename} into the sandbox as {path} ({len(data)} bytes).",
            )
        except Exception as error:
            return _sandbox_reply(runtime, f"Could not upload {filename}: {error}")

    @tool
    @staticmethod
    def render_video(
        project_dir: str,
        output: str,
        runtime: ToolRuntime[None, CreatorAgentState],
    ) -> Command | str:
        """Validate the composition and render it to an MP4 in the sandbox.

        Runs hyperframes lint, check and render in that order and stops at the first
        failure, returning that stage's error so the composition can be fixed and the
        render retried. Rendering is deterministic, so a retry gives the same result.
        On success a downscaled preview of the video is sent to you as a HumanMessage
        right after this tool result (each new render replaces the previous preview):
        review it, and only when it is the finished version call download_file
        on `output` to upload the full-quality file.
        """
        sbx = _open_sandbox(runtime)
        if isinstance(sbx, str):
            return sbx
        stages = (
            ("setup", f"cp {GSAP_PATH} {shlex.quote(project_dir)}/gsap.min.js", 30),
            ("lint", f"hyperframes lint {shlex.quote(project_dir)} --json", 120),
            ("check", f"hyperframes check {shlex.quote(project_dir)} --json", 300),
            (
                "render",
                f"hyperframes render {shlex.quote(project_dir)} --output {shlex.quote(output)} --json",
                600,
            ),
        )
        for stage, cmd, timeout in stages:
            try:
                result = _call_sandbox(
                    runtime.state, sbx, lambda s: s.commands.run(cmd, timeout=timeout)
                )
            except CommandExitException as error:
                # A non-zero exit is a real result: hand the stage's error to the model.
                return _sandbox_reply(runtime, _stage_error(stage, error))
            except Exception as error:
                return _sandbox_reply(
                    runtime,
                    f"The {stage} step could not run: {error}. Say so in your response.",
                )
        try:
            video_b64 = base64.b64encode(
                _read_render_preview(runtime.state, sbx, output)
            ).decode("ascii")
        except Exception as error:
            return _sandbox_reply(
                runtime,
                f"Rendered, but the MP4 could not be read back from the sandbox: {error}. "
                f"Call download_file on {output} to upload it instead.",
            )
        return _sandbox_reply(
            runtime,
            "Rendered successfully. A downscaled preview of the video follows in the next message. Review it, "
            "and only when it is the finished version call download_file on "
            f"{output} to upload the full-quality file.",
            pending_video=video_b64,
        )

    @tool
    @staticmethod
    def download_file(
        path: str, runtime: ToolRuntime[None, CreatorAgentState]
    ) -> Command | str:
        """Upload a finished file from the sandbox.

        Call this only for the version you reviewed and approved; intermediate renders
        stay in the sandbox. The upload's access URL is returned in the reply.
        """
        influencer_name = runtime.state.get("influencer_name")
        if not influencer_name:
            return "This tool needs influencer_name in the state, which is missing. Say so in your response."
        today = datetime.now().strftime("%Y%m%d_%H%M%S")
        full_output_path = influencer_path(
            influencer_name, "social_contents", "videos", f"{today}.mp4"
        )
        sbx = _open_sandbox(runtime)
        if isinstance(sbx, str):
            return sbx
        try:
            file_bytes = _call_sandbox(
                runtime.state, sbx, lambda s: s.files.read(path, format="bytes")
            )
            full_output_path.parent.mkdir(parents=True, exist_ok=True)
            full_output_path.write_bytes(file_bytes)
            url = fal_client.upload_file(full_output_path)
            return _sandbox_reply(
                runtime,
                f"Uploaded {path}; the access URL is {url}.",
                video_url=url,
            )
        except Exception as error:
            return _sandbox_reply(runtime, f"Could not download {path}: {error}")
