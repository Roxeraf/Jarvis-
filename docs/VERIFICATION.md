# Verification

State of 29 December 2026 for v0.2 and the redesign that followed, with Hermes Agent 1.1.2 (`d8778557`). Linux means a container with Python 3.14 and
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
| Hermes researches and creates a file without Claude or Codex | **Real model** | `test_hermes_works_alone_in_a_folder_of_its_own`, `test_hermes_works_in_the_background_with_web_and_files` |
| Hermes changes code in an isolated project and passes an independent check | **Real model** | `test_hermes_codes_in_a_clone_and_is_checked_by_jarvis` |
| Claude Code still works as a worker, also when the person names it | **Real model**, inside Seatbelt on a Mac | `test_live_claude.py`; whole jobs with stand-ins in `test_workers.py` |
| Hermes plans, Claude implements, Hermes judges | **Real model** | see "Real jobs", `test_workers.py` |
| A chosen route is kept, a forbidden one is refused | Stand-in for the model, real rules | `test_routes.py` |
| Files outside and secrets stay closed without a cooperating model | **Hostile programs** | `test_sandbox.py`, `test_hermes_cannot_leave_its_folder` |
| Cancelling, failed tests, restart, limits | Real Hermes, scripted model, and stand-ins | `test_cancelling_a_hermes_job_stops_the_run`, `test_a_crash_never_leaves_two_hermes_runs`, `test_tasks.py`, `test_routes.py` |
| Private and business stay apart; business login stays off | Rules tested, no business account used | `test_security.py`, `test_routes.py`, `test_cli.py` |

## Browser and computer use

| Check | State | Evidence |
| --- | --- | --- |
| Hermes opens pages, clicks and saves files with its browser | Real Hermes, real Chromium, scripted model, Linux and macOS | `test_the_browser_works_in_a_box_and_only_reaches_websites` |
| The browser and its Python see no keys, no gateway, no home network | **Hostile program** through the same test, and rules | the same, `test_browser.py` |
| Hermes sees and uses the screen only after the person agreed | Real Hermes, real `cua-driver`, scripted model, Linux with a virtual display | `test_the_person_agrees_before_programs_are_used` |
| Bounded Mode keeps a program closed that the person allowed | The same. A window of a listed program is seen, one of another program is refused | `test_bounded_mode_holds_below_an_approval` |
| Serious steps are asked, harmless ones are not, and a button with an unknown name is asked | Rules with examples in English and German, not a proof | `test_browser.py`, `test_chat.py` |
| Hermes reads a website in its browser and saves a screenshot | **Real model**, Mac | By hand: the version on python.org was right, 1 minute |
| Hermes sees the windows and types after approval on macOS | **Real model**, Mac | By hand. It could not start Safari, which led to `open_on_screen` |
| Data leaves the browser only after the person agreed | **Hostile requests** against the real proxy, local website; the question with real Hermes, scripted model | `test_browser.py`, the live browser test |
| `open_on_screen` takes only programs and websites | Rules; and by hand, it opened Safari with a website on the Mac | `test_browser.py` |
| The proxy checks certificates and holds back a POST on the open internet | By hand on the Mac | Four false certificates and two POST requests refused, three large pages fine |

## Approvals and the web client

Hermes was a stand-in in these tests, unless the table says otherwise. The gateway, its database, HTTP and Chromium were real.

| Check | Evidence |
| --- | --- |
| Approve once, decline and 30 minutes, from the tap to what Hermes is told; ending a permission early | `test_web.py`, `test_approvals.py`; with real Hermes and a scripted model `test_live_hermes.py` |
| An action that changed is not approved, by a stale page or a quick second tap | `test_an_action_that_changed_must_be_read_again`, `test_approvals.py` |
| Two devices that answer in the same moment make one decision, and Hermes gets one answer | `test_two_devices_make_one_decision` |
| Unknown and withdrawn questions, a lost answer, a restart in the middle of a decision | `test_approvals.py`, `test_tasks.py` |
| Another context is shown as a number only, and a device without rights to it learns nothing | `test_contexts_stay_apart` |
| The page catches up after a lost connection and a restart of the gateway | `test_the_page_catches_up_after_a_lost_connection` |
| No findings of axe-core (WCAG 2.2 AA and best practices) on 8 views and the sign-in, in light and dark, on a phone and on a desktop; nothing wider than the screen; targets of 40 pixels or more on the phone | `test_every_view_is_accessible_and_fits` |
| A decision with the keyboard alone, with a visible focus | `test_the_keyboard_alone_is_enough` |

