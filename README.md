# NEXUS AI

An autonomous AI assistant and business operating system: multi-agent orchestration, durable tasks,
human approval for sensitive actions, memory, voice and a cloud + local hybrid runtime.

> **Status:** Phases 1–7 are done. That covers auth, RBAC, tenancy, the audit trail, the AI provider layer,
> the orchestrator, 8 specialist agents and an auditor, the durable task engine, and streaming chat. It
> also covers goals with a live timeline, a tool registry with a deterministic policy gate, human
> approvals tied to the exact action, a live interactive agent map, memory and knowledge, research
> views, a voice assistant with safety checks, and paired local nodes that run signed, leased jobs in
> sandboxed folders, and an integrations framework with setup screens for email (SMTP), web search,
> GitHub issues and Slack. Business Operations and Automations are **not built yet**. See [BUILD_STATUS.md](BUILD_STATUS.md) for exactly what works and what is tested.

## Repository layout

```
apps/
  api/            FastAPI backend (Python package `nexus`)
    nexus/core/       config, logging (JSON + redaction), security, errors, rate limiting
    nexus/db/         SQLAlchemy base + session
    nexus/models/     all domain tables (identity, work, agents, platform)
    nexus/services/   business logic (auth, RBAC, audit, goals, chat), kept separate from routes
    nexus/ai/         provider-independent LLM interface (Anthropic, OpenAI-compatible, local)
    nexus/agents/     agent registry (8 agents) and orchestrator planning/synthesis logic
    nexus/tasks/      durable task state machine (leases, retries) and the executor (agent tool loop)
    nexus/tools/      tool registry, tools, policy engine and the gateway every tool call goes through
    nexus/integrations/ connector framework, encrypted credentials, connectors (SMTP, web search, GitHub, Slack)
    nexus/nodes/      local-node pairing, signed job leases, results, revocation and expiry
    nexus/worker.py   task worker (embedded in the API for dev, separate process in production)
    nexus/api/        FastAPI routes, WebSockets and dependencies (auth, permission checks)
    migrations/       Alembic migrations (the only way the schema is created)
    tests/            unit / integration / security tests
  web/            Next.js 16 (App Router) + TypeScript + Tailwind v4 frontend
  local-node/     device agent (Python package `nexus_node`): outbound-only, verifies signed jobs,
                  path sandbox, optional Docker code sandbox. See apps/local-node/README.md
docker-compose.yml  postgres + redis + api + web
.env.example        every configuration variable, documented
```

## Prerequisites

- Python 3.12+ (developed on 3.14; the Docker image uses 3.12)
- Node.js 24+
- Docker Desktop (only for the Compose stack)

## Run locally (no Docker, SQLite)

Backend (PowerShell, from the repo root):

```powershell
cd apps/api
```

```powershell
py -m venv .venv; .\.venv\Scripts\python -m pip install -r requirements-dev.txt
```

```powershell
Copy-Item ..\..\.env.example .env
```

Set `NEXUS_JWT_SECRET` in `apps/api/.env` so sessions survive restarts. Then:

```powershell
.\.venv\Scripts\alembic upgrade head
```

```powershell
.\.venv\Scripts\python -m uvicorn nexus.main:app --port 8000 --reload
```

Frontend (second terminal):

```powershell
cd apps/web; npm install; npm run dev
```

Open http://localhost:3000. On first run you'll see **Create your workspace**. The first account becomes
the workspace owner. After that, the page becomes a normal sign-in form.

- API docs (OpenAPI/Swagger): http://localhost:8000/api/docs
- Liveness: `GET /health/live` · Readiness: `GET /health/ready` (database, Redis, LLM provider status)

The browser only talks to the Next.js origin. `/api/*` and `/health/*` are proxied to FastAPI
(`NEXUS_API_URL`, default `http://localhost:8000`), so auth cookies stay first-party.

## Configure an AI provider

Without a provider, NEXUS still runs. Health shows the LLM as `not_configured`, and chat or goals fail with
a clear "No AI provider is configured" message. NEXUS never makes up answers. Set one of these in
`apps/api/.env` and restart the API:

