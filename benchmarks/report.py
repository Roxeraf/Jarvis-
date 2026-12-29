"""Turn result files into tables. `python -m benchmarks.report results.jsonl ...` prints Markdown.

With `--csv out.csv` it writes the numbers of each run instead. Only such files belong into the repository, because the
full results also hold what was said and paths of the computer.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from statistics import median

# US dollars for a million tokens: input, cached input, output. Only for comparison, because a subscription has no price
# per token. From agent/usage_pricing.py of Hermes 1.1.2, which copies the price list of OpenAI. A model that is not listed gets no estimate.
PRICES: dict[str, tuple[float, float, float]] = {"gpt-6.2-sol": (2.00, 0.10, 10.00)}


def usd(row: dict) -> float | None:
    price = PRICES.get(row.get("model") or "")
    if price is None:
        return None
    fresh = row["input_tokens"] - row["cached_tokens"]
    return (fresh * price[0] + row["cached_tokens"] * price[1] + row["output_tokens"] * price[2]) / 1_000_000


NUMBERS = (
    "repeat", "seconds", "model_calls", "tool_calls", "tool_errors", "input_tokens", "cached_tokens", "output_tokens",
    "reasoning_tokens", "asked", "auto_answered",
)  # fmt: skip
COLUMNS = ("suite", "task", "way", "success", *NUMBERS, "model", "system", "hermes", "jarvis")


def load(paths: list[Path]) -> list[dict]:
    rows = []
    for path in paths:
        if path.suffix == ".csv":
            with path.open(encoding="utf-8", newline="") as file:
                for row in csv.DictReader(file):
                    numbers = {name: float(row[name]) for name in NUMBERS}
                    rows.append(row | numbers | {"success": row["success"] == "True"})
        else:
            lines = path.read_text("utf-8").splitlines()
            rows += [row | {"asked": len(row["asked"])} for row in map(json.loads, filter(None, lines))]
    return rows


def write_numbers(rows: list[dict], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as file:
        out = csv.DictWriter(file, COLUMNS, extrasaction="ignore", restval="", lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def group(rows: list[dict]) -> dict:
    """Failed runs count in every number. Leaving them out would make a way look better than it is."""
    costs = [usd(row) for row in rows]
    middle = lambda name: median(row[name] for row in rows)  # noqa: E731
    return {
        "runs": len(rows),
        "success": sum(row["success"] for row in rows),
        "model_calls": middle("model_calls"),
        "tool_errors": sum(row["tool_errors"] for row in rows),
        "input_tokens": middle("input_tokens"),
        "cached_tokens": middle("cached_tokens"),
        "output_tokens": middle("output_tokens"),
        "seconds": middle("seconds"),
        "slowest": max(row["seconds"] for row in rows),
        "usd": None if None in costs else median(costs),
        "questions": int(sum(row["asked"] for row in rows)),
    }


def table(rows: list[dict]) -> str:
    lines = [
        "| Task | Way | Success | Model calls | Input | of it cached | Output | Seconds (slowest) | Failed tool calls | Questions | USD |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    ways = [way for way in ("steps", "today", "compact") if any(row["way"] == way for row in rows)]
    names = list(dict.fromkeys(row["task"] for row in sorted(rows, key=lambda row: row["task"])))
    for task in [*names, "all"]:
        for way in ways:
            some = [row for row in rows if row["way"] == way and task in (row["task"], "all")]
            if not some:
                continue
            g = group(some)
            cost = "-" if g["usd"] is None else f"{g['usd']:.4f}"
            lines.append(
                f"| {task} | {way} | {g['success']}/{g['runs']} | {g['model_calls']:g} | {g['input_tokens']:,.0f} "
                f"| {g['cached_tokens']:,.0f} | {g['output_tokens']:,.0f} | {g['seconds']:.1f} ({g['slowest']:.1f}) "
                f"| {g['tool_errors']:g} | {g['questions']} | {cost} |"
            )
    return "\n".join(lines)


def main() -> None:
    names = sys.argv[1:]
    if names[:1] == ["--csv"]:
        write_numbers(load([Path(name) for name in names[2:]]), Path(names[1]))
        return
    rows = load([Path(name) for name in names])
    for suite in dict.fromkeys(row["suite"] for row in rows):
        some = [row for row in rows if row["suite"] == suite]
        about = sorted({f"{row['model']}, {row['system']}, Hermes {row['hermes']}" for row in some})
        print(f"### {suite}\n\nMedians. {'; '.join(about)}\n\n{table(some)}\n")


if __name__ == "__main__":
    main()
