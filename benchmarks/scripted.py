"""A scripted model that works through the tasks without a mistake, step by step or compactly.

It proves that the way through JARVIS, Hermes, the sandbox and the browser works, and it shows how much text each way
sends. It says nothing about how well a real model does. Tokens are estimated as four characters each, and the cached
part is what a request has in common with the one before.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

Play = Generator[tuple[str, dict], str, str]


def web(code: str) -> tuple[str, dict]:
    return "browser_exec", {"code": code}


SET = "js({!r})"


def _js(text: str) -> str:
    return SET.format(text)


def _field(name: str, value: str) -> str:
    return _js(f"document.getElementById('{name}').value = '{value}'")


def _press(name: str) -> str:
    return _js(f"document.getElementById('{name}').click()")


def _add(product: str) -> str:
    return _js(
        f"[...document.querySelectorAll('li button')].find(b => b.textContent === 'Add {product}').click()"
    )


def _kind(kind: str) -> str:
    return _js(
        f"(() => {{const s = document.getElementById('category'); s.value = '{kind}'; s.onchange()}})()"
    )


READ = "print(js('document.getElementById(\"list\").innerText'))"
RESULT = "print(js('document.getElementById(\"result\").innerText'))"
OPEN, SLEEP = "new_tab({page!r})\nwait_for_load()", "import time; time.sleep(0.6)"
SHOP = {
    "shop-find": [OPEN, _kind("Plants"), SLEEP, READ, _press("next"), SLEEP, READ],
    "shop-order": [
        OPEN, SLEEP, _add("Walnut Tray"), _field("name", "Ada Example"), _field("email", "ada@example.com"),
        _field("delivery", "Friday evening"), _press("gift"), _press("order"), SLEEP, RESULT,
    ],
    "shop-basket": [
        OPEN, _kind("Lamps"), SLEEP, _add("Luma Globe"),
        _kind("Plants"), SLEEP, _add("Bonsai Kit"), _kind("Home"), SLEEP, _press("next"), SLEEP, _add("Paper Bin"),
        _field("coupon", "SAVE10"), _press("apply"), _field("name", "Ben Sample"), _field("email", "ben@example.com"),
        _field("delivery", "Wednesday noon"), _press("order"), SLEEP, RESULT,
    ],
}  # fmt: skip


def shop(task: str, way: str, page: str) -> Play:
    steps, seen = [step.replace("{page!r}", repr(page)) for step in SHOP[task]], ""
    if way == "compact":
        yield web(steps[0] + "\nprint(page_list())")
        seen = yield web("\n".join(steps[1:]))
    else:
        yield web(steps[0])
        for step in steps[1:]:
            if step != SLEEP:  # looks at the page after each action, as a careful model does
                seen += yield web(f"{SLEEP}\n{step}\nprint(page_list())")
    if task == "shop-find":
        rows = re.findall(r"([A-Z][\w ]+), EUR (\d+\.\d\d), in stock", seen.replace("\\n", "\n"))
        return ", EUR ".join(min(rows, key=lambda row: float(row[1]), default=("nothing", "0")))
    return " ".join(re.findall(r"Practice order accepted[^\"\\]*", seen)[-1:])


FIELDS = ("Title", "Person", "Place", "Note")
FORM = {
    "form-one": [("Garden plan", "Ada Example", "Room 4", "Bring the map", False)],
    "form-urgent": [("Call back", "Ben Sample", "Office", "Before noon", True)],
    "form-two": [("Tea", "Cleo", "Kitchen", "Green", False), ("Books", "Dan", "Hall", "Two boxes", False)],
}


AT = "const at = n => click(...ax.find(e => e.label === n && !/label|static/i.test(e.role)).center);"


def number(seen: str, name: str) -> int:
    """The number of a control in the last list. A label in front of a field may have the same name."""
    rows = json.loads(seen.split("\n\n", 1)[0])["elements"]
    return next(r["index"] for r in rows if r["label"] == name and r["role"] not in ("AXStaticText", "label"))


def form(task: str, way: str) -> Play:
    look = {"action": "capture", "mode": "ax", "app": "JarvisBench"}
    front = {"delivery_mode": "foreground"}  # Linux has no other way to click into a field

    def click(name: str) -> tuple[str, dict]:
        return "computer_use", {"action": "click", "element": number(seen, name), **front}

    seen = yield "computer_use", {**look, "mode": "som"} if way == "points" else look
    for *texts, urgent in FORM[task]:
        if way == "compact":
            steps = [{"action": "click", "element": number(seen, "Title")}]
            for text in texts:
                steps += [{"action": "type", "text": text}, {"action": "key", "keys": "tab"}]
            yield "computer_use", {"action": "run_steps", "steps": steps[:-1], **front}
            seen = yield "computer_use", look
        elif (
            way == "points"
        ):  # what the real model often does: a program that clicks at the middle of each field
            fill = [f"at({name!r}); type({text!r});" for name, text in zip(FIELDS, texts, strict=True)]
            for part in (" ".join(fill) + (" at('Urgent');" if urgent else ""), "at('Save entry');"):
                seen = yield "computer_use", {"action": "program", "code": f"{AT} {part}", **front}
            continue
        else:
            for name, text in zip(FIELDS, texts, strict=True):
                yield click(name)
                yield "computer_use", {"action": "type", "text": text, **front}
                seen = yield "computer_use", look
        if urgent:
            yield click("Urgent")
            seen = yield "computer_use", look
        yield click("Save entry")
        seen = yield "computer_use", look
    return "Saved."


def text_of(message: dict) -> str:
    content = message.get("content") or ""
    return content if isinstance(content, str) else " ".join(part.get("text", "") for part in content)


def think(messages: list[dict]) -> dict:
    """Play the script again from its start with the answers so far. So the model needs no memory of its own."""
    at = max(i for i, m in enumerate(messages) if m["role"] == "user" and "[play:" in text_of(m))
    task, way = re.search(r"\[play:([\w-]+)/(\w+)\]", text_of(messages[at])).groups()
    page = re.search(r"file://\S+\.html", text_of(messages[at]))
    play = shop(task, way, page[0]) if page else form(task, way)
    answers = [text_of(m) for m in messages[at + 1 :] if m["role"] == "tool"]
    try:
        name, arguments = next(play)
        for answer in answers:
            name, arguments = play.send(answer)
    except StopIteration as end:
        return {"role": "assistant", "content": end.value or "Nothing found."}
    except (KeyError, RuntimeError, ValueError) as exc:
        return {
            "role": "assistant",
            "content": f"The script does not fit: {exc!r}. Last answer: {answers[-1:]}",
        }
    call = {"name": name, "arguments": json.dumps(arguments)}
    calls = [{"index": 0, "id": f"call_{len(answers)}", "type": "function", "function": call}]
    return {"role": "assistant", "content": None, "tool_calls": calls}


_before: dict[str, str] = {}


def count(body: dict) -> tuple[int, int]:
    text = json.dumps([body.get("tools"), body["messages"]], ensure_ascii=False)
    first = next((text_of(m) for m in body["messages"] if "[play:" in text_of(m)), "")
    old, same = _before.get(first, ""), 0
    while same < min(len(old), len(text)) and old[same : same + 256] == text[same : same + 256]:
        same += 256
    _before[first] = text
    return len(text) // 4, min(same, len(text)) // 4


class Handler(BaseHTTPRequestHandler):
    def _send(self, kind: str, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send("application/json", b'{"object": "list", "data": [{"id": "scripted", "object": "model"}]}')

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if any("[play:" in text_of(m) for m in body["messages"] if m["role"] == "user"):
            message = think(body["messages"])
            if len(sys.argv) > 2:
                with open(sys.argv[2], "a", encoding="utf-8") as file:
                    file.write(json.dumps(body) + "\n")
        else:
            message = {"role": "assistant", "content": "OK"}
        sent, cached = count(body)
        out = len(json.dumps(message)) // 4
        usage = {"prompt_tokens": sent, "completion_tokens": out, "total_tokens": sent + out}
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        base = {"id": "scripted", "created": 1, "model": "scripted"}
        if not body.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            answer = {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
            self._send("application/json", json.dumps(answer).encode())
            return
        chunks = [
            {"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage},
        ]
        lines = [f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **c})}\n\n" for c in chunks]
        self._send("text/event-stream", ("".join(lines) + "data: [DONE]\n\n").encode())

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