| Provider | Variables | Default model |
|---|---|---|
| Anthropic Claude (recommended) | `NEXUS_ANTHROPIC_API_KEY` | `claude-opus-5-5` (`NEXUS_ANTHROPIC_MODEL`) |
| OpenAI-compatible API | `NEXUS_OPENAI_API_KEY`, `NEXUS_OPENAI_BASE_URL` | `NEXUS_OPENAI_MODEL` |
| Local model (Ollama, LM Studio, vLLM) | `NEXUS_LOCAL_MODEL_BASE_URL` (for example `http://localhost:11434/v1`) | `NEXUS_LOCAL_MODEL` |

With `NEXUS_LLM_PROVIDER=auto` (the default), NEXUS uses the first provider that's configured. An owner can
override the provider, model, effort and limits for each agent with `PATCH /api/v1/agents/{name}`.

The Claude adapter uses the official `anthropic` SDK. It streams responses and asks for structured JSON
output for plans and agent results. It also turns on the API's server-side refusal fallback
(`fallbacks: "default"`), so a request that a safety classifier declines is retried on a fallback model.

## How goals run

1. **Submit a goal.** Use Projects → New goal, or "Run as goal" on a chat message.
2. **Planning.** The Orchestrator returns a structured plan: up to 8 steps, each assigned to one specialist,
   with dependencies. The server validates the plan: only assignable agents, no forward or circular
   dependencies, and unique steps. If essential information is missing, the goal is **blocked** with
   questions. Answer them, and the goal is re-planned.
3. **Review.** By default the plan waits for you. Use "Approve plan & start", or turn off review per goal.
4. **Execution.** The worker leases runnable steps, using an atomic lease that expires, and runs
   independent steps in parallel. Each step's inputs from earlier steps are marked as `<untrusted_data>`.
   Failures are retried a limited number of times with exponential backoff. If a step fails, the steps
   after it never start, and you can retry it from the UI.
5. **Final report.** The Orchestrator summarizes the results and checks each success criterion.
6. **Verification.** The Auditor agent checks the report against the step outputs and the recorded tool
   log. A claim like "email sent" passes only if a successful tool call is on record. If it passes, the goal
   becomes **verified**. If it fails, the goal stays **completed** and shows the reason.

## Tools, policy and approvals

Agents act only through tools defined in [nexus/tools/registry.py](apps/api/nexus/tools/registry.py):

| Tool | Tier | What happens | Who can use it |
|---|---|---|---|
| `web_fetch` | T0 read-only | Runs automatically. Only public http/https pages on ports 80/443, re-checked on every redirect, with size and time limits | Research |
| `search_knowledge` | T0 read-only | Runs automatically. Searches workspace documents plus the goal owner's own memories | All specialists |
| `save_draft` | T1 reversible | Runs automatically. Saves a draft to the knowledge base | Most specialists |
| `web_search` | T0 read-only | Runs automatically once **Web search** is connected (Brave, Tavily or SearXNG) | Research, Business |
| `github_list_issues` | T0 read-only | Runs automatically once **GitHub** is connected, only in its allowed repositories | Operations, Developer |
| `send_email` | T2 external | **Needs approval.** Sends through the **Email (SMTP)** integration (or `NEXUS_SMTP_*`), and is denied if neither is set up | Communications |
| `github_create_issue` | T2 external | **Needs approval.** Opens an issue in an allowed repository | Operations, Developer |
| `slack_post_message` | T2 external | **Needs approval.** Posts to the channel of the connected Slack webhook | Communications |
| `delete_document` | T3 destructive | **Needs approval plus your password.** Approvals expire after 60 minutes | Operations |

Every call goes through [nexus/tools/gateway.py](apps/api/nexus/tools/gateway.py), which applies the rules
in [policy.py](apps/api/nexus/tools/policy.py). They are deterministic and evaluated in order:

