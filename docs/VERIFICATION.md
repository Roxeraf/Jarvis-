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

## Test computer through NVIDIA NOCA

NOCA's real, signed v0.0.2 controllers ran in a throwaway virtual machine with invented data. Hermes 1.1.2 was real, its
model was scripted (`tests/scripted_desk.py`). No Claude, no Codex and no model of NOCA took part.

| Check | State | Evidence |
| --- | --- | --- |
| Hermes reads a page, files a report in the browser, and JARVIS verifies the file | Real Hermes, real NOCA | `test_hermes_files_a_report_in_the_browser`: same SHA-256 on the machine, in the evidence and in Hermes' answer; the form was sent once |
| Hermes edits and saves a file in a desktop application | Real Hermes, real NOCA | `test_hermes_edits_a_file_in_a_desktop_application` |
| Unknown machine, missing right and a path outside the folder are refused | Real Hermes, real NOCA | `test_other_machines_and_rights_are_refused` and the browser test |
| Cancelling ends the command on the machine, later steps do not run | Real Hermes, real NOCA | `test_cancelling_stops_the_command_on_the_machine` |
| Release signature | Real release; forged and changed files as stand-ins | `jarvis noca fetch`, `test_only_the_signed_pinned_release_is_accepted` |
| Unknown outcomes are never repeated and block the machine, also after a restart | Stand-in for NOCA | `test_computer.py` |
| Other context, other conversation, each approval, limits, one session per machine | Stand-in for NOCA | `test_computer.py` |

Not checked: a real model in such a session, NOCA on Windows, macOS or arm64, a machine with normal speed, and the NOCA
Native worker, which is only a design. See [NOCA.md](NOCA.md).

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
real Hermes and real NOCA          4 passed     -
all other tests                    100 passed   86 passed
real Claude Code in the sandbox    -            1 passed
```

The Mac run is from before the NOCA integration, so it lacks those 13 tests. The web test ran on Linux only. In a busy
run the desktop test for NOCA failed once, because NOCA gave up reading a window; the job ended as `needs_attention`,
as it should. The scripted model now reads again, and the test passed. The real Claude Code run on the Mac belongs to
an earlier commit of this version.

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
