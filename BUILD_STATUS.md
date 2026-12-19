# NEXUS AI — Build Status

_Last updated: 2026-12-19 · All phases built, plus the Business Operations hub. CI is green on GitHub, including the Docker images. Never run: live third-party services (see each phase)_

Legend: ✅ implemented and tested · 🟡 implemented, partly verified · ⛔ not started

## Business Operations hub (after Phase 8)

| Area | Status | Notes |
|---|---|---|
| Business profile (shared with agents as context) | ✅ | Secret guard applies |
| KPIs: definitions (unit, target, direction, cadence), dated values, on/off-target status, change, trend line, history | ✅ | Values are recorded by people only. Future dates and non-finite numbers are refused |
| Deal pipeline: six stages, values per currency, owner, next step with due date and overdue flag; every stage change recorded | ✅ | Totals aren't weighted by any probability |
| Weekly operating report (7, 14 or 30 days) built from goals, approvals, KPI values, deal stage changes and automation runs, with "decisions needed"; Markdown download; save as draft | ✅ | No model-written text |
| `business_snapshot` tool (T0) for the Business, Operations and Data analyst agents | ✅ | Test: contact names and emails never reach the agent |
| Permissions `business:read` / `business:write` / `business:manage` | ✅ | Tested: members can record values and move deals, but can't define KPIs or delete |
| Page: Overview, Pipeline, KPIs, Weekly report and Business profile tabs | ✅ | Verified in the browser pane: added a KPI and two values, added a deal and moved it to Won, saved the report as a draft |
| **Bug fix (migrations since Phase 1):** on SQLite, any migration that rebuilt a table deleted every row referencing it (migration 0006 rebuilt `goals` and deleted all tasks, approvals and their tool records) | ✅ | Migrations now switch SQLite foreign keys off and run `foreign_key_check` afterwards. A regression test upgrades a database that has data. PostgreSQL was never affected. **The local dev database already lost its earlier task history** (test data only) |
| Calendars (marketing, meetings) | ⛔ | Needs a calendar connection (OAuth), which isn't built |

Test results: backend **267 passed, 2 skipped** on SQLite and **269 passed** on PostgreSQL 18 + Redis 8
(new: 6 Business Hub tests and 1 migration regression test). Frontend `vitest` **27 passed** (4 new
formatting tests); `eslint`, `tsc` and `next build` clean. Playwright: 4 passed. Migration 0008 applied to
the dev database.

## Definition of Done (first complete release)

| # | Requirement | Status | How it was checked |
|---|---|---|---|
| 1 | Sign in securely | ✅ | Password sign-in, sessions, CSRF and rate limits: API tests and Playwright. OIDC single sign-on: tests against a simulated provider (not a real one) |
| 2 | Open the dashboard | ✅ | Playwright, browser pane |
| 3 | Chat with the AI | 🟡 | Streaming chat verified with a stub model. **The live Claude API has never been called here** (no key) |
| 4 | Submit a goal | ✅ | Playwright |
| 5 | See an execution plan | ✅ | Playwright (plan review), browser pane |
| 6 | Watch agents execute tasks | ✅ | Browser pane, integration tests |
| 7 | Track task progress | ✅ | Browser pane, integration tests |
| 8 | Review and approve sensitive actions | ✅ | Playwright: an email waits for approval and is sent exactly once after it |
| 9 | Inspect agent activity | ✅ | Playwright (activity log), browser pane |
| 10 | Interactive agent map | ✅ | Browser pane |
| 11 | Save and retrieve permitted memory | ✅ | Integration tests; semantic search against a simulated embeddings service |
| 12 | Voice input and spoken output | 🟡 | Spoken output and interruption verified in a browser. **Microphone input still needs a manual check** |
| 13 | Configure integrations | ✅ | Browser pane with local stand-ins; no real third-party account used |
| 14 | Enroll and monitor a local node | ✅ | Real device agent, browser pane |
| 15 | Run the platform through Docker | ✅ | CI builds the images and starts the Compose stack in production mode, then checks readiness, the web proxy, the bootstrap guard, the separate worker, metrics and non-root containers. Not run on this Windows machine (no Docker) |

## Phase 8 — Production readiness

