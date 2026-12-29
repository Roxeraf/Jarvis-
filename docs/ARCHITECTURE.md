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
| `approvals.py`, `screen_rules.py` | Questions to the person: risk, allowed answers, limits in time |
| `sandbox.py` | Operating system isolation for workers, tests, git and Hermes' own shell |
| `workers/` | Hermes, Claude Code, Codex, simulated |
| `tasks.py` | Hermes' own work in the background |
| `memory.py`, `personal_api.py` | The person's access to what Hermes remembers |
| `followups.py` | Reminders and follow-ups, with the scheduler of Hermes as the clock |
| `voice/` | `VoiceProvider`, simulated, Fish; the rules of a call |
| `api.py` | HTTP, events, WebSocket, sign-in |
| `web/` | The web client, plain JavaScript modules without a build step |
| `integrations/hermes/` | `SOUL.md` and the Hermes plugin with seven tools and the rules for memory (`memory.py`), and the terminal backend `jarvis-box` |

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

## Who does the work

Two questions are kept apart. Which model thinks is a setting of Hermes (`jarvis hermes private model`) and of each
worker (`model`). Who works is chosen per request:

| Route | For | Evidence |
| --- | --- | --- |
| Hermes answers | Questions, research, small files | The conversation and its folder |
| `hermes-task` | Longer work of the same kind, in the background | Changed files with digests, recorded by JARVIS |
| `hermes` | Small and medium changes in a project | Commit, tests by JARVIS, verdict |
| `claude-code` | Larger or difficult changes in a project | The same |
| Combined | Hermes plans, a worker implements, Hermes judges the verified result | The same |

Hermes chooses while it answers anyway, so routing costs no extra model call. It gives a reason, which the approval
shows. A worker that the person names wins. The gateway then checks the choice against `config.toml`, without a model:
`workers` of the project, the contexts of a worker's login, and `max_jobs_per_day`. A refused route is an error, and
nothing else takes over. Codex only reviews when a project or the person names it.

Coding jobs and tasks are rows of the same table with the same states, events, cancelling, guidance, retry and
reports. A runner (`workers/base.py`) adds another kind of work. If a runner is not `repeatable`, an interrupted job
ends as `needs_attention` instead of starting again. Before a Hermes run is started again, the earlier one is stopped.

## Identity and memory

`SOUL.md` is the identity. Hermes puts it in front of every session, so it does not depend on the model, the device or
the kind of work. The gateway adds only what belongs to a turn: the context, the project, and short sentences for a call.

Hermes stores everything that is remembered, in the home of one context:

| What | Where | When a model sees it |
| --- | --- | --- |
| The core of the profile | `USER.md` | Always, 1,375 characters at most |
| Notes of JARVIS | `MEMORY.md` | Always, 2,200 characters at most |
| Preferences, people, project decisions | The fact store of Hermes' memory provider `holographic` | Only facts that fit the message, about 300 tokens at most |
| Earlier conversations | Hermes' session search | When JARVIS searches |
| Ways of working | Hermes' skills | Their names always, the content when needed |
| Commitments | Hermes' scheduler | When they come due |

A fact has an origin (`said`, `confirmed`, `inferred`), a trust score and a history. The rules that JARVIS adds:

- Memory and skills change only while Hermes answers a live message of the person. The plugin asks the gateway, and the
  gateway looks at its own records. Background tasks, job reports and follow-ups can read but not write. If the
  gateway does not answer, nothing is written.
- A fact without a named origin is stored as `inferred`. The automatic reviews of Hermes, in which a model guesses
  about the person every ten messages, are off. That also saves their tokens.
- Coding jobs read foreign code, and their result may be published. So the plugin takes the profile and recalled facts out of each
  request of such a job. If it cannot, the request is not sent.
- `session_search` cannot open the conversations of another Hermes profile.
- A remembered sentence is never a permission. Approvals do not look at memory.

The person's changes go through the command `hermes jarvis-memory` of the plugin, with Hermes' own store and its lock. Each
entry has an ID that names its version, so an old list cannot overwrite something newer (409). The text goes through
standard input. The token of the Hermes plugin has no access to these routes.

Limits: the gateway knows that the person wrote, not that they meant a fact. While JARVIS answers, a website that it reads could still
talk the model into storing something wrong. The page "Memory" shows it with its origin. Deleting an entry does not delete old
conversations, and Hermes' search still finds them. Copies in backups of your computer stay, too.

## Follow-ups

`jarvis_follow_up` plans one with `hermes cron create`. The job runs an empty script, so waiting costs no model call. The
gateway looks at the scheduler every 20 seconds. When a job ran, the gateway puts a message of the kind `follow_up` into the
conversation where it was agreed, once per run. JARVIS answers it with its usual tools and approvals. An answer of
only `[SILENT]` means that there was nothing to tell. It is not shown and not spoken.

- Planned only while the person is being answered. A follow-up cannot plan another one, start jobs or change memory.
- What repeats needs an end (60 times at most), comes once an hour at most, waits during quiet hours, and has a daily limit.
  After a pause only the latest run counts.

