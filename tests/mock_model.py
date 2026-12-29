"""A scripted, OpenAI-compatible model on localhost, so that a real Hermes can run without any account."""

from __future__ import annotations

import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def text_of(message: dict) -> str:
    content = message.get("content") or ""
    return content if isinstance(content, str) else " ".join(p.get("text", "") for p in content)


def think(body: dict) -> dict:
    """Return the assistant message for one request."""
    messages = body["messages"]
    tools = {t["function"]["name"] for t in body.get("tools", [])}
    last = messages[-1]
    text = text_of(last)
    if last["role"] == "tool":
        if "awaiting_approval" in text:
            return {"content": "I prepared the task. It starts as soon as you approve it."}
        return {"content": f"The tool answered: {text[:1500] + (text[-600:] if len(text) > 1500 else '')}"}
    if "[JARVIS job report]" not in text:
        if "they failed" in text and "[repair:" in text:
            text = text[text.index("[repair:") :].replace("[repair:", "[tool:", 1)
        text = text.split("[repair:")[0]
    if "[JARVIS job report]" not in text and (wanted := re.search(r"\[tool:(\w+) (\{.*\})\]", text, re.S)):
        call = {"name": wanted[1], "arguments": wanted[2]}
        if wanted[1] not in tools:
            return {"content": f"I have no tool {wanted[1]}. I have: {', '.join(sorted(tools))}"}
        return {"content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": call}]}
    if "[JARVIS job report]" in text:
        commit = re.search(r"^Commit: (\w+)", text, re.M)
        passed = "clean clone: passed" in text
        said = f"The tests {'passed' if passed else 'did not pass'} on commit `{commit[1][:10] if commit else 'none'}`."
        if "SIMULATED" in text:
            said += " The work itself was simulated."
        if "VERDICT: ACCEPT" in text:
            said += f"\n\nVERDICT: {'ACCEPT' if passed else 'REJECT'}"
        return {"content": said}
    if "jarvis_start_job" in tools and (wanted := re.search(r"\b(?:build|baue?)\b(.*)", text, re.I | re.S)):
        given = {"project": "demo", "title": "Build " + wanted[1].strip()[:50], "instructions": text}
        call = {"name": "jarvis_start_job", "arguments": json.dumps(given)}
        return {"content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": call}]}
    if "my name" in text.lower() and "?" in text:
        known = re.findall(
            r"my name is (\w+)", " ".join(text_of(m) for m in messages[:-1] if m["role"] == "user"), re.I
        )
        return {"content": f"Your name is {known[-1]}." if known else "I do not know your name."}
    if "identity" in text.lower():
        system = " ".join(text_of(m) for m in messages if m["role"] == "system")
        return {"content": "I am JARVIS." if "You are JARVIS" in system else "I am not JARVIS."}
    return {"content": f"You said: {text}"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, kind: str, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._send("application/json", b'{"object": "list", "data": [{"id": "mock-1", "object": "model"}]}')

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if log := os.environ.get("JARVIS_MODEL_LOG"):  # tests read here what a model really gets to see
            with open(log, "a", encoding="utf-8") as file:
                file.write(json.dumps(body) + "\n")
        message = {"role": "assistant", **think(body)}
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        base = {"id": "mock", "created": 1, "model": "mock-1"}
        if not body.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            answer = {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
            self._send("application/json", json.dumps(answer).encode())
            return
        for index, call in enumerate(message.get("tool_calls", [])):
            call["index"] = index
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
