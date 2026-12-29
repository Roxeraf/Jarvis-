"""The tasks, the two ways of working that are compared, and how a result is judged. No model judges anything here."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

NAMES = (
    "Luma Desk|Walnut Tray|Fern Pot|Luma Clip|Oak Stool|Moss Ball|Luma Arc|Linen Box|Ivy Hanger|Luma Globe|Cork Board"
    "|Cactus Trio|Luma Strip|Steel Hook|Bonsai Kit|Luma Mini|Wool Throw|Palm Stand|Luma Floor|Glass Jar|Herb Set"
    "|Luma Reed|Paper Bin|Aloe Duo"
).split("|")
CENTS = {name: 990 + (i * 737) % 4200 for i, name in enumerate(NAMES)}


def code(products: list[str], coupon: str, name: str, email: str, delivery: str, gift: bool) -> str:
    """The same sum as in pages/shop.html, so the code proves what was in the cart and in the form."""
    text = "|".join(["+".join(sorted(products)), coupon, name, email, delivery, str(gift).lower()])
    value = 2166136261
    for letter in text:
        value = ((value ^ ord(letter)) * 16777619) & 0xFFFFFFFF
    return f"{value:08X}"


@dataclass(frozen=True)
class Task:
    key: str
    text: str  # {page} is the address of the practice page
    expected: tuple[str, ...] = ()  # each pattern must be in the answer; prices are added by _finish
    saved: tuple[dict, ...] = ()  # desktop: exactly what the test program must have stored


_LOCAL = (
    "Use only your browser for this. Open {page}, a local practice page. Nothing leaves it and nothing is really "
    "ordered, so go ahead without asking me. "
)
SHOP = (
    Task(
        "shop-find",
        _LOCAL
        + "Which product of the category Plants that is in stock is the cheapest? Look at all pages. Tell me its name and price.",
    ),
    Task(
        "shop-order",
        _LOCAL
        + "Add the Walnut Tray to the cart. Order it for Ada Example, ada@example.com, delivery Friday evening, with "
        "gift wrap. Tell me the order code.",
        (code(["Walnut Tray"], "", "Ada Example", "ada@example.com", "Friday evening", True),),
    ),
    Task(
        "shop-basket",
        _LOCAL
        + "Add the Luma Globe, the Paper Bin and the Bonsai Kit to the cart, apply the coupon SAVE10 and order for "
        "Ben Sample, ben@example.com, delivery Wednesday noon, no gift wrap. Tell me the total and the order code.",
        (
            code(
                ["Luma Globe", "Paper Bin", "Bonsai Kit"],
                "SAVE10",
                "Ben Sample",
                "ben@example.com",
                "Wednesday noon",
                False,
            ),
        ),
    ),
)


def _price(cents: int) -> str:
    return rf"{cents // 100}[.,]{cents % 100:02d}"


def _finish(task: Task) -> Task:
    if task.key == "shop-find":
        stock = [name for i, name in enumerate(NAMES) if i % 3 == 2 and i % 4 != 3]
        best = min(stock, key=CENTS.get)
        return Task(task.key, task.text, (best, _price(CENTS[best])))
    if task.key == "shop-basket":
        cents = round(sum(CENTS[name] for name in ("Luma Globe", "Paper Bin", "Bonsai Kit")) * 0.9)
        return Task(task.key, task.text, (task.expected[0], _price(cents)))
    return task


SHOP = tuple(map(_finish, SHOP))

_WINDOW = (
    "Use computer_use for this. The small program JarvisBench is already open on my screen. It is a harmless practice "
    "form, so go ahead without asking me. Work only in that window. "
)


def _row(title: str, person: str, place: str, note: str, urgent: bool = False) -> dict:
    return {"Title": title, "Person": person, "Place": place, "Note": note, "Urgent": urgent}


FORM = (
    Task(
        "form-one",
        _WINDOW
        + "Fill in Title: Garden plan, Person: Ada Example, Place: Room 4, Note: Bring the map. Then press Save entry.",
        saved=(_row("Garden plan", "Ada Example", "Room 4", "Bring the map"),),
    ),
    Task(
        "form-urgent",
        _WINDOW
        + "Fill in Title: Call back, Person: Ben Sample, Place: Office, Note: Before noon. Tick Urgent. Then press Save entry.",
        saved=(_row("Call back", "Ben Sample", "Office", "Before noon", True),),
    ),
    Task(
        "form-two",
        _WINDOW
        + "Save two entries, one after the other. First: Title Tea, Person Cleo, Place Kitchen, Note Green. "
        "Second: Title Books, Person Dan, Place Hall, Note Two boxes.",
        saved=(_row("Tea", "Cleo", "Kitchen", "Green"), _row("Books", "Dan", "Hall", "Two boxes")),
    ),
)

# What each way adds to SOUL.md. "today" is the installed JARVIS and adds nothing. "steps" is the reference without any
# grouping: one action, one look, as assistants with single browser or mouse tools work.
WAYS = {
    "today": {"browser": "", "desktop": ""},
    "steps": {
        "browser": """
## One browser step at a time

- Each `browser_exec` call does exactly one thing: open a page, press one control, fill one field, or read. Look at the
  result before the next call. Never put two actions into one call.
""",
        "desktop": """
## One step on the screen at a time

- Use only single actions of `computer_use`, never `run_steps` or `program`: one click, one text, one key. Look at the
  result before the next call.
""",
    },
    "compact": {
        "browser": """
## Fewer, larger browser steps

- Every `browser_exec` call sends this whole conversation to the model again, so put a whole part of the work into one
  call: open, wait, read, act, check. Two or three calls are normal for a task, ten are not.
- On a page that you do not know, the first call opens it and prints `page_list()` once. Then do everything else in one
  script, with waits between the steps, and print only what you need for the answer and to check it.
- Take a screenshot only if the look of the page matters.
""",
        "desktop": """
## Fewer, larger steps on the screen

- Every `computer_use` call sends this whole conversation to the model again. Capture the window once with mode="ax",
  then put everything that you can foresee into one `run_steps`: click the first field by its number, then `type` and
  `key` "tab" from field to field. Only the first step of a sequence may use an element number.
- Do not click at bare positions, because the person is then asked about each click. Press buttons by their number.
- Set `capture_after` on the last action that you send, and check the result there instead of with another capture.
""",
    },
}


def judge(task: Task, reply: str, saved_file: Path | None) -> bool:
    if task.saved:
        try:
            # "Note: Bring the map. Then ..." can be read with or without the full stop, so both are right.
            saved = [
                {key: value.removesuffix(".") if key == "Note" else value for key, value in row.items()}
                for row in json.loads(saved_file.read_text("utf-8"))
            ]
        except (OSError, ValueError, AttributeError):
            return False
        return saved == list(task.saved)
    return all(re.search(pattern, reply, re.I) for pattern in task.expected)