## Approvals

Each question becomes a decision card. The gateway writes the card from facts that it holds itself: the exact action, the
target, the context, what may happen, a cost if there is one, and the person's own request behind it. The model can add
a reason, which the card marks as such. It names neither the risk nor the possible answers.

| Level | Examples | Answers |
| --- | --- | --- |
| Low risk | A coding task in a separate clone, an ordinary step on the screen | Once |
| Leaves this computer | Use of the screen, sending to a website, a message | Once; the first two also for 30 minutes |
| Hard to undo | A purchase, deleting, replacing | Once, confirmed a second time |
| Effect not known | A click that nobody can name, a command that Hermes stopped | Once |

- An approval must carry the `digest` of the card. If the action changed since the person saw it, the answer is 409 and
  nothing runs. Right before the gateway answers Hermes, it reads the question from Hermes again and compares it.
- One question gets one decision. The gateway reserves it in the database before it answers Hermes, so a second device
  gets 409. An answer that got lost on the way is never repeated, and gives no permission.
- A question of a form that the gateway does not know is refused and stays visible in the history. Questions that Hermes
  withdraws or that time out leave the inbox.
- There is no lasting permission. Use of the screen, and sending to exactly the named websites and their subdomains, can
  be allowed for 30 minutes in one conversation. Serious steps still ask. The person can end it at any time, and
  the end also cuts a running upload.
- The levels of steps on the screen come from words in the name of a button, the program and the window
  (`screen_rules.py`). That is a help for the person, not a proof. What JARVIS does not recognize as harmless is asked.