1. The kill switch denies everything.
2. Only registered tools can run.
3. Each agent has an allowlist defined in code.
4. Disabled agents are denied.
5. Arguments must match the tool's schema.
6. The **goal owner** must hold the tool's permission: `tools:web`, `tools:drafts`, `tools:connected_read`,
   `tools:send_external`, `tools:destructive` or a local-node permission.
7. The tool's integration must be set up, turned on, have passed a connection test and have the tool's
   permission granted. Its arguments must fit the integration's settings (for example GitHub's repository
   list). Otherwise the call is denied, so nobody is asked to approve something that can't run.
8. Local-node tools need an active node that grants the capability and folder.
9. Each task has a budget of tool calls.
10. T0/T1 calls run, T2 calls need approval, and T3 calls need approval plus re-authentication.

When a call needs approval, the task moves to **awaiting approval** and saves its conversation state. The
**Approval Center** shows the exact arguments, why the agent asked, what will happen, the risk level and
when the request expires. The approval is tied to a SHA-256 hash of workspace, task, agent, tool, version,
arguments and policy version:

- The reviewer's client must send back the hash it displayed.
- After approval, the gateway recomputes the hash, so any change to the stored call voids the approval.
- An approval can be used once.
- Approval requires `approvals:decide` plus the tool's own permission, and the approver must be a signed-in
  person (agents can't call these endpoints).
- If the request is rejected or expires, the agent is told and continues without the action.
- An identical call within a task runs only once.
- A call that was cut off mid-way is reported as "outcome unknown" and never repeated automatically.

The **kill switch** (Settings → Emergency stop, or `POST /api/v1/system/kill-switch`) stops all new task
leases and denies every tool call immediately.

Every state change writes an immutable `TaskEvent`, every agent run writes an `AgentExecution` (with model
and token counts), and the audit trail records who did what. Live updates reach the UI over
`/api/v1/ws/events`, and chat streams over `/api/v1/ws/chat`. Both need a single-use ticket from
`POST /api/v1/ws/ticket` and check the request's `Origin`.

## Memory and knowledge

Open **Knowledge Base** (`/api/v1/memory`, `/api/v1/knowledge/*`).

- **Memories:** stored with a scope (short term, long term or knowledge) and a kind (preference, project,
  goal, decision or fact).
  - Memories are **private to their author** by default. Shared ones are visible to the whole workspace.
  - Each memory records where it came from, a confidence level and an optional retention period. Expired
    memories disappear from results immediately and are removed by the worker.
  - Users can correct, delete, export (JSON) or delete all of their private memories. Each of these actions
    is audited.
- **Documents:** plain text, Markdown, CSV or JSON files up to 1 MB. The browser reads the file and sends
  its text. Drafts that agents save appear here too.
- **Search:** keyword-based, across memories and documents, and always limited to the user's workspace and
  visibility first. Agents use the same search through the `search_knowledge` tool, on behalf of the goal
  owner. Semantic (pgvector) search is planned.
- **No secrets:** anything that looks like a password, API key, private key, token or card number is
  refused (422 `secret_detected`) and never stored.

## Agent map and notifications

**Agent Center** shows the agent network, drawn from real data in `/api/v1/agents/map`:

- **Structure:** user → orchestrator (with the auditor alongside) → specialists → **policy gate** → tool
  gateway → local nodes.
- **Edges:**
  - Dashed lines are paths that are allowed but had no activity recently.
  - Coloured lines are tasks and tool calls from the last 24 hours: running, awaiting approval, done, or
    failed/denied.
  - No path reaches the tool gateway except through the policy gate.
- **Interaction:** click or tab to any node or edge to inspect it. You can filter to active work only, by
  connection type, or by cloud/local. A **Table** view gives an accessible alternative to the graph.

There is one live connection per browser tab. New approval requests trigger a toast, a badge on Approval
Center, and a count in the browser tab title.

## Voice assistant

Open **Voice Assistant** (`/api/v1/voice/*`, with spoken turns going over `/api/v1/ws/chat`).

- **Modes:**
  - **Push to talk** (default): hold the button or the Space bar while you speak.
  - **Hands-free** (opt-in): the microphone turns back on between turns, and a red "Hands-free" banner
    stays on screen the whole time.
- **Speech providers:**
  - **Browser** (Web Speech API): live partial transcripts, plus your device's own voices. In Chrome and
    Edge, the recognition audio is processed by the browser vendor's speech service.
  - **Server** (OpenAI-compatible `/audio/transcriptions` and `/audio/speech`, using
    `NEXUS_OPENAI_API_KEY`): for browsers without built-in recognition. Recording stops automatically on
    silence, and audio is transcribed in memory.
  - **No audio is ever stored.**
- **Conversation features:**
  - Replies are spoken sentence by sentence as they stream in, and captions are always shown.
  - **Interrupt** or start talking to cut the reply off. The partial reply is saved and marked as
    interrupted.
  - Text mode is available at any time.
  - You can choose the microphone, output device and voice (where the provider supports it).
  - If the connection drops, the session reconnects with backoff.
- **Safety gate.** Every spoken turn passes through `nexus/voice/safety.py` before any model sees it:
  - A request to send, pay, transfer, buy, delete, publish or similar gets a **read-back** of the
    recipient, amount and date it heard, plus a **Create goal from this** button. The resulting goal still
    needs on-screen approval for any sensitive step.
  - Any attempt to approve by voice is refused and logged.
  - Recognition confidence below 85% (for sensitive requests), confusable numbers (fifteen/fifty,
    thirteen/thirty), a missing exact address, or a vague date ("tomorrow") triggers one clarification
    question. Recipients and amounts are never guessed.
  - A negated request ("don't send…") is respected and nothing is done.
- **Retention:** each session's transcript is either kept, deleted 30 days after the session (by the
  worker), or deleted when the session ends. You can also delete a transcript at any time. Starting a new
  session ends any session you abandoned (a reload or closed tab) and applies its retention rule.