Automatic checks find only a part of all barriers. Nobody has used the new client with a screen reader yet, and it ran in
Chromium with the size of an iPhone, not in Safari on a real one.

## Identity, memory and follow-ups

Real Hermes 1.1.2 and the real fact store, on Linux, with a **scripted model** and an invented person
(`tests/test_live_memory.py`), unless the table says otherwise. The scripted model writes down every request, so these tests show what a model
gets to know. They do not show how well a real model follows its instructions.

| Check | Evidence |
| --- | --- |
| The same identity in a new and a resumed conversation, after a change of the model, in a background task and in a coding job | `test_one_identity_everywhere` |
| A correction replaces the old fact, and the next conversation gets the new one | `test_a_correction_replaces_the_old_fact` |
| A question about something else brings none of the facts into the request, only the short core of the profile | `test_only_what_matters_reaches_a_conversation` |
| A conversation of a project finds its earlier decision, and finds nothing for an unknown name | `test_a_new_task_finds_earlier_decisions_of_its_project` |
| Private memory is not in the business context, and Hermes cannot open other profiles or the files | `test_contexts_do_not_know_each_other`, `test_only_the_clients_of_a_context_reach_its_memory` |
| Reading, correcting and deleting, also after somebody else changed the entry. A deleted fact is gone from the database file | `test_the_person_sees_corrects_and_deletes`; in the browser `test_the_person_sees_corrects_and_deletes_memory` |
| A background task cannot store a "permission" in facts, notes or skills | `test_nothing_but_the_person_changes_memory` |
| A stored permission changes nothing: a job, and data for a website, still wait for the person | `test_a_remembered_permission_allows_nothing` |
| A coding job gets neither profile nor facts | `test_a_coding_job_never_sees_personal_memory` |
| A reminder returns once to its conversation, through the real scheduler of Hermes | `test_a_follow_up_comes_back_to_its_conversation` |
| Limits, quiet hours and silent follow-ups | Stand-in for Hermes: `test_followups.py`, `test_a_silent_follow_up_leaves_no_trace` |
| A call that ends does not stop a task, and a voice cannot approve more than before | Unchanged, `test_voice.py` |
| No private file, no key and no private word in the repository | `test_no_private_file_is_tracked`, with a private word list for the last one |

## Attempts to break out

`tests/test_sandbox.py` starts programs in a box that read gateway secrets, the database, Hermes keys and a file outside
of the job, directly, through links and through `..`; write and delete outside; change the `.git` folder of a clone; look
at and stop other processes; and connect to a local port. A git filter planted in a clone does start, but cannot leave the
box. The live test repeats the file, secret, environment and network attempts through Hermes' own tools.

The Mac runs found two real gaps, both closed and tested. A boxed program could read and write terminal windows of the
same account (closed before v0.2 was merged). And v0.2 as merged let a boxed program ask the kernel for the arguments and
the environment of the person's other programs, where keys may stand. `ps` was blocked, but not the kernel call behind it.
Run `jarvis hermes setup --force` after the update, because Hermes uses its own copy of the profile.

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

Four more jobs followed on 29 December 2026 with v0.2 on the Mac, each at the first attempt:

| Request | Worked | Checked by JARVIS | Time |
| --- | --- | --- | --- |
| Find the current Python version and write it to a file | Hermes alone, no job | The version was right | 36 s |
| A small function, "do it yourself" | Hermes | 2 of 2 tests on a clean clone | 46 s |
| A small function, "with Claude Code" | Claude Code | 6 of 6 tests | 28 s |
| Hermes plans and judges, Claude implements | Both | 4 of 4 tests | 32 s |

