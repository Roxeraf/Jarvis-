# Verification

State of 26 December 2026, on Linux with Python 3.14, Hermes Agent 1.1.1 (`4f198968`) and Claude Code 2.1.358.

## Acceptance checks

| # | Check | Result | Evidence |
| --- | --- | --- | --- |
| 1 | A request reaches Hermes | **Verified with real Hermes**, scripted model | `test_request_job_and_evidence` |
| 2 | Work is accepted durably with a stable job ID | **Verified** | `test_crash_of_jarvis_during_a_job` |
| 3 | Repeated dispatch creates no duplicate | **Verified** | same test, and `test_jobs.py` |
| 4 | A simulated worker proves queue, status and restart | **Verified with real Hermes** | `test_live_hermes.py` |
| 5 | Claude Code completes a task in a test repository | **Not done.** No signed-in account was available | adapter tested against a stand-in |
| 6 | Test results and commit are visible, failures stay failures | **Verified** | `test_failed_tests_are_a_failed_job`, `test_web.py` |
| 7 | Closing the client loses nothing | **Verified in Chromium** | `test_web.py`, `test_events.py` |
| 8 | Voice can be tested without credits | **Verified** | `test_voice.py`, simulated call in the client |
| 9 | No access across clients, contexts or repositories | **Verified** at the API | `test_security.py` |

"Scripted model" means that `tests/mock_model.py` stood in for the language model. Hermes itself, its sessions,
tools, plugin loading and Kanban board were real.

## Test runs

```
tests/test_live_hermes.py                                   4 passed in 121.07s
tests/test_jobs.py tests/test_chat.py                       23 passed in 32.04s
security, events, workers, voice, cli and web               31 passed in 28.27s
ruff check .                                                All checks passed!
```

The live test creates a new Hermes home, starts Hermes and JARVIS as separate processes, kills JARVIS with
`SIGKILL` during a job, and stops Hermes while a message is waiting.

## Not verified

- A real language model, a real Claude Code job, a real Codex review and a real Fish call. Each needs an account.
  The command-line options were checked against the installed programs, and the Fish messages against its
  documentation.
- How well a real model chooses projects, words tasks and judges evidence.
- Phone access through a private network, a call with a real microphone, macOS and Windows.

## Known limits

- Tests of a project run with your user's rights and are not sandboxed.
- A job starts over after a crash. It does not continue where it stopped.
- The Hermes plugin SDK is a beta and may change with an update.
- Workers run only on the computer that runs JARVIS.