## Local nodes

Open **Local Nodes** (`/api/v1/local-nodes/*`). A node is a small agent on your own computer
([apps/local-node](apps/local-node/README.md)). It lets agents use folders you choose:

| Tool | Capability | Tier | What it does |
|---|---|---|---|
| `local_list_files` | `fs.list` | T0 | List a granted folder |
| `local_read_file` | `fs.read` | T0 | Read a text file (up to 1 MB) |
| `local_write_file` | `fs.write` | T1 | Create a **new** file in a writable folder; never overwrites |
| `local_run_code` | `code.run` | T2 | Run Python in an offline Docker sandbox; every run needs approval |

These tools are allowlisted for the Research and Data Analyst agents (list and read), the Operations
agent (plus write) and the Developer agent (all four). As with every tool, the goal owner needs the
matching permission: `tools:local_read`, `tools:local_write` or `tools:local_code`. Operators get read and
write; only owners get code.

- **Pairing:**
  1. An admin creates a one-time code, valid for 15 minutes.
  2. The device registers with the code and its new Ed25519 public key, and proves it holds the private
     key.
  3. The admin compares the device fingerprint, picks the capabilities and folders to grant (never more
     than the device offers), and re-enters their password.
  4. Until then the device gets no work.
- **Device requests:** there are no bearer tokens. Each request is signed with the device key over the
  method, path, timestamp, nonce and body hash. The server rejects clock skew over 2 minutes, reused
  nonces, revoked or quarantined devices, and signatures from any other key.
- **Jobs:**
  1. The policy gate allows a call only if an active node grants that capability and folder. If none
     does, the call is denied instead of waiting.
  2. The gateway signs a job envelope with the server key: task, nonce, expiry, capability, folder grant,
     limits and payload hash. The task waits in `awaiting_node`.
  3. The node leases the job atomically and re-verifies everything on the device (see the node README).
     It then runs the job inside the folder and returns a result with a signed completion receipt.
  4. NEXUS accepts the result only from the leasing device, before the lease expires. The result is
     checked against the tool's output schema and passed to the agent as untrusted data. The task then
     resumes.
