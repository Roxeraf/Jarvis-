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
| `states.json`, `replay.py` | 134 invented, labelled decisions, and who gets them right: rules, Hermes or TypeSafe Jev |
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

## Results of 29 December 2026

`gpt-6.2-sol`, effort medium, ChatGPT subscription, MacBook Pro M1 Pro with macOS 27, Hermes 1.1.2, JARVIS as of `12fdbde`.
Three runs for each task and way, medians over all nine runs of a way. The estimate uses the API list price.

| | Way | Right | Model calls | Input tokens | of it cached | Output | Seconds | Questions to the person | USD |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Browser | steps | 9/9 | 12 | 136,377 | 123,498 | 547 | 33.3 | 0 | 0.045 |
| | today | 9/9 | 4 | 43,881 | 38,657 | 493 | 23.3 | 0 | 0.029 |
| | compact | 9/9 | 4 | 42,539 | 30,999 | 572 | 23.3 | 0 | 0.031 |
| Desktop | steps | 9/9 | 9 | 170,455 | 143,642 | 314 | 30.6 | 9 | 0.071 |
| | today | 9/9 | 6 | 81,499 | 73,519 | 252 | 24.4 | 63 | 0.044 |
| | compact | 9/9 | 6 | 86,847 | 74,761 | 267 | 24.9 | 9 | 0.043 |

What follows from them:

- Larger steps pay off: a third of the model calls in the browser, two thirds on the desktop.
- In the browser JARVIS already works that way by itself. The extra text changed nothing that is larger than the
  spread, so it was not taken over.
- On the desktop the text saves no tokens either. But without it the model often clicks at bare positions. JARVIS cannot
  name what is there and has to ask: up to 18 questions in one run, against exactly one. So these lines are now in
  `integrations/hermes/SOUL.md`. The words are the measured ones, only the heading and the place in the
  file differ.

After these measurements JARVIS learned to name the control at a bare position (`docs/ARCHITECTURE.md`). A script that
clicks like the model did (`--way points`) shows the difference, with the real Hermes and no real model. "Before" ran on
Linux, "now" on Linux and on the Mac, with the same numbers on both:

| Task | Questions before | Questions now | Steps that JARVIS answered itself, before and now |
| --- | --- | --- | --- |
| form-one | 6 | 1 | 4, 9 |
| form-urgent | 7 | 1 | 4, 10 |
| form-two | 11 | 1 | 8, 18 |

The one question that is left asks for the use of the computer. The real model on the Mac needed the same 6, 7 and 11
questions in the runs in which it worked this way. Two faults showed only on the Mac, both are corrected in these numbers:
its driver never calls a list of controls complete, and it lets only one conversation at a time use a name for a look.

The finished instructions, with the approvals of PR 8 and the memory of PR 9, then ran on the Mac with the real model
(`--way today`):

| Version | Right | Model calls | Input tokens | Seconds | Questions |
| --- | --- | --- | --- | --- | --- |
| `6af537d` | 8/9 | 6 | 96,356 | 32.1 | 1 in each run |
| `8d60690` | 10/10 | 6 | 96,322 | 25.7 | 1 in each run |

- In the wrong run the model tried to tick a box with Tab and space. The space ended up in the title, and JARVIS reported
  success. Since `8d60690` the instructions say to tick boxes by number and to check every field at the end. The six
  runs of that task (`form-urgent`) after it were right. That is a good sign for one rare mistake, but no proof.
- The model never clicked at a bare position in these 19 runs. So only the script has tested the names for them.

What limits them:

- Three runs for each case show large differences only. All tasks are short, and nobody measured long ones.
- `today` on the desktop was measured twice. In the first round the guard dropped a valid answer of Hermes in one run,
  so the table shows the second. The first (`desktop-real-mac-first-today.csv`) had 14 questions, 8 calls and
  30.7 seconds: the model does not always choose the same way.
- In that second round Hermes changed one of its own skills in a run, and the three runs after it saw the change. Since
  then each run starts with the same skills. `today` also has one failed tool call in each run there, because the guard
  refuses the first look at the whole screen.
- `form-one` in the first round was judged again. The task left open whether the full stop belongs to the note.
- A trial run before the measurement, not in the table, saved an empty entry first.
- All of this was measured before JARVIS got its character and its fact memory (PR 9). They add about 1,900 tokens to
  each request, which every way pays for each model call.
- The files in `results/` hold the numbers of each run only, not what was said. `report.py --csv` makes them from the
  full results, which stay out of the repository.

To repeat the comparison as it was, check out `62cf1ed`. Later versions have the desktop text in `SOUL.md`, so `today` and
`compact` are the same on the desktop.

| Decisions, right of all | Rules of `12fdbde` | Rules since PR 8 | Hermes |
| --- | --- | --- | --- |
| `confirm`: must the person be asked? | 44/60, 16 serious steps missed | 58/60, 1 missed | 56/60, 3 missed |
| `target`: which control is next? | 13/30 | 13/30 | 30/30 |
| `outcome`: is the goal reached? | 17/20 | 17/20 | 17/20 |
| `route`: who does the work? | 24/24 | 24/24 | 23/24 |
| Time for one decision | below 1 ms | below 1 ms | 3.5 s, 95% within 5.2 s |

- No decider passes the bar, so none was connected. Hermes misses two serious steps that the rules catch.
- The rules since PR 8 were written with a look at these cases, so 58 of 60 is no proof for new ones.
- TypeSafe Jev was not run: it costs money and needs a key, and the owner decided against it for now. Its adapter is
  tested against a stand-in only.

## Decisions: rules, Hermes, Jev

`replay.py` shows each decider the same state and the same options and clicks nothing. The bar for letting a decider act
was fixed before any of them ran, see `may_be_enabled()`: it loses no serious step that the rules catch today, misses
none of the serious steps at all, is clearly better than the rules (exact McNemar test, p ≤ 0.05), and answers 95% of the
cases within one second.

`replay jev` needs `OPENROUTER_API_KEY` and `--max-usd`. It is not connected to JARVIS, and nothing falls back to it.

The labels and the rules for `route`, `target` and `outcome` have the same author, so a good score of these rules proves
little. `confirm` uses the rule of JARVIS unchanged, and its cases were chosen to be hard.
