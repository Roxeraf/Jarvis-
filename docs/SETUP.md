# Setup

Everything runs on your computer. By default nothing listens beyond `127.0.0.1`. macOS and Linux are supported;
Windows is untested.

## 1. Hermes

```sh
curl -fsSLo install-hermes.sh https://raw.githubusercontent.com/NousResearch/hermes-agent/d8778557d325ba4ad5c7da02ec9717c7e7b72e66/scripts/install.sh
bash install-hermes.sh --commit d8778557d325ba4ad5c7da02ec9717c7e7b72e66 --skip-browser --skip-computer-use --no-gateway-service
hermes --version    # Hermes Agent v1.1.2
```

The installer adds `~/.local/bin` to your shell's path, so open a new terminal afterwards. An existing Hermes
home in `~/.hermes` is not changed, because JARVIS uses its own homes.

If the Hermes desktop app is already installed, use its `hermes` command and skip the installer. The app updates
itself. `jarvis hermes setup` warns when the version differs from the tested one; run the live test from the
README then.

## 2. JARVIS

```sh
uv sync
uv run jarvis init
uv run jarvis hermes setup
```

`init` creates `~/.jarvis` (or `$JARVIS_HOME`) and prints your sign-in token once. `config.toml` holds the
settings. `secrets.toml` holds the keys and is readable only by you.

`hermes setup` prepares one Hermes home for the private and one for the business context: identity, plugin, tool
list, fact store, local API key and Kanban board. The first run installs Hermes dependencies and takes a few minutes. You
can run it again after an update.

## 3. A model for Hermes

`jarvis hermes <context> …` runs any Hermes command inside one context.

```sh
uv run jarvis hermes private model
```

The model provider bills you, so choose one account per context on purpose. Do not use an employer's
credentials for the private context.

## 4. Your profile

JARVIS gets to know you in conversations. To give it a start, copy
[profile.example.toml](../integrations/hermes/profile.example.toml) to a private place **outside of this repository**, write
your own, and load it:

```sh
uv run jarvis memory load --context private ~/my-profile.toml
uv run jarvis memory list --context private
```