- **Control:**
  - **Pause:** no new jobs.
  - **Quarantine:** cancels every lease and refuses the device; releasing it needs a password.
  - **Revoke:** permanent.
  - Narrowing a node's access cancels queued jobs it no longer allows. Widening it needs a password.
  - The workspace kill switch revokes every lease. Cancelling a task revokes its lease.
  - A lease that runs out, or a job nobody claims within 10 minutes, fails the call with a clear message
    to the agent.
- **Map:** nodes appear in the agent map with their status (online, offline, paused, quarantined), grants
  and fingerprint, behind the Tool Gateway with a `leased_job` edge.

## Integrations

Open **Integrations** (owners only can change anything). Each connector shows what it needs, which agent
tools each permission unlocks, and its health.

| Connector | You enter | Permissions → tools | Connection test |
|---|---|---|---|
| Email (SMTP) | server, port, encryption, optional user name and password, From address | Send email → `send_email` (T2) | Connects, starts TLS, signs in. **Sends nothing** |
| Web search | Brave Search or Tavily API key, or the address of your own SearXNG (JSON output on) | Search the web → `web_search` (T0) | One search for "NEXUS connection test" |
| GitHub | fine-grained token, list of `owner/name` repositories, API address (for Enterprise Server) | Read issues → `github_list_issues` (T0); Create issues → `github_create_issue` (T2) | Signs in and checks each repository is reachable. Changes nothing |
| Slack | incoming-webhook URL and the channel's name | Post messages → `slack_post_message` (T2) | **Posts one test message** (a webhook can't be checked any other way) |

Google Calendar, Google Drive and Microsoft 365 are listed but can't be set up yet: they need an OAuth app
registration this build doesn't include.

How it works:

1. Choose **Set up**, fill in the settings and credentials, tick the permissions agents may use, re-enter
   your password and **Save**. The integration is now *configured*.
2. Choose **Test connection**. Only a passing test makes it *connected*. Any later change to settings or
   credentials sends it back to *configured* until it's tested again.
3. **Turn off** stops agents using it at once (turning it back on needs your password). **Disconnect**
   deletes the saved credentials and settings.
4. Turning off, disconnecting, changing the settings, or removing a permission voids pending approvals for
   the affected tools, and the waiting agent is told why.
5. If a service rejects the credentials during a call (for example a revoked token), the integration turns
   to *error* and agents can't use it until someone tests it again.

Credentials are **write-only**: they are encrypted with `NEXUS_SECRETS_KEY` (Fernet) before they reach the
database, are never returned by the API or written to logs and audit entries (only field names are), and
are decrypted only for the single call that needs them. Connector HTTP never follows redirects, so a token
can't be forwarded to another host. Search results, issues and other external content reach agents as
untrusted data.

Email can still come from `NEXUS_SMTP_*` in the server environment. The Email card then says so, and
setting it up in the app takes over for that workspace.

**Key rotation:** put the new key first in `NEXUS_SECRETS_KEY` (comma-separated, for example
`NEW,OLD`). Everything stays readable, and credentials saved from then on use the new key. Re-save each
integration (no need to re-enter credentials: saving re-encrypts them) before removing the old key. If the key is
lost, the connection test reports that the saved credentials can't be decrypted; enter them again.

## Run with Docker Compose (PostgreSQL + Redis)

```powershell
Copy-Item .env.example .env
```

Fill in `POSTGRES_PASSWORD`, `NEXUS_JWT_SECRET` and `NEXUS_SECRETS_KEY` in `.env`. Then:

```powershell
docker compose up --build
```

The API container runs `alembic upgrade head` on start. A separate `worker` service runs tasks. Web:
http://localhost:3000, API: http://localhost:8000.
Ports are bound to 127.0.0.1 only.

## Tests

```powershell
cd apps/api; .\.venv\Scripts\python -m pytest
```

```powershell
cd apps/web; npm run lint; npm test; npm run build
```

