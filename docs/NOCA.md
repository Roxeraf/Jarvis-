# Test computers through NVIDIA NOCA

NOCA ([NVIDIA/NOCA](https://github.com/NVIDIA/NOCA)) gives programs a screen, a browser and a terminal on another
machine. JARVIS can use it as an optional backend. Hermes still does all the thinking: it chooses each step, and NOCA
carries it out and returns what it sees. NOCA asks no model.

This is off until `config.toml` names a machine. This version accepts only throwaway test machines with invented data.
Do not connect a work computer.

```
Hermes ── tool call ──▶ JARVIS gateway ── HTTPS, token, pinned certificate ──▶ NOCA controllers on the machine
(no address, no token)   (machine, rights, approval, limits, record)            (computer, browser, terminal)
```

Hermes' own web, file and terminal tools stay the first choice. They need no machine and run in the sandbox. A session
on a test computer is for work that needs a real browser or desktop.

## What was chosen

NOCA Lite lets another agent choose the steps. NVIDIA's own path for it is the `noca` program, which starts a Docker
sandbox and passes each step to three controllers on the target. That sandbox exists to contain the agent that chooses.
Here that agent is Hermes, which has no shell and no address for the machine, so the sandbox would add Docker and
nothing else. JARVIS therefore calls the documented routes of the unchanged controllers itself. No controller was
rewritten, and neither Docker nor the `noca` program is needed.

What JARVIS adds is what NOCA leaves to its caller: who may use which machine, approvals, limits, a record of each step,
the handling of unknown outcomes, a cancel that reaches the running command, and an independent check of the result.

## Set up a test machine

You need Linux x86_64 with QEMU, `cloud-image-utils`, root for the build, and a Chromium for Linux.

```sh
uv run jarvis noca fetch                                # pinned release, signature checked, into ~/.jarvis/noca
sudo tools/noca-vm/build.sh ~/noca-vm ~/.jarvis/noca/0.0.2-linux-x86_64 <folder with the chrome program>
tools/noca-vm/run.sh ~/noca-vm                          # keeps running; everything is discarded when it stops
```

The machine cannot open connections to the outside. Its controllers can be reached only from `127.0.0.1` of your
computer. It contains a hash of the token, not the token.

Then name it in `~/.jarvis/config.toml`:

```toml
[targets.lab]
name = "Test machine"
context = "private"                  # the only context that can see it
disposable = true                    # your statement that nothing on it matters. Required.
host = "127.0.0.1"                   # loopback or private addresses only
ports = { computer = 18000, browser = 18001, terminal = 18002 }
ca = "~/noca-vm/ca.pem"              # the only certificate that is accepted
capabilities = ["see", "control", "browser", "files", "terminal"]
ask_each = ["terminal"]              # each single use waits for you. This is the default.
folder = "/home/agent/work"          # the file tools work only here
max_operations = 60
max_minutes = 15
```

Put the content of `~/noca-vm/token` into `~/.jarvis/secrets.toml` as `target_token_lab = "…"`, then run
`uv run jarvis hermes setup` and start JARVIS again.

| Capability | Hermes can |
| --- | --- |
| `see` | List windows and read their controls |
| `control` | Press, select and fill in controls by name. No coordinates, no raw keys |
| `browser` | Open http and https pages, read, click, type, choose, scroll |
| `files` | Read and write text files in `folder` |
| `terminal` | Run commands |

## Rules

- **Approval.** A session is a JARVIS job. You see the machine, the rights, the limits, the result file and what it must
  contain, and nothing reaches the machine before your yes. What is in `ask_each` asks again for every use. Hermes cannot
  approve.
- **Scope.** A machine belongs to one context. For the other one it does not exist. Only the conversation that asked can
  use the session. Every refusal is recorded.
- **One at a time.** One session per machine and one step at a time.
- **Unknown outcomes.** Each step is written down before it is sent and is never sent twice. If the answer is lost, the
  step is `uncertain` and the machine accepts no other change, not even in a later session. Hermes has to look first and
  then record what it found. For a command, the machine's own exit record decides. If you rebuilt the machine, say so with
  `POST /api/v1/computers/<name>/rebuilt`.
- **Cancel.** It closes the session, stops Hermes' answer and ends the running command with all its children. NOCA's own
  cancel does not do this. Other steps cannot be stopped halfway. JARVIS waits up to 10 seconds and then marks them
  `uncertain`.
- **Restart.** A session never starts by itself again. It ends as `needs_attention`.
- **Proof.** JARVIS reads the result file itself and checks that it is new and has the agreed text. Only then the job
  ends as `succeeded`. The evidence has the file, its SHA-256, every step with its duration and, with the right `see`, a
  picture of the screen.

## Compatibility

Read from the source and the release of v0.0.2, checked on 28 December 2026. NVIDIA calls NOCA experimental.

| Part | Pinned or supported | Checked here |
| --- | --- | --- |
| NOCA | v0.0.2, commit `0807956d52a0da2664259973ceb5d1e9122dd00f` | Yes |
| Controllers, Linux x86_64 | X11 only, no Wayland | Yes, Ubuntu 24.04 in QEMU |
| Controllers, Linux arm64 | Signed release exists. `jarvis noca fetch --architecture arm64` | Signature rules only |
| Controllers, Windows x86_64 and macOS arm64 | NVIDIA provides them | No. JARVIS' terminal needs bash, so Windows would not work |
| JARVIS on macOS with a Linux machine | Only HTTPS is needed. `tools/noca-vm` builds x86_64, which is slow on Apple silicon | No |
| Hermes | 1.1.2, plugin tools | Yes |
| `noca` program, Docker, OpenShell 0.1.4, Cosign 3.1.3 | Needed for NVIDIA's own path and for the Native worker | No |

**Signatures.** The controller archive is signed with Ed25519. `jarvis noca fetch` checks signature, version,
platform, size, content and build commit against a key stored in this repository, before it unpacks anything. The key
comes from NVIDIA's repository at the pinned commit. The agent image for the Native worker is signed with Cosign, and
NVIDIA's instructions skip the public transparency log. That image was not downloaded or checked.

## Measured time

The test machine ran in QEMU **without** hardware virtualization, on 4 shared cores of a cloud container. That makes the
machine many times slower than a normal one, so read these numbers as an upper bound. Median, milliseconds:

| Step | Time | Runs |
| --- | --- | --- |
| Check the connection | 17 | 20 |
| Read a file / write a file | 19 / 22 | 20 each |
| List windows | 271 | 10 |
| Read the page | 2025 | 5 |
| Open a page | 1578 (first time in a session: 5900 to 7200) | 5 |
| Click or type on the page | 1800 to 3300 | 6 in jobs |
| Run a short command | 1000 to 2400 | 3 |
| Picture of the screen | 1140 | 5 |
| Read or use controls of a window | 10000 to 13600 | 13 |
| Cancel a running command, until the job had ended | 1900 | 1 |

The first line includes the network, TLS and the token check. Almost all other time is the emulated application itself.
Three limits of NOCA matter on slow machines. It gives up reading a window after about 10 seconds, which happened once in
three runs, when other tests kept the computer busy. Reading can simply be repeated. A window's `state_id` is valid for 30
seconds. And NOCA waits 30 seconds for its browser to start, which the test machine works around. Time for Hermes' model comes on top of each step and
was not measured, because the test used a scripted model.

## Limits

- NOCA's sandbox holds NOCA's own agent. It does not protect the target, and JARVIS does not either: a command or a
  click there has all the rights of the machine's user. That is why only throwaway machines are accepted.
- `folder` binds the file tools, not the terminal or the browser. A link inside the folder is followed.
- The user of the controllers can read the token's hash and the TLS key of the machine. Use a new token per machine.
- The packaged browser and terminal controllers listen on all network interfaces. Isolate the machine as `run.sh` does.
- NOCA starts its browser with settings that are weaker than a normal browser, and all sessions share one profile.
- NOCA runs one command at a time. A long command keeps later ones waiting, but files can still be read.
- NOCA's page text leaves out words of a single character, such as a quantity of `3`. In the test table these cells
  looked empty.
- An action that opens a modal window can keep the application from answering. In the test editor "Save As" blocked for
  30 seconds, and the dialog could not be read. "Save" for an existing file works.
- A page can contain text that tries to give Hermes orders. Hermes is told to treat it as data, but the real protection
  is that rights, limits and approvals are checked outside the model.
- Hermes reports what it found after an unknown outcome. JARVIS requires that it looked, but cannot judge the finding.
  The check of the result file does not depend on it.

## Design of the NOCA Native worker

Not built. This is the plan for tasks in which NOCA's own agent works alone. It stays a separate, optional worker beside
Claude Code, Codex and Hermes, and never the default.

**Shape.** A second runner, `noca-native`, with the same job states, approvals and evidence. It would be used only if a
person or Hermes names it and the target allows it with `native = true`.

```toml
[workers.noca_native]
enabled = false
contexts = ["private"]
max_jobs_per_day = 2
planning = "<provider>/<model>"      # no default. Without both routes the worker is not available.
general = "<provider>/<model>"
max_steps = 30                       # NOCA's default is 400
max_substeps = 20                    # per executor. NOCA's default is 400
max_model_requests = 120             # NOCA has no limit by default, so JARVIS requires one
max_minutes = 20
```

| Question | Decision |
| --- | --- |
| Where it runs | NOCA's agent image, pinned by digest and checked with Cosign, in the OpenShell sandbox of the `noca` program. The gateway starts that program. No model gets access to it or to Docker |
| Model routes | Only `noca/planning` and `noca/general` through NOCA's router on the host, which keeps provider keys out of the sandbox. JARVIS compares the active routes with `config.toml` before each start and refuses on a difference. No fallback |
| Budget | JARVIS writes the three limits before the start and holds the clock itself. NOCA counts requests, not tokens or money, so a spending limit has to be set at the provider |
| Start | `noca task start <sandbox> --task-id <job id> --query …` in sequential mode, one task per machine |
| Approvals | Never `--approve-tools`. A pending request of NOCA becomes a JARVIS approval, and the answer goes back with `noca task respond` |
| Progress | `noca task events --after <seq>`, stored as job events, with token usage |
| Unknown outcomes | NOCA ends a step with `uncertain_call_id`. The job becomes `needs_attention` and the machine is blocked by the same record as above. JARVIS does not resume it by itself |
| Cancel | `noca task stop`, then the end of the process group on the machine, then the check that nothing runs |
| Evidence | The same reading of the result file by JARVIS. NOCA's own assessment is stored as its opinion |

**Before it is built:** Docker on the host has to be accepted, two model routes have to be chosen and paid for, and the
image signature has to be checked. A first run should compare it with Hermes through NOCA Lite on the same task.
Hermes with NOCA Lite needs no second model and gives a finer control, so Native is worth it only for long tasks with
many steps.
