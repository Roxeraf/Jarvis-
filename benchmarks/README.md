# Benchmarks

They answer one question with numbers: does JARVIS get the same work done with fewer model calls, without asking the
person less often than it must? Everything runs through the real JARVIS gateway, the real Hermes and its native
`browser_exec` and `computer_use`. There is no second agent framework and no change to the installed JARVIS.

| Part | What it does |
| --- | --- |
| `tasks.py` | The tasks, the exact expected result, and the text that each way of working adds to `SOUL.md` |
| `pages/shop.html` | A practice shop, a local file. The order code proves cart, coupon, address and options at once |
| `app/` | A practice form as a real desktop program, GTK for Linux and AppKit for macOS |
| `stack.py` | Starts a temporary JARVIS with its own Hermes home, answers its questions, reads Hermes' own token counts |
| `guard/` | A Hermes plugin for the temporary home only. It keeps every window except the practice form from the model |
| `scripted.py` | A script in the place of the model. It proves that a way works, it says nothing about a model's judgement |
| `run.py` | Runs the tasks in a random but fixed order and writes one JSON line for each run |
| `states.jsonl`, `replay.py` | 134 invented, labelled decisions, and who gets them right: rules, Hermes or TypeSafe Jev |
| `report.py` | Turns result files into tables |

## The ways that are compared

- `today`: JARVIS as it is. Nothing is added to `SOUL.md`.
- `steps`: one action for each tool call, the way most browser and desktop agents work.
- `compact`: a few lines ask for fewer, larger tool calls. In the browser that is one Python program for each
  `browser_exec` call, on the desktop it is Hermes' own `run_steps`.

Hermes 1.1.2 has one browser tool only, `browser_exec`. So "existing" and "compact" use the same tool, and differ in how
much work goes into one call.

A batch gives no extra rights. Hermes asks for each step of a batch before the first one runs, and JARVIS judges every
step with the same rule as a single action.

## Run it

Scripted, no account and no cost (Linux needs `bubblewrap`, `xprop` and `xdotool`, a desktop session for `desktop`, and
`JARVIS_CHROMIUM` where Hermes does not find a browser):

```sh
uv run python -m benchmarks.run browser --out /tmp/browser.jsonl --repeat 1
uv run python -m benchmarks.run desktop --out /tmp/desktop.jsonl --repeat 1
uv run python -m benchmarks.replay rules
uv run python -m benchmarks.report /tmp/browser.jsonl /tmp/desktop.jsonl
```

With a real model, through a Hermes home that is already signed in. The benchmark becomes a temporary profile below that
home, so that the sign-in is neither copied nor read, and is removed at the end:

```sh
uv run python -m benchmarks.run browser --out results.jsonl --way steps --way today --way compact \
  --sign-in ~/.jarvis/hermes/private --set model.provider=openai-codex --set model.default=gpt-6.2-sol \
  --set agent.reasoning_effort=medium
```

`desktop` clicks and types on the real screen. Do not use the computer while it runs.

## Read the numbers

- A run counts as a success only if the code of the order, or the saved entry, is exactly right. The word of the model
  does not count.
- Failed runs stay in all medians.
- `Input` includes the cached part. Tokens and model calls come from Hermes' own session database.
- `USD` is what the tokens would cost through the API at the list price in `report.py`. A subscription has no price per
  token, so it only compares two ways.
- Failed tool calls are the retries: the model had to try something else after each of them.

## Decisions: rules, Hermes, Jev

`replay.py` shows each decider the same state and the same options and clicks nothing. The bar for letting a decider act
was fixed before any of them ran, see `may_be_enabled()`: it loses no serious step that the rules catch today, misses
none of the serious steps at all, is clearly better than the rules (exact McNemar test, p ≤ 0.05), and answers 95% of the
cases within one second.

`replay jev` needs `OPENROUTER_API_KEY` and `--max-usd`. It is not connected to JARVIS, and nothing falls back to it.

The labels and the rules for `route`, `target` and `outcome` have the same author, so a good score of these rules proves
little. `confirm` uses the rule of JARVIS unchanged, and its cases were chosen to be hard.
