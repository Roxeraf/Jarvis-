# JARVIS

One personal assistant on top of [Hermes Agent](https://github.com/NousResearch/hermes-agent). Hermes thinks,
remembers and plans. This repository adds the parts Hermes does not have yet: a durable job ledger, coding
workers whose results are checked independently, a voice interface, and one web client for all of it.

JARVIS is an unmodified Hermes 1.1.2 plus one Hermes plugin and one local gateway. There is no fork.

## Start it

You need git, Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and macOS or Linux (with bubblewrap).
[docs/SETUP.md](docs/SETUP.md) explains each step.

```sh
# 1. Hermes, at the tested commit
curl -fsSLo install-hermes.sh https://raw.githubusercontent.com/NousResearch/hermes-agent/d8778557d325ba4ad5c7da02ec9717c7e7b72e66/scripts/install.sh
bash install-hermes.sh --commit d8778557d325ba4ad5c7da02ec9717c7e7b72e66 --skip-browser --skip-computer-use --no-gateway-service

# 2. JARVIS, inside this repository
uv sync
uv run jarvis init                  # prints your sign-in token once
uv run jarvis hermes setup          # takes a few minutes the first time

# 3. A model for each context, and your Claude account for coding
uv run jarvis hermes private model
claude auth login

# 4. One repository that JARVIS may work on
uv run jarvis project add ~/code/sandbox --context private --test "npm test"

# 5. Check and start
uv run jarvis up                    # keeps running; open http://127.0.0.1:8787
uv run jarvis doctor                # in a second terminal
uv run jarvis service install       # instead of `up`, on macOS: in the background, from every login on
```

## What happens to a request

1. You write or speak in a conversation. The gateway stores the message, then passes it to Hermes.
2. Hermes does the work itself when it can: it searches the web, writes files and runs commands in a sandboxed folder
   of that conversation. For changes in an approved project it proposes a job, and you approve it.
3. A worker (Claude Code) edits an isolated clone. It has no shell, and your own checkout is not touched.
4. JARVIS commits the result, clones that commit freshly and runs your test command in a sandbox without network.
5. Codex reviews the change if the project names it as reviewer. Then Hermes judges the evidence.
6. Your repository gets a branch `jarvis/<job id>`. Nothing is merged or pushed for you.

JARVIS remembers what you tell it, and you can read, correct and delete all of it on the page "Memory" or with
`jarvis memory`. It also comes back to things that you agreed on, such as a reminder.

A job counts as verified only if the tests passed on the recorded commit, a configured reviewer approved, and
Hermes accepted. What a worker says about its own work is stored but decides nothing.

## Documents

- [Capability map](docs/CAPABILITY_MAP.md): what Hermes does natively, what is added here, what does not exist yet
- [Setup](docs/SETUP.md): installation, accounts, projects, phone access, voice
- [Architecture](docs/ARCHITECTURE.md): parts, states, security rules, API for other clients
- [Verification](docs/VERIFICATION.md): what was tested, how, and what was not
- [Benchmarks](benchmarks/README.md): model calls, tokens, time and questions for real tasks, and how to repeat them

## Development

```sh
uv run pytest                                                             # no account needed
JARVIS_TEST_HERMES=$(command -v hermes) uv run pytest tests/test_live_hermes.py tests/test_live_memory.py   # with a real Hermes; JARVIS_CHROMIUM=<path> adds the browser
uv run ruff check . && uv run ruff format --check .
```