- Hermes' Bounded Mode can be added as a hard limit below all of this (`computer_use_manifest`, see
  [SETUP.md](SETUP.md#your-programs-and-your-screen)). It belongs to the start of the screen driver and applies to the whole context, so it
  cannot express "30 minutes in this conversation". It only takes rights away, and every question of JARVIS stays.

Usage is counted by the account that answered, as Hermes reports it. The estimate of Claude Code counts as covered by a
subscription, unless an API key was passed on purpose. Hermes gets no fallback provider.

## Security rules

- Private and business use separate Hermes processes, homes and keys. A client token lists its contexts, and
  everything outside them looks as if it does not exist.
- Hermes gets the tools `jarvis`, `web`, `file`, `terminal`, `memory`, those of the fact store, `session_search`, `skills` and `todo`. Its
  file and terminal tools run in the sandbox described below.
- The token of the Hermes plugin can start a job only while Hermes answers a live message, and can never approve.
- Claude Code runs with file tools only, limited to the clone.
- Workers and tests start with a reduced environment without API keys.
- Tokens are stored as hashes. The browser gets an `HttpOnly`, `SameSite=Strict` cookie. Origin and host are
  checked, and the content security policy allows no foreign or inline scripts.

- The login of Claude Code and Codex belongs to the first context. Others need `contexts` in the worker's settings.
- The business context is `locked`: `jarvis hermes business model` and other sign-in commands are refused.
- A coding job of Hermes gets the file and terminal tools only. No web, no memory, no JARVIS tools.
- Two contexts cannot approve the same repository or folders inside one another.

## Isolation

`sandbox.py` starts every process that runs foreign code or acts on a model's words in a box of the operating
system: bubblewrap on Linux, Seatbelt (`sandbox-exec`) on macOS. A box starts empty and lists what is visible. It
does not depend on a model behaving. If the box does not work on a computer, no job runs there.

| Process | Sees | Writes | Network |
| --- | --- | --- | --- |
| Project tests | System programs, toolchains, a clean clone | That clone, an empty home, a temporary folder | None (`test_network`) |
| Project setup | The same | The same | Yes (`setup_network`) |
| Git on a clone that a worker had | The job's folder | The job's folder | None |
| Claude Code | Its clone, its program, its own login and session state | The clone without `.git`, its session state | Yes |
| Codex | As Claude Code, clone read-only. Not started on macOS, see below | Its login file | Yes |
| Hermes' terminal and file tools | One folder per conversation, Hermes' skills | That folder | None |
| Hermes' browser and the Python that drives it | One folder per conversation, Chromium, Hermes' own program | That folder, an empty browser profile | Public websites only |
| Hermes as a coding worker | The clone of the job, Hermes' skills | The clone without `.git` | None |

Not visible anywhere: `secrets.toml`, `config.toml`, the database, Hermes homes, other projects, other
conversations, `~/.ssh` and the rest of your home folder. The environment has no keys, and no box can reach the
Docker socket.

- Git can start programs that a repository names in its settings. So after a worker had a clone, JARVIS uses git on
  it only inside a box. The result reaches your repository as a bundle file.
- Hermes runs its shell through its documented terminal backend interface. Without the `jarvis-box` plugin the
  backend does not exist, and Hermes loses these tools instead of using your computer directly.
- Hermes runs the Python of its browser tool directly on your computer, whatever terminal backend is chosen. The
  plugin replaces that step through Hermes' documented tool middleware: the same tool runs together with Chromium in a
  box without a network. A small proxy outside passes on connections to public addresses, and refuses your computer and
  your home network. The browser is signed in nowhere and forgets everything when it closes.
- Reading websites is free. A request that carries data (any method but GET, HEAD and OPTIONS, a body, a WebSocket) is
  held back by the proxy until the person agrees, for this step or for 30 minutes. Hermes asks for it with a line
  `# send: <website>` in its code, and only the websites named there may receive data. To see this for https, too, the proxy opens the encryption with a key that exists for
  that one browser only. No other program trusts the key, and the proxy checks the real certificates.
- `computer_use` cannot run in a box, because it uses your real programs. It is off unless you turn it on for one
  context, and never available to background tasks and coding jobs. You agree for one step, or for 30 minutes in this conversation. Hermes still asks
  the gateway before each input, and no second model may answer (`approvals.mode: manual`). During the 30 minutes the
  gateway answers for harmless steps by itself and writes them into the event log. It passes on to you what sends, buys, pays, deletes or
  publishes, buttons and menu entries whose names are not on a list of harmless ones, clicks that nobody can name, and every step in programs for passwords, settings, commands and money, and on
  the page of JARVIS itself (`screen_rules.py`). To name a button, the plugin reads what Hermes knows about the window
  at that moment. Hermes has no interface for this. If the names are missing, you are asked.
- A click at a bare position gets the name of the control that lies there. For that the plugin looks at the window again,
  right before the question. There is no name, and you are asked, if the list of controls is not complete (on
  macOS the plugin compares the driver's counts, as Hermes does, because the driver never says that it is), a menu or
  dialog is open, the window moved, or two controls lie across each other. Hermes asks about all steps of a call before it
  does the first one. So a later position only gets a name if the steps before it fill in text fields, and if it is a
  field or a checkbox itself. A button in such a later place always leads to a question.
- Hermes' own tool cannot start a program that is not running. `open_on_screen` of the plugin does that on macOS with
  `open`. It takes the name of an installed program and a web address, never a file or an option.
- Claude Code needs its own login to work, so its box contains it. It has no shell there, and the setting that
  allowed one is gone.
- Codex runs commands in its own Seatbelt box, and macOS does not allow one box inside another. JARVIS therefore does
  not start Codex on macOS.

Limits of the browser: Chromium runs without its own inner sandbox, because the box takes its place, so a website that breaks
Chromium could read the files of that one conversation. An address can carry data, too, and the proxy does not hold back a page that Hermes opens.
Limits of computer use: the gateway knows a step only by the name of the button, the program and the window. A misleading
name, a link, a picture without text, or the Return key in a web form can do something serious without a question. So a website
that tricks Hermes could act in your browser with your sign-ins during the 30 minutes that you allowed. Pictures of your
screen go to the provider of the chosen model.

Limits: a box is not a virtual machine, and a flaw in the kernel would break it. On macOS a program that detaches itself on
purpose may outlive its job. It stays in its box. Setup commands have a network and can
send the project's code away; on Linux they also reach services on this computer. The Hermes process itself, its web
tools and its model run outside a box. There is no limit on memory or disk use, only on time. On
macOS, launchd still answers a program that speaks to it directly. It refused to say anything about an existing service,
and `launchctl` is blocked.

## Voice

The provider supplies audio and transcripts; Hermes supplies every answer. Only a final, committed turn becomes a
message. Fish marks turns that are not meant for the assistant as an aside, and those start nothing. A coding
task is approved by voice only with a clear word such as "bestätigen" or "approve", after JARVIS has read
it out to the end. A plain "ja" is not enough. Every other question is only announced, and you decide on the card, because
its exact text is made for reading. Interrupting stops the speech, not the task. Lost connections are opened again.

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
| `POST /tasks` | `{context, title, instructions, key}`. Work of Hermes itself, then seen under `/jobs` |
| `POST /jobs/{id}/cancel`, `/steer`, `/retry` | Control a job |
| `GET /evidence/{id}` | One full test output, diff or log |
| `GET /approvals`, `GET /approvals/history` | Decision cards that wait, and the decided ones |
| `POST /approvals/{id}` | `{approve, digest, minutes}`. `digest` from the card is needed to approve, `minutes` only as the card offers it |
| `GET /permissions`, `POST /permissions/{id}/end` | What is allowed for a time right now, and the end of it |
| `GET /memory?context=…` | Everything that is remembered, with IDs, origins and limits |
| `PATCH, DELETE /memory/{id}` | `{context, text}`, or `?context=…`. 409 if the entry changed meanwhile |
| `GET /follow-ups?context=…`, `DELETE /follow-ups/{id}?context=…` | What is planned |
| `GET /events?after=<id>` | Server-sent events with replay |
| `WS /voice?conversation_id=…` | Binary PCM16 at 24 kHz, JSON events |

An iPhone app in SwiftUI can use `URLSession` for all of this, keep its token in the Keychain, and store unsent
messages with their keys, as the web client does. CarPlay needs its own voice-first screens from Apple's
templates and an entitlement that Apple must grant. It should use the same voice endpoint, with short spoken
answers and no diffs or logs.
