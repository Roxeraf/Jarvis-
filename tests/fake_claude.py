#!/usr/bin/env python3
"""Speaks the stream-json protocol of `claude -p`, as recorded from Claude Code 2.1.358."""

import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.358 (Claude Code)")
    sys.exit(0)
if args == ["auth", "status"]:
    sys.exit(1 if Path(sys.argv[0]).with_name("signed-out").exists() else 0)

record = Path(os.environ["CLAUDE_CONFIG_DIR"], "sessions", "calls.jsonl")
session = args[args.index("--resume") + 1] if "--resume" in args else "11111111-2222-4333-8444-555555555555"


def out(**event):
    print(json.dumps({**event, "session_id": session}), flush=True)


def result(text, error=False):
    out(type="result", subtype="success", is_error=error, result=text, num_turns=1, total_cost_usd=0.01,
        usage={"input_tokens": 5, "output_tokens": 5}, permission_denials=[])  # fmt: skip


out(type="system", subtype="init", tools=[], model="fake")
turn = 0
for line in sys.stdin:
    message = json.loads(line)
    text = message["message"]["content"][0]["text"]
    with record.open("a") as file:
        file.write(
            json.dumps({"args": args, "text": text, "env": sorted(os.environ), "cwd": os.getcwd()}) + "\n"
        )
    out(type="user", uuid=message["uuid"], message=message["message"], isReplay=True)
    turn += 1
    if "[auth-error]" in text:
        result("Authentication error", error=True)
        continue
    if "[crash]" in text:
        print("boom", file=sys.stderr)
        sys.exit(9)
    if "[slow]" in text:
        time.sleep(1)
    out(type="assistant", message={"content": [{"type": "tool_use", "name": "Write",
        "input": {"file_path": os.path.join(os.getcwd(), "answer.txt")}}]})  # fmt: skip
    Path("answer.txt").write_text("42\n" if "wrong" not in text or "--resume" in args else "41\n")
    if turn > 1:
        Path("steered.txt").write_text(text)
    result(f"Wrote answer.txt, turn {turn}")