The backend run also includes the device agent's tests in `apps/local-node/tests`.

Backend tests run against the real Alembic migrations on a temporary SQLite database. One test also checks
that the migrations match the models.

## Security model (implemented so far)

- **Auth:** bcrypt passwords (SHA-256 pre-hash, so nothing is silently cut at 72 bytes). Access tokens are
  15-minute JWTs, each bound to a server-side session. Refresh tokens are opaque, stored only as SHA-256
  hashes, and rotated on every use. Both live in `httpOnly`, `SameSite=Strict` cookies. Bearer tokens are
  also accepted for API clients.
- **Session revocation:** every request checks the session row. Logout, a password change (signs out your
  other sessions) and disabling a user take effect immediately.
- **CSRF:** cookie-authenticated unsafe requests must send `X-Requested-With: nexus`. Combined with the
  CORS allowlist, this blocks cross-site form posts.
- **RBAC:** permissions are defined in code (`nexus/services/rbac.py`) and checked on the server for every
  route. There are three system roles: `owner`, `operator` and `member` (members cannot approve). Role
  changes apply on the next request.
- **Tenancy:** every query is scoped to the caller's workspace. Requests for another tenant's objects
  return 404.
- **Audit:** the audit log is append-only. The ORM blocks updates and deletes, and on PostgreSQL a database
  trigger blocks them too. Sensitive keys are redacted. Failed logins and permission denials are recorded
  in a separate transaction, so the error rollback can't erase them.
- **Rate limiting:** login and bootstrap are rate-limited per IP. Limits are shared through Redis when it's
  configured, and in-process otherwise.
- **Production guardrails:** `NEXUS_ENVIRONMENT=production` refuses to start without a strong JWT secret,
  a bootstrap token, secure cookies, PostgreSQL and `NEXUS_SECRETS_KEY`.
- **Secrets:** nothing is hardcoded. Logs and validation errors never echo submitted values.
- **Local nodes:** devices are trusted only after an admin confirms their key fingerprint and re-enters
  their password. Nodes connect outbound only. Requests and results are Ed25519-signed and replay-checked
  in both directions. Each node pins the server key, so a forged or edited job is refused on the device.
  File access is confined to granted folders after symlinks and junctions are resolved. Writes never
  overwrite. Code runs only in an offline, unprivileged container, and each run needs approval.
- **Integrations:** only owners can set them up, and saving or re-enabling needs their password.
  Credentials are encrypted at rest, write-only through the API and never logged. A connector is usable
  only after a passing connection test, and only through the permissions granted to it.
- **Agents:** agent definitions and tool allowlists live in code, and the policy engine reads the code, not
  the database. The Security & Policy agent, the Orchestrator and the Auditor can't be given plan steps.
  Prompts mark user content, other agents' output and every tool result as untrusted data that can't close
  its own boundary tag. Injected instructions can't widen permissions, because permissions are enforced on
  the server. A result from a worker that lost its lease (for example, because the task was cancelled) is
  thrown away.

## Operations

- **Logs:** one JSON line per event on stdout, carrying a `request_id` (also returned as `X-Request-ID`).
  Send stdout to your log stack (Loki, CloudWatch, Datadog and similar).
- **Health checks:** use `/health/live` as the liveness probe and `/health/ready` for readiness. Readiness
  returns 503 when the database is down.
- **Backups (PostgreSQL):**
  - Back up: `docker compose exec postgres pg_dump -U nexus -Fc nexus > nexus.dump`
  - Restore: `docker compose exec -T postgres pg_restore -U nexus -d nexus --clean < nexus.dump`
  - In production, use managed PostgreSQL with point-in-time recovery.
- **Production deployment:**
  - Put TLS termination in front of `web`, and set `NEXUS_COOKIE_SECURE=true`.
  - Use managed PostgreSQL and Redis, and inject secrets from a secret manager.
  - Run `alembic upgrade head` as a release step.
  - Before exposing the service beyond a trusted network, add OIDC login (planned; `users.identity_subject`
    is reserved for it).
