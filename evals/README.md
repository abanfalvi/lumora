# Offline evals

Test the content writer and the video creator before a change reaches production.

```bash
python -m evals.run writer                        # cheap tier, all 10 cases
python -m evals.run video                         # cheap tier, all 3 cases
python -m evals.run writer --tier full            # real media, only cases marked "full"
python -m evals.run writer --case walk-photo --trials 3 --name shorter-prompt
```

## The two tiers

| | cheap | full |
|---|---|---|
| Agent, judges, persona summaries | real model calls | real model calls |
| Image, video, speech, lipsync | faked | real |
| Video creator sandbox | faked: every lint, check and render passes | real E2B sandbox |
| Safety and character checks on media | faked (pass) | real |
| Handing a video to the background worker | faked | faked |

`--case` runs any case in either tier, including one not marked `full`.

`--skills-dir` runs the writer with the skills in that folder instead of its own, and `--out` chooses the
report folder. The worker uses both to try the auditor's skill drafts before saving them.

## What you get

Each run writes to `evals/results/<time>-<agent>-<tier>/`:

- `summary.md`: seconds, cost, model calls and anything below a full score, per case.
- `<case>.md`: every model and tool step in order, with start, duration, cost, tokens and arguments.
- `<case>.spans.json`: the raw span tree.
- `results.json`: seconds, cost, scores and loaded skills per run.
- `<case>/`: the throwaway persona folder, with the caption and media the run produced.

The same scores are in Opik, project `ai_influencer_evals`, where experiments can be compared.

A cheap-tier result says nothing about media quality, and `one_render_was_enough` means nothing there,
since the fake render never fails. Model judges can be lenient: check a few runs yourself.

## Isolation

A run copies a persona from `src/influencers` (`--persona` picks it) and gives it a calendar with only
the case's entry. `LUMORA_INFLUENCERS_DIR` points the agents at the copy, the memory store and
checkpointer are in memory, and the job queue is temporary. Postgres is not needed.

Cases live in `cases.json`. Editing them creates a new Opik dataset. `caption_words` and
`video_seconds` are allowed ranges, checked directly. Video length is only checked in the full tier.

## Certificate errors

`CERTIFICATE_VERIFY_FAILED` means something intercepts HTTPS, such as an antivirus web shield, and
Python does not know its certificate. Set `SSL_CERT_FILE` to a bundle holding certifi's certificates
plus that one.
