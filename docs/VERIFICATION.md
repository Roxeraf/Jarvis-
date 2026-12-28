# Verification

State of 28 December 2026. Tested on Linux with Python 3.14 and Claude Code 2.1.358, and on a Mac
with Claude Code 2.1.281. The live test passed with Hermes Agent 1.1.1 on Linux and 1.1.2 (`d8778557`) on both.

## Acceptance checks

| # | Check | Result | Evidence |
| --- | --- | --- | --- |
| 1 | A request reaches Hermes | **Verified with real Hermes**, scripted model | `test_request_job_and_evidence` |
| 2 | Work is accepted durably with a stable job ID | **Verified** | `test_crash_of_jarvis_during_a_job` |
| 3 | Repeated dispatch creates no duplicate | **Verified** | same test, and `test_jobs.py` |
| 4 | A simulated worker proves queue, status and restart | **Verified with real Hermes** | `test_live_hermes.py` |
| 5 | Claude Code completes a task in a test repository | **Verified with a real model** | see below |
| 6 | Test results and commit are visible, failures stay failures | **Verified** | `test_failed_tests_are_a_failed_job`, `test_web.py` |
| 7 | Closing the client loses nothing | **Verified in Chromium** | `test_web.py`, `test_events.py` |
| 8 | Voice can be tested without credits | **Verified** | `test_voice.py`, simulated call in the client |
| 9 | No access across clients, contexts or repositories | **Verified** at the API | `test_security.py` |

"Scripted model" means that `tests/mock_model.py` stood in for the language model. Hermes itself, its sessions,
tools, plugin loading and Kanban board were real.

## Real jobs

On 28 December 2026 a real model (through Hermes) proposed one job for a disposable repository. The
person approved it in the browser, and Claude Code finished it in about 30 seconds. JARVIS ran the tests on a clean
clone: exit code 0, 3 tests. The new tests fail on the old code, as they should.

The job still ended as `needs_attention`. Hermes had asked the worker to run tests before and after the change,
which it is not allowed to do, and then rejected the result because that output was missing. The tool description
and the question to Hermes now state these limits.

A second real job on the same day ran through to `succeeded` in about 30 seconds: 3 tests passed on the clean clone and
Hermes accepted the evidence. Claude Code estimated it at $0.06; it used a subscription.

## Test runs

```
tests/test_live_hermes.py                                   4 passed in 135.46s
tests/test_jobs.py tests/test_chat.py                       24 passed in 36.03s
security, events, workers, voice, cli and web               31 passed in 35.40s
ruff check .                                                All checks passed!
```

The live test creates a new Hermes home, starts Hermes and JARVIS as separate processes, kills JARVIS with
`SIGKILL` during a job, and stops Hermes while a message is waiting.

## Not verified

- A real Codex review and a real Fish call. The Codex options were checked against the installed program, and the
  Fish messages against its documentation.
- How reliably a real model words tasks and judges evidence. There are two real jobs so far.
- Phone access through a private network, a call with a real microphone, and Windows.

## Known limits

- See the limits of the isolation in [ARCHITECTURE.md](ARCHITECTURE.md#isolation).
- A job starts over after a crash. It does not continue where it stopped.
- The Hermes plugin SDK is a beta and may change with an update.
- Workers run only on the computer that runs JARVIS.