Claude Code estimated the last two at $0.06 and $0.07; it used a subscription. No API cost was recorded. In the first
job Hermes named the download page as its source although it could not open it and only had search results.

## Test runs

```
                                   Linux        Mac
real Hermes 1.1.2, scripted model  16 passed    16 passed
all other tests                    151 passed  153 passed
real Claude Code in the sandbox    -            1 passed
```

The 16 live tests on Linux belong to the commit before the fix below. The web test and the computer use test ran on Linux only, the test of the macOS kernel call on the Mac only. The real Claude Code run on the Mac belongs to an earlier commit of this version.

On the Mac, commit `70beb83` could not open any https website: Hermes replaces Python's class for encrypted
connections while its gateway runs, and the tests before had not loaded a real https website inside of it. The version
was taken back there. With the fix, Wikipedia, python.org and a news page loaded inside of the real gateway on the Mac
in 1 to 2 seconds each, an expired certificate was refused, and a form was held back (scripted model). `JARVIS_TEST_INTERNET=1` adds a live test for it, which needs the internet.

The table belongs to v0.2. After the redesign, on Linux only: 17 of 18 live tests with real Hermes and a scripted model
passed, among them the two for the screen (one was skipped, because it needs the open internet), and 217 other tests
passed, 20 of them in a browser.

After identity, memory and follow-ups, on Linux only: 28 live tests with real Hermes and a
scripted model passed (3 skipped: two for the screen and one that needs the open internet), and 256 other tests passed, 22 of them in a browser.

On 29 December 2026 the Mac was updated to `b1c700d`, with the new client, the plugin, the character and the memory. Checked
there with the real model: an https page in JARVIS' browser, recalling, correcting and forgetting facts, a reminder, a
card for the screen and one for a form (both declined), and the pages of the client in Chromium. Safari, a real phone and
the end of a 30-minute permission were not checked.

On 30 December 2026 JARVIS became a background service there. launchd brought it back 27 seconds after `jarvis up` or one
Hermes gateway was killed shortly after its start, and 5 seconds after a kill later on, always with one set of processes
and the same conversations and memory. Loading the service again, which is what macOS does at login, took 3 seconds. Under
launchd the real model read an https page in the browser, a card for the screen appeared (declined), and Claude
Code was signed in. A real restart, waking from sleep and an approved step on the screen were not checked under the service.

## Measured with a real model

On 29 December 2026 JARVIS solved 27 practice tasks in the browser and 36 in a practice form on the screen of the Mac, all
of them correctly. The numbers, the limits and how to repeat them are in [benchmarks/README.md](../benchmarks/README.md).
The finished version, with the approvals since PR 8, the memory and larger steps, then solved 18 of 19 desktop runs there,
with one question each. The wrong entry had one space too many, and JARVIS did not notice it. The instructions were corrected
after that, and the last 10 of these runs were right. Names for clicks at a bare position work on Linux and on the Mac, with the
real Hermes and a scripted model.

## Not verified

- Whether a real model keeps the character over many conversations, stores the right things with the right origin, and stays silent
  when a follow-up finds nothing. On the Mac only the few checks listed above ran.
- A spoken follow-up in a real call.
- Background tasks with a real model. Forms on real websites, and clicking in a real program other than the practice form.
- Names for clicks at a bare position with a real model. It used the numbers of the controls in all of the last 19 runs.
- A real Codex review and a real Fish call. The Codex options were checked against the installed program, and the
  Fish messages against its documentation.
- How reliably a real model words tasks and judges evidence. There are six real jobs so far, and 82 short measured tasks.
- Phone access through a private network, a call with a real microphone, and Windows.

## Known limits

- See the limits of the isolation in [ARCHITECTURE.md](ARCHITECTURE.md#isolation).
- A job starts over after a crash. It does not continue where it stopped.
- The Hermes plugin SDK is a beta and may change with an update.
- Workers run only on the computer that runs JARVIS.
