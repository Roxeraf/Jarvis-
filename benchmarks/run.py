"""Measure both ways of working on the same tasks with the same model. See README.md.

uv run python -m benchmarks.run browser --hermes "$(command -v hermes)" --out results.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from jarvis import HERMES_COMMIT, HERMES_VERSION

from . import tasks
from .stack import Setup, Stack, free_port

HERE = Path(__file__).resolve().parent


def start_app(folder: Path) -> tuple[subprocess.Popen, Path]:
    """The practice form, fresh for each run."""
    saved = folder / "saved.json"
    saved.unlink(missing_ok=True)
    if sys.platform == "darwin":
        program = folder / "JarvisBench"
        if not program.exists():
            subprocess.run(["swiftc", "-O", str(HERE / "app" / "mac.swift"), "-o", str(program)], check=True)
        argv = [str(program), str(saved)]
    else:
        program = folder / "JarvisBench"  # the desktop driver names a script after its file
        shutil.copyfile(HERE / "app" / "linux.py", program)
        argv = [os.environ.get("BENCH_GTK_PYTHON", "/usr/bin/python3"), str(program), str(saved)]
    child = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    time.sleep(2)
    if child.poll() is not None:
        raise SystemExit("The practice form did not start")
    return child, saved


def one(
    stack: Stack, suite: str, task: tasks.Task, way: str, scripted: bool, limit: float, scratch: Path
) -> dict:
    stack.forget()
    # The two ways differ in these lines only. Hermes reads SOUL.md when a conversation starts.
    (stack.hermes_home / "SOUL.md").write_text(stack.soul + tasks.WAYS[way][suite], "utf-8")
    cid, folder = stack.conversation()
    app = saved = None
    if suite == "browser":
        shutil.copyfile(HERE / "pages" / "shop.html", folder / "shop.html")
    else:
        app, saved = start_app(scratch)
    text = task.text.replace("{page}", (folder / "shop.html").as_uri())
    if scripted:
        text += f"\n[play:{task.key}/{way}]"
    try:
        answer = stack.ask(cid, text, limit=limit, may_use_screen=suite == "desktop")
        return {
            "success": tasks.judge(task, answer["reply"], saved) and answer["state"] == "completed",
            "saved": json.loads(saved.read_text("utf-8")) if saved and saved.exists() else None,
            **answer,
            **stack.usage(cid),
            "auto_answered": stack.auto_answered(cid),
            "conversation": cid,
        }
    finally:
        if app:
            app.kill()
            app.wait()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("suite", choices=("browser", "desktop"))
    parser.add_argument("--hermes", default=shutil.which("hermes"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument(
        "--way", action="append", choices=tuple(tasks.WAYS), help="default: today and compact"
    )
    parser.add_argument("--task", action="append", help="only these tasks")
    parser.add_argument("--limit", type=float, default=300, help="seconds for one run")
    parser.add_argument(
        "--sign-in", type=Path, help="a signed-in Hermes home. Without it a script plays the model"
    )
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE", help="Hermes setting, such as the model"
    )
    parser.add_argument("--keep", action="store_true", help="keep the temporary JARVIS")
    args = parser.parse_args()
    if not args.hermes:
        parser.error("Hermes is not installed. Give its path with --hermes")
    scripted = args.sign_in is None
    scratch = Path(tempfile.mkdtemp(prefix="jarvis-bench-"))
    # A script has no habits of its own, so it can only follow one of the two fixed ways.
    ways = args.way or (["steps", "compact"] if scripted else ["today", "compact"])
    settings = dict(pair.split("=", 1) for pair in args.set)
    model = None
    if scripted:
        port = free_port()
        model = subprocess.Popen(
            [sys.executable, "-m", "benchmarks.scripted", str(port), str(scratch / "requests.jsonl")],
            cwd=HERE.parent,
        )
        settings = {
            "model.provider": "custom", "model.base_url": f"http://127.0.0.1:{port}/v1",
            "model.default": "scripted", "model.context_length": "200000",
        } | settings  # fmt: skip
    elif "model.default" not in settings or "model.provider" not in settings:
        parser.error("With --sign-in, name the model: --set model.provider=... --set model.default=...")
    stack = None
    try:
        stack = Stack(
            Setup(scratch / "home", args.hermes, settings, args.sign_in, screen=args.suite == "desktop")
        )
        stack.start()
        chosen = [
            t
            for t in (tasks.SHOP if args.suite == "browser" else tasks.FORM)
            if not args.task or t.key in args.task
        ]
        plan = [(task, way, n) for n in range(args.repeat) for task in chosen for way in ways]
        random.Random(7).shuffle(plan)  # noqa: S311 - so that no way always meets the warmer cache or the slower hour
        args.out.parent.mkdir(parents=True, exist_ok=True)
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short=10", "HEAD"], cwd=HERE, text=True
        ).strip()
        for task, way, n in plan:
            row = {
                "suite": args.suite, "task": task.key, "way": way, "repeat": n, "scripted": scripted,
                "system": f"{platform.system()} {platform.machine()}", "hermes": f"{HERMES_VERSION} {HERMES_COMMIT[:10]}", "jarvis": commit,
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }  # fmt: skip
            row |= one(stack, args.suite, task, way, scripted, args.limit, scratch)
            with args.out.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(
                f"{task.key:12} {way:8} {'ok' if row['success'] else 'FAILED':6} {row['seconds']:6.1f} s "
                f"{row['model_calls']:3} calls {row['input_tokens']:7} in {row['cached_tokens']:7} cached {row['output_tokens']:5} out",
                flush=True,
            )
    finally:
        if model:
            model.kill()
        if stack and args.keep:
            stack.close()
            print(f"Kept in {scratch}")
        elif stack:
            stack.remove()
        if not args.keep:
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main()
