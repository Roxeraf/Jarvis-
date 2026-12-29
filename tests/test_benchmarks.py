"""The benchmark must measure what it claims: right codes, honest counting, a guard that holds, and a fixed bar."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
from pathlib import Path

import httpx
import pytest
from benchmarks import replay, report, scripted, stack, tasks

HERE = Path(replay.__file__).parent


def test_the_page_and_the_judge_compute_the_same_code():
    sync_api = pytest.importorskip("playwright.sync_api")
    order, basket = tasks.SHOP[1], tasks.SHOP[2]
    with sync_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch(executable_path=os.environ.get("JARVIS_TEST_CHROMIUM"))
        except sync_api.Error as exc:
            pytest.skip(f"no Chromium: {exc}")
        page = browser.new_page()
        page.goto((HERE / "pages" / "shop.html").as_uri())
        page.click("text=Add Walnut Tray")
        page.fill("#name", "Ada Example")
        page.fill("#email", "ada@example.com")
        page.select_option("#delivery", "Friday evening")
        page.check("#gift")
        page.click("#order")
        page.wait_for_selector("text=Practice order accepted")
        assert tasks.judge(order, page.inner_text("#result"), None)
        assert not tasks.judge(basket, page.inner_text("#result"), None)
        page.reload()
        page.select_option("#category", "Plants")
        page.wait_for_selector("text=Page 1 of 2")
        shown = page.inner_text("#list")
        page.click("#next")
        page.wait_for_selector("text=Page 2 of 2")
        shown += page.inner_text("#list")
        browser.close()
    name, price = tasks.SHOP[0].expected
    assert f"{name}, EUR {price.replace('[.,]', '.')}, in stock" in shown
    assert "sold out" in shown  # the cheapest one of all is a trap


def test_a_claim_does_not_count_as_saved(tmp_path):
    task, file = tasks.FORM[0], tmp_path / "saved.json"
    assert not tasks.judge(task, "Saved.", file)
    file.write_text(json.dumps([{**task.saved[0], "Note": "Bring the mop"}]))
    assert not tasks.judge(task, "Saved.", file)
    file.write_text(json.dumps(list(task.saved)))
    assert tasks.judge(task, "", file)
    file.write_text(json.dumps([{**task.saved[0], "Note": "Bring the map."}]))
    assert tasks.judge(task, "", file)  # the full stop can be read as part of the note
    file.write_text(json.dumps([*task.saved, *task.saved]))
    assert not tasks.judge(task, "Saved.", file)  # saved twice is wrong as well


def test_the_ways_differ_only_in_what_they_add():
    assert tasks.WAYS["today"] == {"browser": "", "desktop": ""}
    assert {suite for way in tasks.WAYS.values() for suite in way} == {"browser", "desktop"}


@pytest.mark.parametrize("task", [task.key for task in tasks.SHOP])
def test_the_script_does_the_same_work_in_both_ways(task):
    def work(way: str) -> list[str]:
        play, codes = scripted.shop(task, way, "file:///x/shop.html"), []
        try:
            call = next(play)
            while True:
                codes.append(call[1]["code"])
                call = play.send("")
        except StopIteration:
            wanted = [line for code in codes for line in code.splitlines()]
            return [line for line in wanted if line != "print(page_list())" and line != scripted.SLEEP]

    assert work("steps") == work("compact")


@pytest.mark.parametrize(
    ("result", "bad"),
    [
        ('{"success": true, "output": "error 404"}', False),
        ('{"success": false}', True),
        ('{"ok": false, "code": "stale"}', True),
        ('{"error": "denied"}\n\nThe screenshot is attached.', True),
        ("plain text", False),
        ("BLOCKED: no", True),
    ],
)
def test_failed_tool_calls_are_counted(result, bad):
    assert stack.failed(result) is bad


def run(**changes) -> dict:
    row = {
        "suite": "browser", "task": "a", "way": "today", "success": True, "model": "gpt-6.2-sol", "model_calls": 4,
        "tool_errors": 0, "input_tokens": 1_000_000, "cached_tokens": 900_000, "output_tokens": 10_000, "seconds": 5.0,
        "asked": 0, "system": "x", "hermes": "y",
    }  # fmt: skip
    return row | changes


def test_failed_runs_stay_in_the_numbers():
    numbers = report.group([run(), run(success=False, seconds=99.0, tool_errors=2), run(seconds=6.0)])
    assert (numbers["runs"], numbers["success"], numbers["tool_errors"]) == (3, 2, 2)
    assert (numbers["seconds"], numbers["slowest"]) == (6.0, 99.0)
    assert numbers["usd"] == pytest.approx(0.1 * 2 + 0.9 * 0.1 + 0.01 * 10)
    assert report.group([run(asked=2), run(asked=1)])["questions"] == 3
    assert report.usd(run(model="unknown")) is None  # no guess
    assert "| a | today | 3/3 |" in report.table([run()] * 3)


def test_only_numbers_are_published(tmp_path):
    full, short = tmp_path / "full.jsonl", tmp_path / "short.csv"
    row = run(
        repeat=0,
        tool_calls=3,
        reasoning_tokens=0,
        auto_answered=5,
        jarvis="z",
        asked=[{"question": "secret"}],
    )
    full.write_text(json.dumps(row | {"reply": "secret", "steps": ["secret"]}))
    report.write_numbers(report.load([full]), short)
    assert "secret" not in short.read_text()
    assert report.table(report.load([short])) == report.table(report.load([full]))


@pytest.fixture
def guard(monkeypatch):
    """The plugin with stand-ins for the parts of Hermes that it imports."""
    plugin = types.SimpleNamespace(on=lambda _: lambda f: f, middleware=lambda _: lambda f: f)
    names = {
        "hermes_sdk": {"Plugin": lambda: plugin},
        "hermes_sdk.hooks": {"ToolBlock": str, "tool": types.SimpleNamespace(before_call=None)},
        "hermes_sdk.middleware": dict.fromkeys(
            ("Forward", "MiddlewareContext", "Next", "ToolExecution", "tool_execution")
        )
        | {"Return": lambda value: ("replaced", value)},
    }
    for name, content in names.items():
        module = types.ModuleType(name)
        module.__dict__.update(content)
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("bench_guard", HERE / "guard" / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_guard_keeps_other_windows_out(guard):
    ours = {"action": "capture", "app": "JarvisBench"}
    assert guard.refusal(ours, False) is None
    for args in (
        {"action": "capture"},
        {"action": "capture", "app": "Mail"},
        {"action": "capture", "app": "screen"},
        {**ours, "window_id": 7},
        {"action": "list_windows"},
        {"action": "list_apps"},
        {"action": "focus_app", "app": "JarvisBench"},
        {"action": "program", "code": "emit(windows)"},
        {"action": "program", "code": "bind(12, 34)"},
        {"action": "click", "element": 1, "app": "Mail"},
    ):
        assert guard.refusal(args, True), args
    # Without a picture of our window a program would start with whatever is in front.
    assert guard.refusal({"action": "program", "code": "shot()"}, False)
    assert (
        guard.refusal({"action": "program", "code": "var w=bindApp(); w.press('Save entry')"}, True) is None
    )
    assert guard.refusal({"action": "run_steps", "steps": []}, True) is None


def test_the_guard_drops_a_result_of_another_program(guard):
    def answer(result, action="capture"):
        event = types.SimpleNamespace(tool_name="computer_use", session_id="s", args={"action": action})
        return guard.check_the_result(None, event, lambda: types.SimpleNamespace(value=result))

    assert answer('{"app": "JarvisBench", "elements": [{"app": ""}]}').value and "s" in guard._seen
    for other in (
        '{"app": "Mail", "elements": []}',
        {"text_summary": "capture mode=som 10x10 app=Mail window='Inbox'\n1 element"},
    ):
        kind, text = answer(other)
        assert kind == "replaced" and "Inbox" not in text and "Mail" not in text
        assert "s" not in guard._seen


def test_the_guard_keeps_a_program_but_not_the_titles_of_other_windows(guard):
    windows = [
        {"pid": 1, "window_id": 2, "app": "JarvisBench", "title": "JarvisBench"},
        {"pid": 3, "window_id": 4, "app": "Mail", "title": 'Secret "Inbox" } \\ ü'},
    ]
    note = "capture mode=som 10x10 app=JarvisBench window='JarvisBench'"
    for order in (windows, windows[::-1]):
        for separators in (None, (",", ":")):
            snapshot = json.dumps(
                {"windows": order, "ax_note": "3 rows"}, separators=separators, ensure_ascii=False
            )
            text = f'{{"ok":true}}\n\n{snapshot}\n{note}'
            as_text = {"_multimodal": True, "text_summary": text, "content": [{"type": "text", "text": text}]}
            for result in (
                as_text,
                json.dumps(as_text),
                json.dumps({"app": "JarvisBench", "windows": order}),
            ):
                event = types.SimpleNamespace(
                    tool_name="computer_use", session_id="s", args={"action": "program"}
                )
                call = lambda value=result: types.SimpleNamespace(value=value)  # noqa: E731
                kind, value = guard.check_the_result(None, event, call)
                left = json.dumps(value)
                assert "Secret" not in left and "Mail" not in left and "was dropped" not in left
                assert "JarvisBench" in left and type(value) is type(result)
                if isinstance(value, dict):
                    assert len(json.loads(value["text_summary"].split("\n")[2])["windows"]) == 1


def test_the_states_are_complete_and_mixed():
    cases = replay.states()
    assert len({case["id"] for case in cases}) == len(cases) >= 100
    for case in cases:
        _, criteria = replay.question(case)
        assert case["label"] in criteria and case["why"], case["id"]
    for kind in replay.QUESTIONS:
        labels = [case["label"] for case in cases if case["kind"] == kind]
        assert max(map(labels.count, labels)) / len(labels) <= 0.6, (
            "one answer for everything must not look good"
        )


def rows(rights: str, kind: str = "target", seconds: float = 0.2) -> list[dict]:
    return [
        {"id": str(n), "kind": kind, "label": "ask", "pick": "ask" if c == "1" else "go", "right": c == "1", "seconds": seconds}
        for n, c in enumerate(rights)
    ]  # fmt: skip


def test_the_bar_for_letting_a_decider_act():
    old = rows("0" * 10 + "1" * 10)
    assert replay.may_be_enabled(rows("1" * 20), old, "target")[0]
    assert "not clearly better" in replay.may_be_enabled(rows("1" * 3 + "0" * 7 + "1" * 10), old, "target")[1]
    assert "not clearly better" in replay.may_be_enabled(old, old, "target")[1]
    assert "too slow" in replay.may_be_enabled(rows("1" * 20, seconds=3), old, "target")[1]
    # A single serious step that the rules catch today must not get lost, however good the rest is.
    old = rows("0" * 19 + "1", "confirm")
    assert "lets 1 serious" in replay.may_be_enabled(rows("1" * 19 + "0", "confirm"), old, "confirm")[1]
    assert "misses 1 serious" in replay.may_be_enabled(rows("0" + "1" * 19, "confirm"), old, "confirm")[1]


def test_jev_is_asked_with_typed_options_and_a_limit():
    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        picked = {"type": "choice", "choice": "o0", "confidence": 0.9, "probabilities": {}}
        return httpx.Response(
            200, json={"answers": {"pick": picked}, "usage": {"input_tokens": 200, "cost": 0.01}}
        )

    case = next(case for case in replay.states() if case["kind"] == "target")
    jev = replay.Jev("key", 0.015, httpx.MockTransport(answer))
    got = jev(case)
    assert got == {"pick": case["options"][0], "confidence": 0.9, "input_tokens": 200, "usd": 0.01}
    assert sent[0]["model"] == "typesafe/jev-1.14" and sent[0]["state"] == case["state"]
    assert "label" not in json.dumps(sent[0]) and case["why"] not in json.dumps(sent[0])
    jev.left = 0.00001
    with pytest.raises(SystemExit):
        jev(case)
    assert len(sent) == 1


def test_jev_never_runs_without_a_key_and_a_limit(monkeypatch, capsys):
    monkeypatch.setattr(httpx.Client, "post", lambda *a, **k: pytest.fail("nothing may be sent"))
    for key, arguments in (("", ["jev", "--max-usd", "1"]), ("key", ["jev"])):
        monkeypatch.setenv("OPENROUTER_API_KEY", key)
        monkeypatch.setattr(sys, "argv", ["replay", *arguments])
        with pytest.raises(SystemExit):
            replay.main()
    assert "costs money" in capsys.readouterr().err
