# Architecture

```
web client ─┐                        ┌─ Hermes, private   (own home, port, key, memory)
iPhone app ─┼─ JARVIS gateway ───────┤
(planned)   │   │                    └─ Hermes, business  (own home, port, key, memory)
            │   ├─ SQLite: messages, jobs, evidence, approvals, events
            │   ├─ job engine ── Claude Code, tests, Codex
            └───┴─ voice session ── simulated or Fish Duplex
```

Hermes is the only agent. The gateway decides nothing about content. It stores, checks and enforces.

| Module | Responsibility |
| --- | --- |
| `chat.py`, `hermes.py` | Stored messages, delivered to the Runs API once |
| `jobs.py`, `workspace.py`, `process.py` | Job states, isolated clones, child processes |
| `workers/` | Claude Code, Codex, simulated |
| `voice/` | `VoiceProvider`, simulated, Fish; the rules of a call |
| `api.py` | HTTP, events, WebSocket, sign-in |
| `integrations/hermes/` | `SOUL.md` and the Hermes plugin with five tools |

## Messages

A message is stored before the client gets an answer. It then becomes one Hermes run, with the message id as
idempotency key. If the gateway stops, it looks the run up again. If Hermes is down, the message waits.

## Jobs

`awaiting_approval → queued → implementing → testing → reviewing → evaluating → succeeded`

Other ends are `needs_attention`, `failed` and `cancelled`.

- The pair of context and request key is unique, so a repeated request returns the same job.
- Failed tests give the worker one repair round. After that the job is `failed`.
- After a crash, leftover worker processes are stopped, and the job starts again from a clean clone, at most
  `max_attempts` times.
- No test command, no commit, an unavailable reviewer or an unclear verdict never end in `succeeded`.
- Conversations and calls only refer to jobs. Closing them stops nothing.
- The Hermes Kanban card follows the job. The gateway's ledger is the authority, because it holds the evidence.

## Security rules

- Private and business use separate Hermes processes, homes and keys. A client token lists its contexts, and
  everything outside them looks as if it does not exist.
- Hermes gets the tools `jarvis`, `memory`, `session_search`, `skills` and `todo`. It has no shell or file access.
- The token of the Hermes plugin can start a job only while Hermes answers a live message, and can never approve.
- Claude Code runs with file tools only, limited to the clone. Codex runs read-only.
- Workers and tests start with a reduced environment without API keys.
- Tokens are stored as hashes. The browser gets an `HttpOnly`, `SameSite=Strict` cookie. Origin and host are
  checked, and the content security policy allows no foreign or inline scripts.

Known gap: project tests are programs that run with your user's rights, and could read your files. A container or
a separate user account for tests should come before untrusted repositories.

## Voice

The provider supplies audio and transcripts; Hermes supplies every answer. Only a final, committed turn becomes a
message. Fish marks turns that are not meant for the assistant as an aside, and those start nothing. A pending
approval is accepted by voice only with a clear word such as "bestätigen" or "approve", after JARVIS has read
out the task to the end. A plain "ja" is not enough. Interrupting stops the speech, not the task. Lost connections are opened again.

## API for other clients

Send `Authorization: Bearer <token>`. All paths start with `/api/v1`. The gateway serves the full schema at
`/api/v1/openapi.json`.

| Path | Purpose |
| --- | --- |
| `GET /me`, `/status`, `/projects` | Rights, health and usage |
| `GET, POST /conversations`, `GET /conversations/{id}` | Conversations with messages and jobs |
| `POST /conversations/{id}/messages` | `{text, key}`. The key makes a repeat harmless |
| `POST /messages/{id}/stop`, `/steer` | Change a running answer |
| `GET, POST /jobs`, `GET /jobs/{id}` | Jobs with evidence and history |
| `POST /jobs/{id}/cancel`, `/steer`, `/retry` | Control a job |
| `GET /evidence/{id}` | One full test output, diff or log |
| `GET /approvals`, `POST /approvals/{id}` | `{approve: true}` |
| `GET /events?after=<id>` | Server-sent events with replay |
| `WS /voice?conversation_id=…` | Binary PCM16 at 24 kHz, JSON events |

An iPhone app in SwiftUI can use `URLSession` for all of this, keep its token in the Keychain, and store unsent
messages with their keys, as the web client does. CarPlay needs its own voice-first screens from Apple's
templates and an entitlement that Apple must grant. It should use the same voice endpoint, with short spoken
answers and no diffs or logs.
