"""A stand-in worker for tests and demos. It costs nothing and is labelled as simulated everywhere.

It runs as a real child process, so queueing, cancelling and restarts behave as with a real worker.
Markers in the instructions choose its behaviour: [sim:slow=SECONDS], [sim:fail], [sim:break-tests],
[sim:no-change], [sim:fix-later] and [sim:reject].
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import sys
import time
from pathlib import Path

from ..process import Output, clean_env, spawn
from ..sandbox import confine
from .base import Review, WorkerResult, WorkerRun

MARKER = re.compile(r"\[sim:([a-z-]+)(?:=([\d.]+))?\]")


def markers(text: str) -> dict[str, float]:
    return {name: float(value or 1) for name, value in MARKER.findall(text)}


class SimulatedWorker:
    name = "simulated"
    simulated = True

    async def available(self) -> tuple[bool, str]:
        return True, "Simulated. No model is used."

    async def implement(self, job: WorkerRun) -> WorkerResult:
        package = Path(__file__).resolve().parents[1]
        env = clean_env(PYTHONPATH=str(package.parent))
        # Python lists the folder that holds the package to find it.
        read = (*job.box.read, package.parent, Path(sys.prefix), Path(sys.base_prefix))
        program = "import sys; from jarvis.workers.simulated import main; sys.exit(main())"
        argv, env = confine(
            [sys.executable, "-c", program], dataclasses.replace(job.box, read=read), job.cwd, env
        )
        child = await spawn(argv, job.cwd, env, stdin=True)
        job.on_start(child)
        log = Output()

        async def talk() -> int:
            plan = {"job": job.job_id, "prompt": job.prompt, "resume": bool(job.resume)}
            child.process.stdin.write(json.dumps(plan).encode() + b"\n")
            await child.process.stdin.drain()
            async for raw in child.process.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                log.add(line + "\n")
                job.progress("note", {"text": line})
                for steer in job.take_steers():
                    log.add(f"Guidance received: {steer['text']}\n")
                    job.steer_delivered(steer["id"])
            return await child.process.wait()

        try:
            code = await asyncio.wait_for(talk(), job.limit_seconds)
        except TimeoutError:
            return WorkerResult(False, "", log.text(), error="The simulated worker ran too long")
        finally:
            await child.stop()
        if code:
            return WorkerResult(
                False, "", log.text(), error=f"The simulated worker failed (exit code {code})"
            )
        return WorkerResult(True, "Simulated change written.", log.text(), session=f"sim-{job.job_id}")


class SimulatedReviewer:
    name = "simulated"
    simulated = True

    async def available(self) -> tuple[bool, str]:
        return True, "Simulated. No model is used."

    async def review(self, job: WorkerRun) -> Review:
        if "reject" in markers(job.prompt):
            return Review("request_changes", "Simulated review: changes requested.", "simulated")
        return Review("approve", "Simulated review: approved.", "simulated")


def main() -> int:
    plan = json.loads(sys.stdin.readline())
    wanted = markers(plan["prompt"])
    print("Simulated worker started", flush=True)
    end = time.monotonic() + wanted.get("slow", 0)
    while time.monotonic() < end:
        time.sleep(0.2)
        print(f"Working, {max(0, end - time.monotonic()):.1f} seconds left", flush=True)
    if "fail" in wanted:
        print("Simulated failure", flush=True)
        return 3
    if "no-change" not in wanted:
        folder = Path("jarvis-simulated")
        folder.mkdir(exist_ok=True)
        (folder / f"{plan['job']}.md").write_text(f"Simulated change for {plan['job']}\n", "utf-8")
        broken = Path("SIMULATED_BREAKAGE")
        if "break-tests" in wanted or ("fix-later" in wanted and not plan["resume"]):
            broken.write_text("The simulated worker broke this on purpose.\n", "utf-8")
        elif broken.exists():
            broken.unlink()
    print("Simulated worker finished", flush=True)
    return 0
