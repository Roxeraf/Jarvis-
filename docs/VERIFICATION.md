# Verification

State of 28 December 2026 for v0.2, with Hermes Agent 1.1.2 (`d8778557`). Linux means a container with Python 3.14 and
bubblewrap. Mac means macOS 27 on Apple silicon with Seatbelt.

Four words are used strictly:

- **Real model**: a language model did the work, through a signed-in account.
- **Real Hermes, scripted model**: Hermes, its sessions, tools and plugins were real. `tests/mock_model.py` played the
  language model, so the path is proven, not the judgement of a model.
- **Stand-in**: a small program played Claude Code, Codex or Hermes.
- **Hostile program**: a test tried to break out by itself. No model had to cooperate.

## Acceptance checks for v0.2

| Check | State | Evidence |
| --- | --- | --- |
| Hermes researches and creates a file without Claude or Codex | Real Hermes, scripted model. A real web search and page fetch worked | `test_hermes_works_alone_in_a_folder_of_its_own`, `test_hermes_works_in_the_background_with_web_and_files` |
| Hermes changes code in an isolated project and passes an independent check | Real Hermes, scripted model | `test_hermes_codes_in_a_clone_and_is_checked_by_jarvis` |
| Claude Code still works as a worker | **Real model**, inside Seatbelt on a Mac | `test_live_claude.py`; whole jobs with stand-ins in `test_workers.py` |
| Hermes plans, Claude implements, Hermes judges | **Real model** with v0.1, before the sandbox. With v0.2 only stand-ins | see "Real jobs", `test_workers.py` |
| A chosen route is kept, a forbidden one is refused | Stand-in for the model, real rules | `test_routes.py` |
| Files outside and secrets stay closed without a cooperating model | **Hostile programs** | `test_sandbox.py`, `test_hermes_cannot_leave_its_folder` |
| Cancelling, failed tests, restart, limits | Real Hermes, scripted model, and stand-ins | `test_cancelling_a_hermes_job_stops_the_run`, `test_a_crash_never_leaves_two_hermes_runs`, `test_tasks.py`, `test_routes.py` |
| Private and business stay apart; business login stays off | Rules tested, no business account used | `test_security.py`, `test_routes.py`, `test_cli.py` |

## Attempts to break out

`tests/test_sandbox.py` starts programs in a box that read gateway secrets, the database, Hermes keys and a file outside
of the job, directly, through links and through `..`; write and delete outside; change the `.git` folder of a clone; look
at and stop other processes; and connect to a local port. A git filter planted in a clone does start, but cannot leave the
box. The live test repeats the file, secret, environment and network attempts through Hermes' own tools.

The Mac run found one real gap, now closed and tested: a boxed program could read and write terminal windows of the same
account.

By hand on the Mac, in a box: no access to the Keychain entry of Claude Code, no start of programs with `open`, no control
of other programs with AppleScript, no internet and no gateway port, no reading of the home folder.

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
                                   Linux        Mac
real Hermes 1.1.2, scripted model  14 passed    14 passed
all other tests                    87 passed    86 passed
real Claude Code in the sandbox    -            1 passed
```

The web test ran on Linux only. The real Claude Code run on the Mac belongs to an earlier commit of this version.

## Not verified

- The new Hermes routes (own work, background tasks, coding) with a real model.
- A real Codex review and a real Fish call. The Codex options were checked against the installed program, and the
  Fish messages against its documentation.
- How reliably a real model words tasks and judges evidence. There are two real jobs so far.
- Phone access through a private network, a call with a real microphone, and Windows.

## Known limits

- See the limits of the isolation in [ARCHITECTURE.md](ARCHITECTURE.md#isolation).
- A job starts over after a crash. It does not continue where it stopped.
- The Hermes plugin SDK is a beta and may change with an update.
- Workers run only on the computer that runs JARVIS.
