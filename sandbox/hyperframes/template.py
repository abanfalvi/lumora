"""E2B sandbox template for rendering HyperFrames videos.

Build it once with build.py, then create ready-to-render sandboxes:

    from e2b import Sandbox

    sbx = Sandbox.create("hyperframes-render")
    sbx.commands.run("hyperframes render /path/to/composition")

The sandbox ships with Node 22, FFmpeg, Chromium, fonts and the HyperFrames
CLI preinstalled, so no cold-start downloads are needed at render time.
"""

from e2b import Template

template = (
    Template()
    # Node 22.19+ is required by the HyperFrames CLI; the node:22 tags
    # currently ship 22.x latest, which satisfies that.
    .from_node_image("22-bookworm")
    # ffmpeg/ffprobe are hard requirements (hyperframes doctor fails without
    # them). Chromium is the render browser; fonts matter because headless
    # Chrome only renders text with fonts that actually exist.
    .apt_install(
        ["ffmpeg", "chromium", "fonts-liberation", "fonts-noto-color-emoji"],
        no_install_recommends=True,
    )
    .set_envs(
        {
            # Use the apt Chromium instead of the CLI downloading its own.
            "HYPERFRAMES_BROWSER_PATH": "/usr/bin/chromium",
            # Set before npm install so Puppeteer skips its Chrome download.
            "PUPPETEER_SKIP_DOWNLOAD": "true",
            # Short-lived render sandboxes should not phone home.
            "HYPERFRAMES_NO_UPDATE_CHECK": "1",
            "HYPERFRAMES_NO_TELEMETRY": "1",
        }
    )
    .npm_install("hyperframes", g=True)
    # The first CLI run downloads optional dependencies (onnxruntime-node,
    # sharp) into ~/.cache/hyperframes. Do it during the build so sandboxes
    # don't pay for it on cold start. Build steps run as root, which is also
    # the default runtime user of the node base image — if you later switch
    # the runtime user, re-run this warm-up as that user.
    .run_cmd(["hyperframes --version", "hyperframes doctor || true"])
    # Compositions animate with GSAP and may not fetch it while rendering, so it ships
    # in the image. render_video copies it into the project (GSAP_PATH there).
    .npm_install("gsap@3", g=True)
)
