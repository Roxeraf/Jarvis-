# Capability map

Checked on 26 December 2026 against Hermes Agent 1.1.1 by reading its documentation and running it. The live test was
repeated on 28 December with **1.1.2**, commit `d8778557d325ba4ad5c7da02ec9717c7e7b72e66`, which is now the tested version. The package on PyPI is
older (0.19.0), so install Hermes from the commit.

## Native in Hermes, used as it is

| Need | Hermes feature | Used by JARVIS |
| --- | --- | --- |
| Identity | `SOUL.md`, in every session and for every model | One JARVIS identity |
| Profile | `USER.md`, always known | Yes, for the short core |
| Facts that are recalled when they matter | One external memory provider. `holographic` from Hermes' catalog: a local SQLite store with origin, trust, history, correction and deletion | Yes, at the commit that was read and tested (`MEMORY_COMMIT` in `cli.py`). MIT licence, by a community author. It needs no account and no network |
| Notes | `memory` tool, `MEMORY.md` | Yes |
| Learning by itself | Memory and skill reviews every ten messages | Off. They store guesses of a model, and each costs a copy of the conversation |
| Sessions | Persistent sessions and session search | One session per conversation |
| Skills | Skills and the curator | Yes. Hermes can turn a validated workflow into a skill |
| Requests | Runs API: idempotency key, status, events, stop, steer | Every message is one run |
| Web research | `web` tools with the free search that needs no key | Yes |
| Files and shell | `file` and `terminal` tools | Yes, in the sandbox of the `jarvis-box` plugin |
| Sandbox | Terminal backends from plugins (`HostSandbox`) | Yes. Hermes' own backends need Docker or a remote service |
| Browser | `browser_exec` with Hermes' pinned Chromium, on macOS with the official build without windows | Yes, moved into a sandbox by the `jarvis-box` plugin. Hermes itself runs the Python of this tool unprotected |
| Programs and screen | `computer_use` with `cua-driver` | Yes, for one context, off by default. Asked for one step or for 30 minutes, and always for serious steps. It cannot start programs, so the plugin adds `open_on_screen` |
| Several steps in one call | One Python program for each `browser_exec`, `run_steps` and `program` of `computer_use` | Yes. A batch combines no approvals, Hermes asks for each step in it. Measured in [benchmarks](../benchmarks/README.md). On Linux it needs `xprop` and `xdotool` |
| Limits per tool call | Plugin hook before each call | Coding jobs get file and terminal tools only |
| Tool approvals | Runs API approvals | Yes, as decision cards. The gateway checks and limits every answer |
| Hard limit for programs | Bounded Mode: `computer_use.permission_mode` with a capability manifest | Yes, optional per context with `computer_use_manifest` |
| Work board | Kanban | Every job has a card |
| Models | Provider configuration, OpenRouter and others | Chosen per context with `hermes model` |
| Separation | One `HERMES_HOME` per installation | Private and business run as separate processes |
| Schedules | Cron and Jobs API | Yes, as the clock for reminders and follow-ups. The run itself uses no model |
| Subagents | `delegate_task` | Not used for coding, because they do not survive a restart |

## Needs an adapter, built here

| Need | What was missing | Adapter |
| --- | --- | --- |
| Accept work while Hermes is down | The Runs API accepts only when it is running | Message store in the gateway |
| Claude Code and Codex as workers | Hermes documents no finished path for external command-line workers | Worker adapters |
| Proof that work is done | A Kanban card records what the worker reports | Tests on a clean clone, stored evidence |
| Projects bound to approved repositories | No such rule | Project list in `config.toml` |
| Several clients with limited rights | One API key has full access | One token per device, limited to contexts |
| Reopen a client without a gap | Run events are not a lasting log | Event log with replay |
| Phone-like conversation | `realtime_voice` is false in the API | `VoiceProvider`, simulated and Fish Duplex |

| Memory that only the person can change | Hermes lets every session write | Hook before each tool call, and a question to the gateway |
| No personal memory in coding jobs | Hermes shows it to every session of a home | The plugin removes it from the request |
| See, correct and delete memory in an app | Hermes has this in its own terminal and desktop views, but not in the API server | One plugin command, used by `jarvis memory` and the page "Memory" |
| A reminder in the right conversation | The API server cannot receive the result of a scheduled job | `followups.py` reads the Jobs API and writes into the conversation |
| Limits for speaking first | Not in the scheduler | Quiet hours, a daily limit and an end, kept by the gateway |
| Start at login | `hermes gateway install`, for one gateway and without JARVIS | One launchd service for `jarvis up` on macOS (`jarvis service`) |

## Not supported yet

| Need | State |
| --- | --- |
| Native iPhone app | Planned. The API it needs exists. |
| CarPlay | Planned. Needs an entitlement from Apple and a voice-first design of its own. |
| Workers on other computers | Planned. Projects have a `node` field that only accepts `local`. |
| MCP servers | Hermes has them. Off, because each server brings its own rights. To be allowed one by one per context. |
| Native automations with a model (cron) | Hermes has them. Off, because such a run has no conversation and no approvals of JARVIS. Follow-ups cover reminders and checks. |
| Push notifications | A follow-up waits in its conversation until the client is open. |
| Fast decision models (TypeSafe Jev) | Hermes has community plugins for it. Off. Only an offline comparison is prepared, see [benchmarks](../benchmarks/README.md). If it is ever used, use such a plugin instead of own code. |
| `execute_code` | Hermes has it. Off, because its scripts start in a temporary folder and lose files. `python3` in the terminal does the same work. |

## Why there is no fork

All needs above are met through the Runs API, the plugin SDK, `SOUL.md`, documented configuration and the Kanban
command line. To update Hermes, install the new version, change `HERMES_VERSION` and `HERMES_COMMIT` in
`src/jarvis/__init__.py`, and run `tests/test_live_hermes.py` and `tests/test_live_memory.py`. The plugin SDK is still a beta (0.1.0), so that
test is the check that matters.