| Area | Status | Notes |
|---|---|---|
| Test suite on **PostgreSQL 18 + Redis 8** (local portable binaries) | ✅ | Each test gets its own database cloned from a migrated template (`NEXUS_TEST_DATABASE_URL`). 262/262 passed |
| Bug fix found on PostgreSQL: timestamps came back in the database server's time zone (+02:00), not UTC | ✅ | Results are always converted to UTC, and every PostgreSQL session is set to UTC |
| Audit-log append-only **trigger** on real PostgreSQL | ✅ | New test: raw SQL `UPDATE`/`DELETE` on `audit_logs` and `task_events` is refused |
| Rate limits shared through real Redis; falls back to in-process limiting when Redis is down | ✅ | New test with two limiter instances |
| Per-user rate limits on endpoints that start work or call a model (REST and WebSocket chat) | ✅ | `NEXUS_USER_RATE_LIMIT_SCALE` |
| `reauth_failed` code for wrong re-entered passwords; the web client no longer retries them | ✅ | Fixes the duplicated audit entry noted in Phase 7 |
| uvicorn access log turned off everywhere (it printed single-use WebSocket tickets) | ✅ | Found while running Playwright |
| Dependency audits: `pip-audit` (API and device agent) and `npm audit` | ✅ | No known vulnerabilities on 2026-12-19. Also added to CI |
| Prometheus `/metrics` (off unless `NEXUS_METRICS_TOKEN`): per-route request counts and latency, workload from the database | ✅ | Route labels never contain IDs |
| **Automations**: scheduled goals (interval, daily, weekdays; IANA time zones, daylight saving), run now, skip while the previous run is active or the emergency stop is on, permissions re-checked at every run, creator-only edits | ✅ | 8 tests. Browser pane: create, run now, run history, delete |
| **Semantic memory search**: OpenAI-compatible embeddings, passages for documents, background embedding, hybrid ranking (reciprocal rank fusion), keyword fallback that says so | 🟡 | 6 tests against a simulated embeddings service. **No real embeddings model was called.** Vectors are JSON compared in the API (no pgvector: the portable PostgreSQL has no extension, so it couldn't be tested) |
| **OIDC single sign-on** (Authorization Code + PKCE, server-side ID token checks, subject linking, domain allowlist, optional auto-create) | 🟡 | 14 tests against a simulated provider with real RSA keys, including tampered state, nonce, audience, expiry, key, `HS256`, and a reused code. **Never run against a real identity provider** |
| **Playwright end-to-end** (Chromium): first-run setup → goal → plan review → approval → exactly one email → verified → audit log → sign-out | ✅ | 4 tests, passing on SQLite with the embedded worker and on PostgreSQL + Redis with a separate worker. The model and mail server are test doubles |
| Production-mode start on PostgreSQL + Redis: `/health/ready` reports the database and Redis as ok, metrics need the token, security headers present | ✅ | Manual check on port 8300 |
| CI: SQLite job, PostgreSQL + Redis job, dependency audit, web lint/typecheck/test/build, Playwright, Docker build + Compose smoke test | ✅ | Green on GitHub (`muzaid/Autonomus`). The first run found that the type check needed generated route types (fixed) |
| Docker images and Compose | ✅ | Built and smoke-tested by CI on every push (`.github/scripts/compose-smoke.sh`). The web image now also copies `public/` |
| Business Operations page | ✅ | Built after Phase 8 (see above) |

### Test results (2026-12-19)

- Backend `pytest` on SQLite: **260 passed, 2 skipped** (the PostgreSQL-only trigger test and the Redis-only
  test)
- Backend `pytest` on PostgreSQL 18.4 + Redis 8.12: **262 passed**
  - unit: 78
  - integration: 92 (new: 8 automation, 6 semantic search, 2 chat-socket)
  - security: 78 (new: 14 OIDC, 4 hardening, 1 PostgreSQL trigger)
  - device agent: 14
- Frontend: `vitest` **23 passed** (new: client never resends a rejected password, schedule form); `eslint`
  and `tsc` clean; `next build` succeeded
- Playwright: **4 passed** on SQLite, and 4 passed on PostgreSQL + Redis with a separate worker process
- Migrations 0006 (automations) and 0007 (semantic search) applied to SQLite, to PostgreSQL through the test
  template, and to the dev database

### Known limitations (Phase 8)

- **Never run here:**
  - the live Claude API
  - real email, search, GitHub and Slack services
  - a real embeddings model
  - a real identity provider
  - Docker
  - GitHub Actions
  - a real microphone
  Each is covered by tests with simulated services, or by a manual-check note.
- Semantic search compares vectors inside the API, so it is best for thousands of items, not millions.
  pgvector would be the next step and needs the extension on the server.
- Request metrics are counted per API process. Scrape every replica.
- Automations don't replay runs missed during downtime, by design. There is no cron syntax: interval,
  daily or weekdays only.
- OIDC: no front-channel or back-channel logout. Signing out of NEXUS doesn't sign you out of the provider.

## Phase 7 — Integrations

| Area | Status | Notes |
|---|---|---|
| Connector framework (`nexus/integrations`): settings schema, credential fields, scopes → tools, connection test, argument checks, environment fallback | ✅ | Connectors are defined in code. An unavailable connector is shown with its reason and refuses setup |
| Encrypted credentials (`integration_secrets`, Fernet via `NEXUS_SECRETS_KEY`, several keys for rotation) | ✅ | Write-only through the API. Tested: the ciphertext, settings, API responses, audit entries and the tool list never contain the secret. Required in production |
| Lifecycle: configured → connected (passing test) / error; turn off, turn on (password), disconnect (deletes credentials) | ✅ | Saving needs the owner's password. Any change to settings or credentials requires a new test |
| Policy rule 7: set up, on, tested, scope granted, arguments within settings (GitHub repository allowlist) | ✅ | Tested for each reason. Agents' tool lists say when a tool is unavailable and why |
| Voiding pending approvals when an integration is turned off, disconnected, changed or loses a scope | ✅ | The waiting agent is told "Approval invalidated: …". Verified in the browser |
| Credentials rejected mid-call → integration marked *error*, further calls denied | ✅ | |
| Email (SMTP) set up in the app, overriding `NEXUS_SMTP_*` | ✅ | The connection test signs in and sends nothing. Verified end to end against a local SMTP sink. **Never sent through a real mail provider** |
| Web search: `web_search` (T0) via Brave Search, Tavily or SearXNG | 🟡 | Request and response handling tested with simulated HTTP. SearXNG verified end to end against a local stand-in server. **Brave and Tavily never called for real** (no keys here). Tavily's API is assumed to accept `Authorization: Bearer` |
| GitHub: `github_list_issues` (T0), `github_create_issue` (T2), fine-grained token, repository allowlist | 🟡 | Tested with simulated HTTP shaped like the GitHub REST API. **Never run against github.com** |
| Slack: `slack_post_message` (T2) through an incoming webhook | 🟡 | Tested with simulated HTTP. **Never posted to real Slack**. The test posts a message, and the UI says so first |
| Google Calendar, Google Drive, Microsoft 365 | ⛔ | Listed as unavailable: they need an OAuth app registration and an OAuth flow, neither of which is built |
| Integrations page: categories, setup form generated from each connector's schema, permissions with risk tiers, password, test, turn off/on, disconnect, which agents use each tool | ✅ | Verified in the browser pane |
| New permission `tools:connected_read` (members and up) for read-only connector tools | ✅ | |
| Bug fix (since Phase 2): the chat socket could swallow a message sent right after a reply finished, so that turn never got an answer | ✅ | Found as a test hanging about 1 run in 12 (also on the Phase 6 commit). One reader now owns the socket and queues incoming messages; Stop still works. 40 repeated runs clean, and new tests cover Stop and disconnecting mid-reply |

### Test results (2026-12-19)

- Backend `pytest`: **229 passed**, 0 failed (two consecutive full runs)
  - unit: 78, including 11 new connector tests (encryption and key rotation, URL rules, Brave, Tavily and
    SearXNG parsing, unsafe links dropped, 401/429/redirect handling, GitHub allowlist and PR filtering,
    Slack webhook checks, SMTP test that never sends)
  - integration: 78 (2 new chat-socket tests: Stop keeps the partial reply, then the next turn works;
    disconnecting mid-reply saves the partial reply)
  - security: 59, including 17 new integration tests (who may change integrations, password step-up,
    credentials never returned, re-save keeps credentials, every policy denial reason, untrusted search
    results, GitHub approval and allowlist, voided approvals on turn-off, narrowing and disconnect,
    rejected credentials mid-call, app email overriding the environment, a changed secrets key, workspace
    isolation)
  - device agent: 14
- Frontend: `vitest` **20 passed** (3 new form-helper tests), `eslint` and `tsc` clean, `next build`
  succeeded (`/app/integrations` is static)
- Migration 0005 tested upgrade → downgrade → upgrade on SQLite, and applied to the dev database

### End-to-end check in the browser pane (stub model, local stand-in services)

The model was a local stub script, the search service was a SearXNG-shaped local server and the mail server
was a local SMTP sink. All three were throwaway scripts outside the repository, removed afterwards.

1. Set up Web search (SearXNG at `http://localhost:8888`) with the password: *configured*. Test connection
   → *connected* ("searxng answered a test search").
2. Set up Email (SMTP) at `localhost:2525` and granted "Send email". The test connected and the sink
   received nothing.
3. Created a goal. Research ran `web_search` automatically; the stored result had the `javascript:` link
   removed. Communications asked to send email, and the Approval Center showed it. After approval the sink
   received exactly one message from the configured From address. The goal ended **verified**.
4. Created a second goal and turned Email off while its approval was pending. The tab's "(1)" badge cleared,
   the approval became *invalidated* ("The integration was turned off"), the agent was told, and no email
   was sent.
5. Disconnected both integrations in the UI. The dev database holds no saved credentials.
6. After the chat-socket fix, sent four chat turns in a row, each right after the previous reply. Every turn
   was answered.

### Known limitations (Phase 7)

- No connector has run against its real service (no accounts or keys on this machine). Set one up and run
  its connection test to confirm.
- There are no OAuth connectors yet (Google, Microsoft). Business Operations and Automations are still
  unbuilt and now marked for Phase 8.
- Health is checked when someone runs the test and whenever a call fails with rejected credentials. There
  is no scheduled health check.
- The connection test runs inside the request, so a slow service can make it take up to the 15-second
  HTTP timeout (20 seconds for SMTP). On this Windows machine, `localhost` adds about 2 seconds because
  IPv6 is tried first.
- A wrong password on a step-up prompt is recorded twice in the audit log, because the web client retries
  once after refreshing its session (this also affects local nodes and T3 approvals).
- If the secrets key is lost, saved credentials can't be recovered and must be entered again.

## Phase 6 — Hybrid local nodes

| Area | Status | Notes |
|---|---|---|
| Pairing: one-time code (15 min, stored hashed), device Ed25519 key with proof of possession, admin fingerprint confirmation plus password | ✅ | A pending device gets no work. Grants can only narrow what the device offers |
| Signed device requests (method, path, timestamp, nonce, body hash) with clock-skew and replay checks | ✅ | No bearer tokens for devices. Tested: unsigned, tampered, replayed, stale and wrong-key requests are refused and audited |
| Signed job envelopes (server key, pinned by the node) with an atomic lease, claim deadline and lease expiry | ✅ | Tested: tampered, widened, forged, replayed, misaddressed and expired jobs are refused **on the device** |
| Signed completion receipts; results accepted only from the leasing node before the lease expires, and validated against the tool's output schema | ✅ | Tested: invalid receipts and late results are discarded |
| Path sandbox on the device: relative paths only, realpath containment (symlinks and Windows junctions), create-only writes, binary refusal | ✅ | Tested on Windows with a real junction escape |
| Local tools through the policy gate: `local_list_files`, `local_read_file` (T0), `local_write_file` (T1), `local_run_code` (T2) | ✅ | New permissions `tools:local_read`, `tools:local_write` and `tools:local_code`. If no node grants the capability and folder, the call is denied rather than left waiting |
| Task engine: `awaiting_node` state; the task parks and resumes like an approval; an approved T2 call is then dispatched to the node | ✅ | The job and the parked task commit together, so a result can't arrive before the task is waiting |
| Control: pause, quarantine (password to release), revoke, scope changes (password to widen), kill switch, task cancellation, lease and claim expiry | ✅ | Each one cancels the relevant leases and tells the waiting agent why |
| `code.run` Docker sandbox (no network, read-only, no capabilities, unprivileged user, memory/CPU/PID/time limits, no mounts) | 🟡 | The command flags are unit-tested and the protocol is tested with a recording stand-in. **Never run against real Docker** (Docker isn't installed here). Without Docker the capability isn't offered at all |
| Device agent CLI (`pair`, `run`, `status`, `share`) | ✅ | Verified for real: paired through the web origin, approved in the UI, served a real goal, stopped by itself on revocation |
| Local Nodes page: pairing code and command, fingerprint confirmation, grant editor, status actions, jobs table; agent-map node and lease edges | ✅ | Verified in the browser pane |

### Test results (2026-12-19)

- Backend `pytest`: **199 passed**, 0 failed (two consecutive full runs)
  - unit: 67, integration: 76
  - security: 42, including 16 new local-node protocol tests that drive the real device agent against the
    API (pairing, signed requests, replay, tampered and forged jobs, receipts, revocation, quarantine,
    kill switch, lease expiry, create-only writes, approval before code runs, scope changes, task
    cancellation, pairing-code expiry)
  - device agent (`apps/local-node/tests`): 14 (traversal, absolute and drive paths, junction escape,
    create-only writes, read-only folders, binary refusal, Docker flags)
- Frontend: `vitest` 17 passed, `eslint` and `tsc` clean, `next build` succeeded (`/app/nodes` is static)
- Migration 0004 tested upgrade → downgrade → upgrade on SQLite, and applied to the dev database

### End-to-end check in the browser pane (stub model, real node)

1. Created a pairing code on Local Nodes and paired with the real CLI through the web origin
   (`http://localhost:3001`). The server fingerprint matched the page.
2. Compared the fingerprint, granted `fs.list` and `fs.read` on `docs` read-only, and re-entered the
   password. The node showed as active and online.
3. Created a goal. The Research step went `running → awaiting_node → queued → running → completed →
   verified`. The file's text reached the agent wrapped as untrusted data, and the job showed "succeeded,
   signed receipt verified".
4. The agent map showed the Tool Gateway → node `leased_job` edge and the node's grants.
5. Revoked the node in the UI. The running device got `403 node_revoked` on its next request (about 1 s)
   and stopped.

### Known limitations (Phase 6)

- The node polls every 2 seconds (configurable); there is no push channel. Job pickup latency is up to
  the poll interval.
- The server signing key is derived from `NEXUS_JWT_SECRET` unless `NEXUS_NODE_SIGNING_KEY` is set.
  Rotating either value means every device must pair again. There is no key-rotation flow yet.
- The device private key is stored unencrypted, owner-only on POSIX. On Windows it relies on the user
  profile's permissions. Hardware-backed keys (TPM or Secure Enclave) are not used.
- Only Python is supported for `code.run`, and the sandbox image (`python:3.12-alpine`) must already be
  pullable on the device.
- If a reverse proxy rewrites the URL path, device signatures fail, because the path is part of the
  signature. Point nodes at a URL whose path reaches the API unchanged (the Next.js `/api` proxy works).

## Phase 5 — Voice

| Area | Status | Notes |
|---|---|---|
| Voice sessions API (start, history, update, end, delete transcript), one active session per user | ✅ | `audio_retention` is always `none` |
| Transcript retention: keep / 30 days / delete at end, purged by the worker | ✅ | |
| Voice safety gate (deterministic, runs before the model) | ✅ | Read-back of sensitive requests and a draft-goal offer; voice can never approve; clarification for low confidence, confusable numbers, missing exact recipients and vague dates; negation respected; gated turns audited |
| Speech providers: browser (Web Speech API) and server (OpenAI-compatible STT/TTS) | 🟡 | Server adapters tested against simulated HTTP. **Never run against a real speech API** (no key here) |
| Browser speech **output**: sentence-by-sentence streaming TTS, captions, voice selection | ✅ | Verified in the browser pane: Thinking → Speaking (speechSynthesis active) → Ready, with speech starting before the reply finished streaming |
| Interruption (barge-in) | ✅ | Verified in the browser: Interrupt stops speech immediately, the stream is cancelled server-side, and the partial reply is saved as "(interrupted)" |
| Browser speech **input**: push-to-talk (button or Space), hands-free with indicator, live partial transcript | 🟡 | **Not verified end to end.** The test browser blocks the microphone. Verified there: the permission-denied path shows a clear message and the state recovers. Needs a manual test on a real browser with a microphone |
| Server speech input: MediaRecorder + energy-based VAD auto-stop | 🟡 | Implemented. VAD energy function unit-tested. Not run with a real microphone |
| Voice states (idle, listening, thinking, speaking, muted, reconnecting, error, ended) | ✅ | State-machine unit tests |
| Reconnection of the chat stream with backoff | 🟡 | Implemented; not exercised by an automated test |
| Microphone / output device selectors | 🟡 | The microphone choice applies to server STT; the output choice (`setSinkId`) applies to server TTS. Browser providers always use the system default (a browser limitation, noted in the UI) |
| Bug fixes found while testing | ✅ | Chat-socket race when a client disconnects mid-reply (existed since Phase 2); a remount froze the voice state; a mic error blocked the next typed turn; speech leaked after an interrupt; labels showed only the first underscore replaced |

### Test results (2026-12-19)

- Backend `pytest`: **169 passed**, 0 failed (two consecutive full runs)
  - unit: 67, including 31 voice-safety tests (misheard amounts, teens vs tens, spoken email addresses,
    recipients never guessed, relative dates, negation, approval attempts, confidence thresholds)
  - integration: 76, including 13 voice tests (sessions, retention, gate over the WebSocket, model never
    called for gated turns, approvals untouched by voice, STT/TTS adapters, input validation)
  - security: 26
- Frontend: `vitest` **17 passed** (7 new: chunker, state machine, speech queue and barge-in, VAD),
  `eslint` clean, `next build` succeeded

### How to verify speech input yourself

1. Open http://localhost:3000/app/voice in Chrome or Edge, start a push-to-talk session, and allow the
   microphone.
2. Hold the button and say "What can you do?". The live transcript should appear, then a spoken reply.
3. Say "Send fifty dollars to John tomorrow". NEXUS should ask whether you meant 50 or 15, for John's exact
   address and for the exact date, and nothing is sent.
4. Say "Approve it". NEXUS should refuse, because voice can't approve.

### Known limitations (Phase 5)

- The voice safety analyzer is rule-based English. Other languages get only the confidence and approval
  checks.
- Browser recognition in Chrome and Edge sends audio to the vendor's cloud service. The UI and docs say so.
- There's no wake word; hands-free mode re-arms the microphone only after each reply.

## Phase 4 — Frontend: agent map, knowledge, research, notifications

| Area | Status | Notes |
|---|---|---|
| Interactive agent map (SVG) from live data | ✅ | Layered layout, policy gate drawn distinctly and as the only path to the tool gateway, counts per edge, animation for running and waiting work. Inspector shows status, current task, workload, heartbeat, stats, tools and recent edge activity |
| Map filters (active only, connection kind, cloud/local) and Table view | ✅ | Nodes and edges are reachable by keyboard and labelled for screen readers. Animation is turned off when the system's reduced-motion setting is on |
| Map API: structural edges + live delegation, verification and tool-request/execution edges | ✅ | Tested: there is never a direct agent → gateway edge |
| Memory API: create, list/search, correct, delete, delete-all-mine, export (JSON), retention + purge, private vs shared | ✅ | Every action is audited |
| Secret guard for memory and documents | ✅ | Refuses passwords, API keys (Anthropic, AWS, GitHub, Slack), private keys, JWTs and card numbers. Pattern-based, so it can miss secrets or flag harmless text |
| Knowledge documents (text up to 1 MB), keyword search across memories and documents | ✅ | Filtered by workspace and visibility before ranking. **No semantic (embedding) search yet** |
| `search_knowledge` tool (T0) for agents, using the goal owner's visibility | ✅ | Test: another member's private memories never reach the agent |
| Research page: start a research goal (optional starting URLs), list every fetched source, research reports | ✅ | `GET /api/v1/research/sources` |
| Knowledge Base page: search, memories (add, correct, delete, export, delete all), documents (load file or paste, view, delete) | ✅ | |
| Approval notifications: toast, nav badge, `(n)` in the tab title | ✅ | In-app only; no email or push notifications |
| One shared live-events WebSocket per tab | ✅ | Pages used to open one each |
| Polish: map scrolls sideways when narrow, small file sizes shown in bytes, explicit input labels, risk badges keep their size | ✅ | |

### Test results (2026-12-19)

- Backend `pytest`: **125 passed**, 0 failed
  - unit: 36
  - integration: 63 (12 new knowledge/memory/research/map tests)
  - security: 26
- Frontend: `vitest` **10 passed** (3 new map layout/grouping/filter tests), `eslint` clean, `next build`
  succeeded
- Browser end to end, with a throwaway local test server as the model:
  - started a research question from the Research page
  - when the agent's T3 request arrived: a toast, an Approval Center badge of 1 and "(1)" in the tab title
  - the map showed amber (awaiting approval), red (denied email) and green (done) paths
  - clicking the amber edge listed both delete requests (one earlier one succeeded, one waiting)
  - knowledge search found the seeded document
  - a fake API key was refused when saving a memory
  - rejecting the approval cleared the badge and the tab title live

### Known limitations (Phase 4)

- Search is keyword-based; there are no embeddings or pgvector yet.
- Only text documents are supported (no PDF or Word extraction yet).
- The map layout is fixed by layer (no dragging or zooming). With many agents per layer, labels are
  shortened.
- The live Claude call and real SMTP are still unverified on this machine.

## Phase 3 — Security: tools, policy gate, approvals

| Area | Status | Notes |
|---|---|---|
| Tool registry (name, description, input/output schemas, permissions, risk tier, timeout, approval rules, logging) | ✅ | 4 real tools. `GET /api/v1/tools`; mirrored to the `tools` table |
| `web_fetch` (T0) with SSRF protection | ✅ | http/https on ports 80/443 only, public IPs only, re-checked on each redirect, 2 MB / 15 s limits, scripts stripped. Live-fetched example.com in the browser |
| `save_draft` (T1) · `delete_document` (T3) | ✅ | Idempotent drafts. Deletion needs approval plus re-authentication |
| `send_email` (T2) over SMTP | 🟡 | Approval → send path tested against a simulated SMTP server. **Not sent through a real SMTP server.** If SMTP isn't set up the tool is denied and nothing is sent |
| Deterministic policy engine (9 ordered rules) | ✅ | Kill switch, registered tools only, per-agent allowlist in code, agent enabled, schema-checked arguments, goal owner's permissions, integration set up, tool-call budget, tier |
| Approvals tied to an exact-payload SHA-256 hash | ✅ | The client must send back the hash it reviewed. The gateway recomputes it before running. Tampering voids the approval. Single use. A policy-version bump voids outstanding approvals |
| Expiry (24 h for T2, 1 h for T3), rejection, separation of duties, step-up for T3 | ✅ | Members can't approve. Approvers need the tool's own permission. Agents have no route to approve anything |
| Agent tool loop with pause/resume (`awaiting_approval`, state saved in `task.state`) | ✅ | Rejected or expired calls are reported to the agent, which carries on without them |
| Idempotent side effects · "outcome unknown" when cut off mid-call | ✅ dedupe · 🟡 crash path | Crash-during-send handling is implemented but has no test that kills the process |
| Kill switch (`/api/v1/system/kill-switch`, Settings → Emergency stop) | ✅ | Stops leasing and denies all tools; owners and operators only |
| Auditor agent → goals reach **verified** only when the audit passes | ✅ | The audit sees step outputs plus the recorded tool log |
| Audit trail: policy.decision, approval.requested/approved/rejected/expired/invalidated, tool.execute, system.kill_switch | ✅ | |
| Live approval events on `/ws/events` | ✅ | |
| Web: Approval Center (pending and history, exact arguments, hash, risk badge, expiry, note, password for T3), tool calls in task timelines, kill switch, Overview count | ✅ | Verified in the browser (see below) |
| Bug fix: timestamps from SQLite were sent without a timezone, so times displayed in the wrong zone | ✅ | New `UTCDateTime` column type plus a regression test |

### Test results (2026-12-19)

- Backend `pytest`: **113 passed**, 0 failed
  - unit: 36 (includes 15 SSRF/web_fetch tests)
  - integration: 51
  - security: 26 (includes 17 new tool/approval tests)
- New security tests cover:
  - a T2 call waits for approval and runs once
  - a mismatched review hash returns 409
  - changing the arguments after approval means no email is sent
  - rejection and expiry
  - who may approve: member 403, operator OK; an operator approving T3 gets 403
  - a T3 call without the password or with a wrong one returns 401
  - unregistered or non-allowlisted tools and bad arguments are denied and never create an approval
  - a goal owner without permission can't have agents send
  - an integration that isn't set up is denied, not faked
  - the kill switch
  - injected web-page text can't escalate
  - identical calls are deduplicated
  - a failed audit leaves the goal unverified
  - approvals are isolated between workspaces
- Frontend: `vitest` 7 passed, `eslint` clean, `next build` succeeded
- Browser end to end, with a throwaway local test server playing the model, scripted to call tools:
  - research live-fetched example.com (T0, allowed)
  - communications' email was denied because SMTP isn't set up, and no approval was requested
  - operations' delete went to the Approval Center as T3 and was approved with password re-entry
  - the step resumed, then the final report and an auditor pass: goal **verified**
  - history shows the approval as consumed, with the reviewer's note

### Known limitations (Phase 3)

- **The live Claude call is still unverified**: there's no `NEXUS_ANTHROPIC_API_KEY` here. The structured
  step format for tool use has only been run against test doubles and the local test server.
- There's no web *search* tool (it would need a search API key); research can only read URLs it already
  knows.
- DNS rebinding is narrowed (each hop is resolved and checked) but not eliminated: the HTTP client resolves
  the host again when it connects.
- The Security & Policy agent is advisory only. Enforcement is deliberately deterministic code.
- The auditor is itself a model. A lenient model could pass weak evidence (the browser test server always
  passes). Its prompt requires a successful tool record for any claimed action.
- Approvals have no notifications outside the app (email or push) yet.

## Phase 2 — AI core

| Area | Status | Notes |
|---|---|---|
| Common interface for AI providers (`nexus/ai/providers.py`) | ✅ | generate + stream, structured JSON output, typed errors (not configured / transient / refusal / invalid output) |
| Anthropic Claude adapter (official SDK, `claude-opus-5-5`) | 🟡 | Request shape, streaming, refusal and auth errors tested against a simulated HTTP transport. **Not yet run against the live API**: no key on this machine |
| OpenAI-compatible and local adapters | ✅ | Tested with a simulated transport. Also run end to end in the browser against a local test server |
| No fake answers when unconfigured | ✅ | Chat returns 503 `provider_not_configured`. Goals fail once with a clear message (no retry) |
| 8 agents (orchestrator, research, business, operations, developer, communications, data analyst, security & policy) + auditor (Phase 3) | ✅ | Each has a single role, output schema, model settings, limits and a tool allowlist (allowlists added in Phase 3). Definitions live in code; only the owner can edit settings |
| Orchestrator planning, validated server-side | ✅ | Max 8 steps. Assignable agents only, no forward or circular dependencies, no duplicates. Invalid plans are retried and then fail |
| Clarifying questions → blocked → answer → re-plan | ✅ | |
| Plan review before execution (on by default, per goal) | ✅ | |
| Task state machine (queued, planning, planned, running, awaiting_approval, blocked, retrying, completed, verified, failed, cancelled) | ✅ | Every state change is checked on the server and writes an immutable TaskEvent |
| Leases, expired-lease recovery, limited retries with backoff and jitter, idempotency keys | ✅ | Atomic claiming works on SQLite and PostgreSQL. A worker whose lease was lost can't write results |
| Cancellation (cascades to dependent tasks) · goal pause/resume/cancel · task retry | ✅ | |
| Parallel execution of independent steps, dependency gating | ✅ | |
| Final report with honest success-criteria check | ✅ | Since Phase 3 the auditor's check decides whether a goal is **verified** |
| Worker: embedded (dev) or `python -m nexus.worker` | ✅ | Standalone process verified in Phase 8 (Playwright on PostgreSQL + Redis); not yet run under Docker |
| Persistent conversations (private to their owner) | ✅ | |
| WebSockets: `/ws/chat` (streaming, Stop) and `/ws/events` (task + agent status) | ✅ | Single-use 60-second tickets, Origin check, session-revocation check. Work through the Next.js proxy (verified in the browser) |
| Agent status, stats, executions, settings API; agent map API from live task data | ✅ | The interactive map **visualization** is Phase 4 |
| Prompt-injection boundary: content from users and other agents is wrapped in `<untrusted_data>` | ✅ | Wrapped content can't close its own tag. This is a mitigation, not a guarantee |
| Web: Chat (streaming, Stop, "Run as goal"), Projects (create goal), goal detail (live plan, step outputs, timelines, retry/cancel, clarifications, final report), Agent Center, Task Manager, real data on Overview | ✅ | Verified in the browser: chat stream → goal → plan review → 3 steps (one waiting for two others) → report, all updating live |

### Test results (2026-12-19)

- Backend `pytest`: **80 passed**, 0 failed
  - unit: 21
  - integration: 50 (auth 13, chat 8, health/migrations 6, orchestration 12, task engine 11)
  - security: 9
- Frontend: `vitest` **7 passed**, `eslint` clean, `next build` succeeded (TypeScript clean)
- Browser end to end (dev servers):
  - Without a provider: chat shows the configuration error, and the user's message is kept.
  - With a local OpenAI-compatible **test server** (a throwaway script outside the repo): streaming chat →
    Run as goal → planning → plan review → approve → research and operations steps in parallel, then
    communications → final report. Agent stats and task timelines were correct throughout.

### Known limitations (Phase 2)

- **The live Claude call is unverified.** Set `NEXUS_ANTHROPIC_API_KEY`, then send one chat message and run
  one goal to confirm.
- The Next.js dev server warns about "instant navigation" because `/app` pages wait for the client-side
  session check. Each page opts out with `export const instant = false`.
- The event feed polls the database every second for each open socket. That's fine for small teams; a
  Redis pub/sub fan-out is planned for scale.
- Chat history sent to the model is limited to the last 40 messages (no summarization yet).
- The dev database holds a demo goal and chat created with the test server. Its contents are labelled
  `[STUB MODEL]`.

## Phase 1 — Foundation (complete)

| Area | Status | Notes |
|---|---|---|
| Config, JSON logging with redaction, error envelope | ✅ | Production refuses unsafe settings |
| Database models (all required entities) + Alembic migrations (0001–0003) | ✅ | Tests run on the migrations; a test checks they match the models |
| Append-only audit log and task events | ✅ | ORM guard; PostgreSQL trigger verified on PostgreSQL 18 in Phase 8 |
| Bootstrap, login, refresh rotation, logout, sessions, CSRF, rate limiting | ✅ | Redis-backed rate limiting verified against Redis 8 in Phase 8 |
| RBAC (owner, operator, member; 27 permissions incl. 4 tool permissions + kill switch), tenant isolation | ✅ | |
| Health checks (database, Redis, LLM) | ✅ | |
| Web: login/bootstrap, app layout, Overview, Activity Logs, Settings | ✅ | |
| Dockerfiles + Compose (postgres, redis, api, worker, web), CI workflow | ✅ | Built and smoke-tested in CI since the Business Operations update (see the Phase 8 table) |

Still open from Phase 1: there is no API for custom roles yet (OIDC sign-in was added in Phase 8).

## Phase overview

| Phase | Scope | Status |
|---|---|---|
| 6 — Hybrid | Local node enrollment, signed leased jobs, path sandbox, revocation | ✅ (see above) |
| 7 — Integrations | Connector framework, encrypted credentials, setup/permission screens, SMTP, web search, GitHub, Slack | ✅ (see above) |
| 8 — Production | PostgreSQL/Redis verification, Playwright E2E, CI, security hardening, monitoring, Automations, semantic search, OIDC | ✅ (see above; pgvector and OAuth connectors remain) |
