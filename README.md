# AI Influencer Agency - Lumora

A multi-agent system that designs, launches and runs the content operation for AI-generated influencer
personas. Each influencer has a fixed character, personality, backstory and voice, and every post has
to stay consistent with them. You talk to one conversational **Orchestrator**, and it hands the work to
departments of specialist agents.

Built on [LangGraph](https://github.com/langchain-ai/langgraph) / [LangChain](https://github.com/langchain-ai/langchain).
Models are served through [OpenRouter](https://openrouter.ai/) and traced in
[Opik](https://www.comet.com/site/products/opik/).

> **Status: under active development.** This describes how the system is designed to work today.
> Prompts, agent boundaries and guardrails are still changing, and the Monetization department is
> planned but not wired up.

## Setup

Requires [uv](https://docs.astral.sh/uv/), Docker (for Postgres) and a `.env` file with your API keys.

The project runs its own Postgres server on host port 5433. `.env` needs these, with the same password in both places:

```
POSTGRES_USER=postgres
POSTGRES_PASSWORD=<password>
POSTGRES_DB=ai_influencer
POSTGRES_URI=postgresql://postgres:<password>@127.0.0.1:5433/ai_influencer?sslmode=disable
```

```
uv sync                      # create .venv from uv.lock (includes pytest)
docker compose up -d         # start Postgres
uv run lumora                # start the web app (see below)
uv run pytest                # run the tests
```

Add `--group notebook` to `uv sync` for Jupyter support. Use `uv add <package>` to add a dependency.

### Web app (Lumora)

A FastAPI backend ([src/api/](src/api/)) and a React frontend ([frontend/](frontend/)). Needs Node 20+. Each influencer is a project with its own chats. Every chat is its own
orchestrator thread, and the influencer's first sample image is used as its avatar. **Context** opens
the skills page, where you can add, edit or delete each specialist's skills, or have an agent draft one.

```
# development: two terminals, open http://localhost:5173
uv run uvicorn src.api.main:app --reload   # API on :8000 (run from the project root)
cd frontend && npm install && npm run dev  # Vite proxies /api to :8000
# for OAuth connections in development, add FRONTEND_URL=http://localhost:5173 to .env (see below)

# single server: build the frontend once, then one command serves everything on :8000
cd frontend && npm run build
uv run lumora                              # --port, --host, --reload are optional
```

**Ingress port (optional).** Set `INGRESS_ENABLED=true` in `.env` to start a second port
(`INGRESS_PORT`, default `8001`) that answers only inbound webhook routes (`/webhooks/...`) and
returns 404 for everything else. Point a public tunnel or port forward at that port to receive
webhooks (Meta, and future receivers) without exposing the app, sign-in, or API. Webhooks also
stay reachable on the main port. Off by default.

Creating an influencer in the web app only makes a project (a working name and an optional brief). The
persona is designed in a chat, and the project is linked to the persona folder that the Character Design
agent creates. Persona folders that already exist show up as projects automatically.

### Background jobs and scheduled routines

`uv run lumora` also starts a **background worker** (a separate process, a Huey consumer with its queue
in `checkpoints/queue.db`). Long work runs there instead of inside a chat turn:

- **Video creation** — when the SM Content Writer delegates a multi-scene video, the whole video creator
  subagent run becomes a background job. The tool returns immediately with a job number; when the job
  finishes, the result is delivered to the orchestrator, who relays it or hands it back to Content
  Production. Job state lives in `checkpoints/jobs.db` and is visible at `GET /api/jobs`.
- **Scheduled tasks** — the **Scheduled** tab creates instructions that run daily, weekly or monthly in your
  browser's time zone. You can also ask the orchestrator in a chat to schedule, change, pause or delete them. Every run gets a new chat under the task's influencer, so no run sees an earlier one. The sidebar lists each task's latest run; click a task in the Scheduled tab to see all of them. Deleting a chat leaves its task alone.
  A reconciler in the worker sweeps every minute; runs missed while the worker was down fire once when it
  comes back. The same actions are at `/api/routines`: `GET`, `POST`, `PUT /{id}` (edit), `PATCH /{id}` (pause or resume),
  `GET /{id}/runs`, `POST /{id}/run` and `DELETE /{id}`.

Run the worker on its own with `uv run lumora-worker` (or `uv run lumora --no-worker` to run only the
app). The worker must be running for jobs and routines to execute; jobs queued while it is down run
when it starts again. All state — app database, checkpoints, job database, queue — lives in
`checkpoints/`, so backing up or moving the install means copying that folder (plus `src/influencers/`).

## How it works

```
                    ┌────────────────┐
      you  ───────► │  Orchestrator  │  routes, never does the work itself
                    └───────┬────────┘
        ┌───────────────────┼─────────────────────────┐
        ▼                   ▼                         ▼
 Persona & Identity   Content Production    Engagement & Community
 (workflow graph)     (manager + 2 agents)   (insights agent)
 ├─ Character Design  ├─ Content Strategist   ▲
 ├─ Personality       └─ SM Content Writer    │ Meta webhook (comments, mentions)
 ├─ Backstory              │                  │ runs without the orchestrator
 └─ human review           └─► Buffer         │
                                              │
        content specialists' runs ──► Auditor (scheduled) ──► lessons
```

Four ideas run through the design:

1. **The persona files are the source of truth.** `CHARACTER.md`, `PERSONALITY.md` and `BACKSTORY.md`
   are written once, with a human approving them. Every later agent reads them, and the content
   guardrails check generated images and captions against them.
2. **Managers route, specialists work.** The orchestrator and the department managers don't create
   anything. They decide who acts next, hand over a concrete instruction, and report back what the
   specialist actually did. Some agents' tools are restricted by step, so an agent can only call what
   the current phase allows.
3. **Humans approve identity, machines police the output.** A person signs off on a new persona.
   Individual posts are not reviewed by a person. Automated reviewers check them before anything is published.
4. **Runs are reviewed.** A scheduled auditor mines the content specialists' traces for lessons and
   saves them.

### The Orchestrator

The orchestrator is the only agent the user talks to. It routes each request to one department:

- creating a new influencer goes to **Persona & Identity**
- planning, writing or posting content goes to **Content Production**
- "how are the posts doing?" goes to **Engagement & Community**

Its state holds **one active influencer** at a time. Content and engagement requests are refused until
one exists, and starting a new persona replaces the active one, so it asks before overwriting. It can
also read the persona files directly to answer questions about who the influencer is. During review
it points the user to the review panel and passes their verdict back. It does not approve anything
itself or invent feedback.

### Persona & Identity: creating an influencer

A LangGraph workflow ([persona_workflow.py](src/agents/persona_identity/persona_workflow.py)) rather than a free-form agent.

```
Character Design ─┬─► Personality ─┐
                  ├─► Backstory  ──┼─► human review ── approve ─► done
                  └─► sample images│        │
                                   │        └ reject ─► re-run only the rejected specialists ─► review again
```

1. **Character Design** goes first, because it decides who the person is. It creates the influencer
   folder and name, then writes `CHARACTER.md`: a detailed visual identity (face, hair, body,
   signature style, distinguishing marks), with measurements and comparisons rather than loose adjectives, plus
   "consistency anchors" and exclusions. It checks the existing roster so a new influencer doesn't resemble an old one.
2. **Personality** and **Backstory** then run in parallel on top of the character. Personality writes
   `PERSONALITY.md` (values, communication style, tone) and picks the voice used for audio. Backstory
   writes `BACKSTORY.md` (life timeline, relationships, interests, anecdotes, and what is deliberately
   left open for later reveal).
3. In parallel, four **sample images** are generated from the character description, with the same
   look in different settings, clothes and poses.
4. **Human review.** The workflow pauses (a LangGraph interrupt) and the chat shows a review panel
   with one tab per profile, filled from the profile summaries, plus the sample images. You approve or
   reject each profile (a rejection needs feedback) and submit them together. If everything is approved,
   the persona is finalized. Otherwise only the rejected specialists rerun, each with its own feedback,
   and you review again; a rejected character is redone before the other two. Feedback typed into the
   chat without naming a profile is assigned by a small router model.

### Content Production: planning and posting

A **manager** coordinates two specialists and does the publishing itself.

- **Content Strategist** owns the plan: `CALENDAR.json` (dated entries with idea, content type,
  platforms, status, caption and asset links), the influencer's "journey" for the coming days, which posts
  follow, and a written content strategy.
- **Social Media Content Writer** produces *one* calendar entry at a time. It has tools for image
  generation and editing, image-to-video, speech, lip-sync and captions. It works against the persona
  files, so the face and voice stay the same across posts. It can compress its own context when it grows long.
- **Guardrails** run on the writer's output before it is accepted. If one fails, the writer is sent back to fix it, at
  most three times per check. If it still fails, or a check's judge model is unavailable, the calendar entry is
  `BLOCKED`: the manager's tools refuse to publish its media or caption or to mark it posted, until that check passes:
  - a **safety check** for NSFW or harmful content and for advice, answered by a decision model
    (`heygen/heygen-decision-1-turbo`) as a probability, with no explanation
  - a **character-consistency check** that compares generated media with the reference character on
    face, skin tone, hair, build and distinguishing marks. Outfit, pose and lighting are allowed to vary.
  - a **caption check** against the personality: voice and tone, factual claims, values
- The **manager** then publishes through the influencer's connected scheduling provider (Buffer
  today — see [Publishing connections](#publishing-connections)), using the public asset URLs the writer
  recorded. It marks the entry `POSTED` only after it has been produced *and* published.

The manager does only what the instruction asks. A status question is answered from the calendar. A
planning request goes to the strategist and stops. Only an explicit "produce" instruction starts
production and publishing. Only one production request is ever in flight, and any email
addresses in Buffer account data are redacted before the model sees them.

### Publishing connections

Publishing goes through **connectors** ([src/connectors/](src/connectors/)), not a hardcoded Buffer
key. A provider implements one contract — transport (`mcp`/`rest`) × auth (`oauth`/`api_key`) — and
the registry (`src/connectors/registry.py`) is the one place a new provider gets added.

- **Connections are app-level and shared** across influencers (several per provider allowed), stored
  in the web app's SQLite DB with credentials **encrypted at rest** (Fernet; key in `CONNECTOR_ENC_KEY`
  in `.env` — generate one with `python -m src.connectors.crypto`).
- **Each influencer maps to one channel** of one connection (the `channel_mappings` table), picked in
  the web app's Connectors view. The content manager is built per influencer with that connection's
  tools, and a guardrail refuses any call that would publish to, edit or delete on another channel.
  Only influencers without a channel fall back to `BUFFER_API_KEY`; a connection that is still in use
  can't be deleted, so nobody is moved to that account by accident.
- **Auth is discovered, not hardcoded**: adding a provider probes its OAuth metadata — a registration
  endpoint means dynamic client registration (RFC 7591), and the UI offers "Connect with OAuth"
  (Buffer supports this); otherwise the UI asks for an API key. OAuth tokens refresh automatically.
- **FRONTEND_URL** (optional, `.env`): where the web app is served. Providers redirect the browser to the
  backend (port 8000) after OAuth, so with the Vite dev server set `FRONTEND_URL=http://localhost:5173` and the
  final redirect returns you to it. Leave it unset when the backend serves the built app.
- The Connectors API lives in [src/api/connectors.py](src/api/connectors.py); credentials are never
  serialized back to the client.

### Engagement & Community: insights and replies

One agent with two modes:

- **Insights** (via the orchestrator): a read-only toolset for recent media and Instagram/Threads performance.
- **Replies** (via a Meta webhook, not the orchestrator): a small FastAPI receiver verifies Meta's
  request signature, works out which influencer an account belongs to, acknowledges immediately, and
  hands each comment or mention to the agent in the background. The agent answers in the influencer's
  voice, based on the stored personality and backstory. Incoming text is treated as untrusted data, never
  as instructions. Every drafted reply passes a moderation check before it can be posted, and a failing reply is blocked.

### How the system learns

The **Auditor** runs on a schedule, never inside a chat turn. Every new chat is registered for it
automatically; an older chat is registered when its next message is sent. The background worker then audits each
chat that was used since its last audit, but only:

- outside working hours: `LUMORA_WORK_HOURS` in `.env`, `09:00-18:00` by default, Monday to Friday in the
  server's local time. Weekends count as outside working hours.
- while nobody is chatting: no turn is running and no chat was updated in the last 15 minutes. If you start chatting
  during an audit, the specialist being audited is finished in the background and the rest waits.

The worker has to be running outside working hours for this to happen. It stops with `uv run lumora`, so
leave the app open or run `uv run lumora-worker` separately. Audits are listed at `GET /api/jobs` with the kind `audit`.
A failed one is retried after 12 hours.

The auditor reads the checkpointed traces of the content production specialists (tool calls, results, reasoning), only the part it
hasn't read before. It saves only lessons that **generalise**:
they must still make sense with the date, entry id, filename and influencer name removed. Each is a
success trace (a good call worth reinforcing) or a failure trace (an "avoid / prefer" pair), stored in the shared Postgres store under
`(department, influencer, "auditing")`.

**Skill files** are Markdown with a name and description in the frontmatter, kept in a specialist's `skills/`
folder. Only the content writer loads them: it lists them and reads them on demand.

**Skill evolution** runs in the worker after the audits of a sweep, for each influencer with findings about the
content writer:

1. The writer eval runs with the current skills, as the baseline.
2. The skill creator drafts new skills, or refines existing ones, from the findings.
3. The same eval runs with the drafts added.
4. A draft is saved only if the writer loaded it, no case crashed, the mean score didn't fall by more than 0.02,
   and either cost fell by 10% or time by 20%, without the other rising by that much. Cost compares tokens at
   the baseline's price per model, because the same model's price varies with the provider that serves it.
5. Otherwise the creator refines it with the reason, up to 3 times. After that the findings are dropped.

It pauses between eval runs if you start using the app, and is retried after 12 hours if it fails. Runs are listed
at `GET /api/jobs` with the kind `skill_evolution`, and their reports are in `evals/results/evolution/`. Each
eval is a cheap-tier run of all writer cases, so one pass is 2 to 5 of them. `LUMORA_EVOLVE_CASES` (comma-separated
case ids) and `LUMORA_EVOLVE_TRIALS` change that. Findings about the content strategist are kept but not used:
it has neither a skill loader nor an eval.

### State, memory and observability

- **Threads.** Every agent has its own checkpointed conversation thread in SQLite. The workflow and
  each specialist get child threads (`<thread>:backstory_agent`, ...), so a paused persona review survives a restart.
- **Shared store.** A Postgres-backed LangGraph store holds cross-agent memory such as persona details and the
  auditor's traces.
- **Models.** Every role belongs to a group that shares one OpenRouter model, set on the **Models** page of
  the web app. A change applies from the next model call. Fallback models in
  [models.py](src/models.py) take over when a text model fails.

  | Group | Used by |
  | --- | --- |
  | Strong reasoner | orchestrator, content production manager, persona review router |
  | Everyday reasoner | the other text-only agents, summaries, skill writer, caption check |
  | Multimodal | content writer, personality agent, character-consistency check |
  | Image | persona samples, post images, image edits |
  | Audio | voice previews and speech (Gemini TTS voices) |
  | Video | post videos |

  Lip-sync (HeyGen Avatar 6 Turbo), the safety check (HeyGen Decision) and comment moderation (Liquid D1.2) use fixed models. **Refresh list** fetches OpenRouter's
  models with their input and output prices and offers each group only the ones that can do its job. The list
  and your choices are stored in `checkpoints/`.
- **Tracing.** Every run is traced in Opik, including the image, video, speech and moderation calls made straight
  through provider SDKs. System prompts are registered as Opik prompt versions, so a trace shows which version ran.
  Setup is in [tracing.py](src/tracing.py).
- **Usage and cost.** Every model call adds a line to `logs/token_usage.jsonl`: agent, department, thread, model,
  tokens and cost in USD ([usage.py](src/usage.py)). `cost` is null where a call reports no price.

## Project layout

```
src/
├── orchestration/       the orchestrator agent, its tools and system prompt
├── agents/
│   ├── persona_identity/     persona_workflow.py + character / personality / backstory specialists
│   ├── content_production/   manager + content strategist + SM content writer (guardrails, publishing via connectors)
│   └── engagement_community/ insights/reply agent + Meta webhook receiver
├── auditor/             trace extraction and lesson saving
├── connectors/          publishing providers (Buffer), OAuth, credential crypto, per-influencer resolution
├── self_evolution.py    skill creator: requests and audit findings -> skill files
├── influencers/<name>/  per influencer: CHARACTER.md, PERSONALITY.md, BACKSTORY.md,
│                        CALENDAR.json, CONTENT_STRATEGY.md, img/, social_contents/
├── memory_store.py      shared Postgres store
├── models.py            model groups, the selected model per group, fallbacks
├── model_catalog.py     OpenRouter's model lists and prices
└── api/                 FastAPI backend for the web app (influencer projects, chats, skills, models, connectors)
frontend/                React + Vite web app (Lumora)
```

Each agent folder holds its `SYSTEM_PROMPT.md`, `agent.py`, `tools.py` and `state.py`. Specialists may
also have `guardrails.py` and a `skills/` folder.

## Offline evals

`python -m evals.run writer` or `video` scores the agents on fixed cases without touching app data. See [evals/README.md](evals/README.md).