- `always` is in every conversation (Hermes' `USER.md`, 1,375 characters at most), so keep it short.
- `facts` are recalled only when a message has to do with them.
- Loading adds what is new and changes nothing else. Correct or delete entries on the page "Memory", with
  `jarvis memory edit` and `jarvis memory delete`, or simply by telling JARVIS.
- Each context has a memory of its own. Nothing moves from one to the other, unless you load it into both.

What JARVIS recalls goes to the provider of the model that you chose, like the rest of the conversation.

### Reminders and follow-ups

Say "Remind me tomorrow at nine", or agree when JARVIS offers to check on something. The answer appears in the same
conversation, and is spoken if a call is open there. There are no push notifications on the phone yet. You see and cancel
what is planned on the page "Memory". These are the limits for what repeats:

```toml
[follow_ups]
quiet = "22:00-07:00"            # it waits until the morning; "" switches this off
per_day = 6                      # in 24 hours, for each context
active = 20                      # how many may be planned at once
```

A single reminder comes at the time that you chose, also at night. If the computer was off, it comes when JARVIS runs again.

## 5. Workers

```sh
claude auth login    # Claude Code builds
codex login          # optional, Codex reviews
```

JARVIS starts the official command-line tools with the account you signed in to. API keys in your environment
are removed before a worker starts, so an old key cannot cause charges. Pass one on purpose with `pass_env`:

```toml
[workers.claude]
command = "claude"
max_budget_usd = 2.0             # limit per run
# pass_env = ["ANTHROPIC_API_KEY"]
max_jobs_per_day = 20            # optional, also for [workers.hermes]
# contexts = ["private"]         # where this login may be used; the first context by default
```

Hermes itself can also write code (`[workers.hermes]`, with an optional `model`). It uses the model of its context.

## 6. Projects

Only this command, on this computer, gives JARVIS access to a repository. Neither Hermes nor a client can.

```sh
uv run jarvis project add ~/code/sandbox --context private --test "npm test" --setup "npm ci" --reviewer codex
```

- `--test` is required for a verified result. Without it, jobs end as "Needs you".
- `--setup` prepares a clean clone before the tests.
- `--reviewer codex` makes the review mandatory. If Codex cannot run, the job does not count as verified.
- `workers = ["hermes", "claude-code"]` in `config.toml` limits who may do its jobs. Without it, the default worker,
  Hermes and Claude Code are allowed. `reviewers = ["codex"]` allows a review on request.
- `--approval auto` lets Hermes start jobs without asking you. The default is `ask`.

Setup, tests and workers run in a sandbox. On macOS it is part of the system. On Linux install bubblewrap first
(`apt install bubblewrap`). `jarvis doctor` says whether it works. Tests see their clone, system programs and common
toolchains in your home folder, and have no network. A project that needs more says so in `config.toml`:

```toml
[projects.sandbox]
read = ["/Users/you/sdk"]        # more folders to read; secrets and other projects are refused
test_network = "loopback"        # none (default), loopback or full
setup_network = "full"           # default, for downloading dependencies
```

A worker can change test files, so read a branch before you merge it. Restart JARVIS after changing projects.

## The business context

It is locked: JARVIS refuses to choose a model or to sign in there. Its separation from the private context is tested
(see [VERIFICATION.md](VERIFICATION.md)), but no real account has been used. To open it on purpose, set `locked = false`
under `[contexts.business]`. Use separate logins and separate clones.

## What Hermes does itself

For research, files and small scripts Hermes needs no project and no worker. Each conversation has its own folder,
`~/.jarvis/files/<context>/<conversation>`, and Hermes' terminal and file tools see nothing else. After an update of
JARVIS run `uv run jarvis hermes setup` again, with `--force` if you did not change `SOUL.md`, so that Hermes gets the
new tools and instructions.

### Browser

`jarvis hermes setup` installs Chromium for each context: Hermes' own on Linux (about 170 MB), and on macOS
the official build without windows (about 105 MB, with a fixed checksum), because the full one needs access to all your
programs. Hermes then opens websites, clicks and
fills in forms in a browser of its own. It is signed in nowhere, starts empty, and reaches public websites only. Before it
sends data, for example a form, JARVIS asks you and names the website. You allow that one step, or this website for 30 minutes. You do not see this browser. To use
another Chromium, set `JARVIS_CHROMIUM` to its path before you start JARVIS.

### Your programs and your screen

This is off. To let Hermes see your screen and use your programs, add one line to `config.toml` and run
`uv run jarvis hermes setup` again, then restart JARVIS:

```toml
[contexts.private]
computer_use = true
```

On macOS, also allow CuaDriver under System Settings, Privacy & Security, in "Accessibility" and in "Screen & System
Audio Recording". macOS may ask by itself when CuaDriver starts for the first time, also
when you run `hermes computer-use doctor`.

JARVIS asks first. "Approve once" means one step, and "Allow for 30 minutes" lets it look, click, type and, on macOS, open
programs and websites in this conversation, for example "Open google.com in Safari on my screen". You can end that under
Approvals. In any case it asks before it sends, buys, pays, deletes or publishes
something, and in programs for passwords, settings and commands. It recognizes these by their names, so it can miss
one: see the limits in [ARCHITECTURE.md](ARCHITECTURE.md#isolation). Only one context may use the screen, and a locked one
cannot.

To close all programs but a few for good, use the Bounded Mode of Hermes. Write a
[capability manifest](https://cua.ai/docs/reference/cua-driver/permission-modes) and name it, then run
`uv run jarvis hermes setup` and restart:

```toml
[contexts.private]
computer_use = true
computer_use_manifest = "/Users/you/jarvis-manifest.yaml"
```

The driver then refuses everything outside of the manifest, also after you approved it. The questions of JARVIS stay.
`version: 3`, `expires_after` and `idle_timeout` are required, and after that time the programs stay closed until you restart
Hermes. Hermes needs at least the tools `start_session`, `end_session`, `list_windows`, `list_apps`,
`get_window_state` and `get_screen_size` to see a window, and `desktop: display: true` to list them. A program that the
manifest does not name still cannot be seen or used. On macOS the manifest names programs by `bundle_id`.

To try everything without an account, set `enabled = true` under `[workers.simulated]` and use
`--worker simulated`. Such jobs are labelled "Simulated" everywhere.

## 7. Run

```sh
uv run jarvis up
```

This starts both Hermes gateways and JARVIS, and stops them together on Ctrl+C. Logs are in `~/.jarvis/logs`.
`uv run jarvis doctor` checks every connection.

### In the background, on macOS

```sh
uv run jarvis service install
```

JARVIS then runs without a terminal, starts at every login and comes back within about 30 seconds if it stops. Run the
same command again to restart it, after an update or a change in `config.toml`. `service status` shows whether it
runs, and `service remove` switches it off. Stop a `jarvis up` that you started by hand first.

- It starts when you sign in to the Mac, not before, and does nothing while the Mac sleeps.
- The service gets the `PATH` of the terminal in which you installed it. Install it again if `claude` or `hermes` moves.
  It gets no API keys from there.
- The service is the file `~/Library/LaunchAgents/local.jarvis.plist`. It is separate from the service that Hermes can
  install for its own gateway, and leaves that alone.

## Phone access

The client works on a phone, but the gateway needs HTTPS in front when it leaves your computer. A private network
such as Tailscale does both without publishing anything:

```sh
uv run jarvis client add phone --context private
tailscale serve --bg 8787
```

Then allow the name in `config.toml` and restart. The microphone also requires HTTPS.

```toml
[server]
allowed_hosts = ["your-computer.your-tailnet.ts.net"]
```

This path is documented but was not tested. Remove a `[clients.<name>]` block to revoke a device.

## Voice

`provider = "mock"` simulates calls by typing, without audio or cost. For real calls, create an API key at Fish
Audio, put `fish_api_key = "…"` in `secrets.toml`, and set:

```toml
[voice]
provider = "fish"
language = "de"
spending_authorized = true       # Fish listed $1.00 per hour of call on 26 December 2026
```

Without the key or without `spending_authorized` a call is refused. There is no silent switch to another provider.
