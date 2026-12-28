#!/usr/bin/env python3
"""Accepts the documented `codex exec` options and writes the answer file."""

import json
import os
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.180.0")
    sys.exit(0)
if args == ["login", "status"]:
    sys.exit(0)
assert args[0] == "exec" and args[args.index("--sandbox") + 1] == "read-only"
folder = args[args.index("--cd") + 1]
schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
assert schema["required"] == ["verdict", "summary", "findings"]
text = subprocess.run(["git", "show", "HEAD:answer.txt"], cwd=folder, capture_output=True, text=True,
                      env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}).stdout  # fmt: skip
prompt = args[-1]
findings = (
    [{"severity": "blocking", "file": "answer.txt", "detail": "nope"}] if "[blocking]" in prompt else []
)
Path(args[args.index("--output-last-message") + 1]).write_text(
    "garbage" if "[garbage]" in prompt else json.dumps(
        {"verdict": "approve", "summary": f"answer is {text.strip()}", "findings": findings}))  # fmt: skip
print(json.dumps({"type": "turn.completed"}))
