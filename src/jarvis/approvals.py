"""Questions to the person: what an action is, what may happen, and which answers count.

Everything here is decided by the gateway from facts that it holds itself. The model neither names the risk of an
action nor chooses the possible answers. Four rules hold for each decision, from every client:

- An approval belongs to exactly the action that the person saw. `digest` stands for it, and a changed action needs a
  new look.
- Only one decision counts. The gateway reserves the question before it answers Hermes.
- A form of question that the gateway does not know is refused. So is one that changes while it waits.
- There is no lasting permission. Using the screen, and sending to named websites, can be allowed for a short time in
  one conversation. Everything else is allowed once.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import time
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING

from . import screen_rules
from .config import Config
from .hermes import HermesClient, HermesError
from .store import Conflict, Store, fingerprint

if TYPE_CHECKING:
    from .jobs import JobEngine

MINUTES = 30  # how long a permission lasts, the only choice besides "once"
PLUGIN_RULE = re.compile(r"^<(\w+)> \(plugin approval rule\)$")
SCREEN_STEP = "computer_use: "
SEND = re.compile(r"^Send data to ([a-z0-9.-]+(?:, [a-z0-9.-]+)*)\?\s*$")
THE_STEP = "The step:"
# What Hermes adds to a question for abilities that JARVIS does not use, such as schedules, mail or edits of files.
FOREIGN = ("approval_kind", "jobs", "effect", "edit", "file_diff")

LEVELS = {
    "low": "Low risk",
    "external": "Leaves this computer",
    "irreversible": "Hard to undo",
    "unclear": "Effect not known",
}
_MONEY = re.compile(
    r"\b(buy|order|place order|pay|purchase|checkout|subscribe|donate|transfer|book(?!mark)|kauf|jetzt kauf|bestell"
    r"|bezahl|zahl|kasse|abonnier|spenden|überweis|buchen"
    r"|acheter|payer|comprar|pagar|(?:eur|usd|gbp|chf)\b)|[€$£]\s?\d|\d\s?[€$£]",
    re.I,
)
_LOSS = re.compile(
    r"\b(delete|remove|erase|trash|discard|empty|uninstall|replace|overwrite|reset|restore|lösch|entfern|papierkorb"
    r"|verwerf|leeren|deinstallier|ersetz|überschreib|zurücksetz|wiederherstell|kündig|storn|backspace"
    r"|entleer|supprimer|eliminar|borrar|close .*\baccount|konto schließen|don['’]?t save|nicht (?:sichern|speichern))",
    re.I,
)
_SENDING = re.compile(
    r"\b(send|submit|post(?!eingang)|publish|share|call|senden|absenden|abschicken|schicken|posten|veröffentlich|teilen|anruf"
    r"|merge|deploy|invite|einlad|comment|kommentier|join|beitreten|envoyer|enviar)",
    re.I,
)


def this_computer() -> str:
    return socket.gethostname().split(".")[0] or "this computer"


def _on_screen(step: str, file: Path) -> tuple[str, str, str]:
    """Hermes asks about "click element #12". The jarvis-box plugin wrote down what that is, and where."""
    try:
        shown = json.loads(file.read_text("utf-8"))
        file.unlink()  # it describes this one step
        if shown["step"] == step:
            return shown["named"], shown["app"], shown["window"]
    except (OSError, ValueError, KeyError):
        pass
    return step, "", ""


def _prompt_digest(control: dict) -> str:
    """Hermes counts down the time that is left, so only the parts that mean something are compared."""
    names = ("kind", "command", "description", "question", "runs_on", "why", *FOREIGN)
    return fingerprint(json.dumps({k: control.get(k) for k in names}, sort_keys=True, default=str))


def _prompt_id(control: dict) -> str | None:
    return control.get("prompt_id") or control.get("request_id")


class Approvals:
    def __init__(self, config: Config, store: Store, clients: dict[str, HermesClient]):
        self.config, self.store, self.clients = config, store, clients
        self.engine: JobEngine | None = None  # set by app.py, because the engine needs the chat first
        for row in store.release_approvals():  # the gateway stopped while it passed on a decision
            self._write_permissions(row)

    # -- questions of Hermes ---------------------------------------------------------------------------------

    async def ask(self, conversation: dict, run_id: str, control: dict) -> bool:
        """Take one open question of a run. True means that the gateway answered it by itself."""
        prompt, generation = _prompt_id(control), control.get("execution_generation")
        if not prompt or generation is None:
            return False
        body = control.get("payload") if isinstance(control.get("payload"), dict) else {}
        control = {**control, **body}
        ref, now = f"{run_id}:{prompt}", _prompt_digest(control)
        client = self.clients[conversation["context"]]
        known = self.store.one("SELECT * FROM approvals WHERE kind='hermes' AND ref=?", ref)
        if known:
            if known["state"] == "pending" and known["payload"].get("prompt") != now:
                self.store.settle_approval(
                    known["id"], "refused", "JARVIS", note="The action changed while it waited for you"
                )
                known["state"] = "refused"
            if known["state"] != "refused":
                return False
            await self._refuse(client, run_id, control)
            return True

        action, title, detail, facts = self._recognize(conversation, control)
        if action == "screen_step":
            allowed = self.permission(conversation["id"], "screen")
            if allowed and not screen_rules.needs_person(facts["step"], facts["app"], facts["window"]):
                with contextlib.suppress(HermesError):  # asked again with the next look at the run
                    await client.approve(run_id, prompt, generation, "once")
                    self.store.emit(
                        conversation["context"],
                        "computer.step",
                        {"step": facts["step"], "app": facts["app"], "permission": allowed["id"]},
                        conversation=conversation["id"],
                    )
                return True
        payload = {
            "run_id": run_id, "prompt_id": prompt, "generation": generation, "prompt": now, "action": action,
            "facts": facts, "why": str(control.get("why") or "")[:500], "expires_at": control.get("deadline_at"),
        }  # fmt: skip
        with self.store.tx():
            row = self.store.request_approval(
                context=conversation["context"],
                conversation_id=conversation["id"],
                kind="hermes",
                ref=ref,
                title=title,
                detail=detail,
                payload=payload,
            )
            if action == "unknown":
                self.store.settle_approval(row["id"], "refused", "JARVIS", note=facts["reason"])
        if action == "unknown":
            await self._refuse(client, run_id, control)
            return True
        return False

    async def _refuse(self, client: HermesClient, run_id: str, control: dict) -> None:
        prompt, generation = _prompt_id(control), control["execution_generation"]
        with contextlib.suppress(HermesError):  # tried again with the next look at the run
            if control.get("kind") == "clarify":
                await client.skip_question(run_id, prompt, generation)
            else:
                await client.approve(run_id, prompt, generation, "deny")

    def _recognize(self, conversation: dict, control: dict) -> tuple[str, str, str, dict]:
        """The kind of an action, its title, its exact text and its facts. Anything unfamiliar is `unknown`."""
        title = str(control.get("description") or control.get("question") or "Hermes asks for permission")
        command = str(control.get("command") or "")

        def unknown(reason: str) -> tuple[str, str, str, dict]:
            return "unknown", title.split("\n")[0][:200], command or title, {"reason": reason}

        if control.get("kind", "approval") != "approval" or any(control.get(name) for name in FOREIGN):
            return unknown("JARVIS does not know this kind of action")
        if "once" not in control.get("choices", ["once"]) or not command:
            return unknown("JARVIS cannot tell what exactly would happen")
        if rule := PLUGIN_RULE.match(command):
            question, _, rest = title.partition("\n")
            told, _, step = rest.partition(THE_STEP)
            if told.strip() or not step.strip():
                return unknown(
                    "The plugin of JARVIS in Hermes is out of date. Run `jarvis hermes setup --force`."
                )
            if rule[1] in ("computer_use", "open_on_screen") and question == screen_rules.QUESTION:
                return "screen_access", question, step.strip(), {}
            if rule[1] == "browser_exec" and (hosts := SEND.match(question)):
                return "browser_send", question.strip(), step.strip("\n"), {"hosts": hosts[1].split(", ")}
            return unknown("JARVIS does not know this kind of action")
        if command.startswith(SCREEN_STEP):
            box = self._box(conversation)
            step, app, window = _on_screen(command.removeprefix(SCREEN_STEP), box / "screen.json")
            detail = f"{step}\nProgram: {app}, window: {window}" if app else step
            facts = {"step": step, "app": app, "window": window}
            return "screen_step", "Do this on your computer?", detail, facts
        return "command", title.split("\n")[0][:200], command, {"runs_on": control.get("runs_on")}

    def reconcile(self, run_id: str, controls: list[dict]) -> None:
        """Close the questions that Hermes no longer asks: answered elsewhere, timed out or withdrawn."""
        still = {f"{run_id}:{_prompt_id(control)}" for control in controls}
        for row in self.store.open_approvals("hermes", f"{run_id}:"):
            if row["ref"] not in still:
                self._gone(row)

    def _gone(self, row: dict) -> None:
        tried = row["payload"].get("tried")
        if tried:  # the answer was on its way when the connection broke, and Hermes stopped asking
            note = "The connection to Hermes broke right after this decision"
            self.store.settle_approval(row["id"], tried["state"], tried["by"], note=note, permission=None)
        else:
            self.store.settle_approval(row["id"], "expired", "system", permission=None)

    # -- decisions of the person -----------------------------------------------------------------------------

    async def decide(
        self, aid: str, approve: bool, by: str, *, digest: str | None = None, minutes: int | None = None
    ) -> dict:
        with self.store.tx():
            row = self.store.approval(aid)
            if row["state"] != "pending":
                raise Conflict(self._settled(row))
            if approve:
                if not digest:
                    raise Conflict("An approval needs the digest of the action that was shown")
                if digest != self.digest(row):
                    raise Conflict("This action changed since you saw it. Look at it again.")
                if minutes is not None and minutes != self._timed(row):
                    raise Conflict("This action can only be allowed once")
            if row["kind"] == "job":
                self.engine.decide(row, approve, by)
                return self.store.approval(aid)
            if approve and row["payload"].get("action") in (None, "unknown"):
                raise Conflict("JARVIS does not know this action, so it cannot be approved")
            permission = None
            if approve and minutes:
                now = time.time()
                permission = {"scope": self._scope(row), "since": now, "until": now + minutes * 60}
            row = self.store.reserve_approval(aid, permission)
        try:
            return await self._answer(row, approve, by)
        finally:
            if self.store.release_approvals(aid) or permission:  # the first does nothing after a decision
                self._write_permissions(row)

    @staticmethod
    def _settled(row: dict) -> str:
        if row["state"] == "deciding":
            return "Another device is answering this right now"
        by = f" by {row['decided_by']}" if row["decided_by"] and row["state"] != "expired" else ""
        return f"Already {row['state']}{by}"

    async def _answer(self, row: dict, approve: bool, by: str) -> dict:
        """Look at Hermes' question once more, then answer it. The caller has reserved it."""
        aid, payload = row["id"], row["payload"]
        client, state = self.clients[row["context"]], "approved" if approve else "declined"
        gone = "Hermes no longer waits for this decision"
        run = await client.run(payload["run_id"])
        control = next(
            (c for c in run.get("pending_controls") or [] if _prompt_id(c) == payload["prompt_id"]), None
        )
        if control is None or control.get("execution_generation") != payload["generation"]:
            self._gone(row)
            raise Conflict(gone)
        body = control.get("payload") if isinstance(control.get("payload"), dict) else {}
        if approve and _prompt_digest({**control, **body}) != payload["prompt"]:
            note = "The action changed while it waited for you"
            self.store.settle_approval(aid, "refused", "JARVIS", note=note, permission=None)
            await self._refuse(client, payload["run_id"], control)
            raise Conflict("This action changed since you saw it, so JARVIS refused it")
        if payload["permission"]:
            self._write_permissions(row)  # the plugin looks at it as soon as Hermes goes on
        try:
            answer = await client.approve(
                payload["run_id"], payload["prompt_id"], payload["generation"], "once" if approve else "deny"
            )
        except HermesError as exc:
            if exc.status is not None and exc.status < 500 and not exc.unsent:
                self._gone(row)
                raise Conflict(gone) from exc
            if not exc.unsent:  # nobody knows whether Hermes got it. `reconcile` finds out.
                self.store.release_approvals(aid, tried={"state": state, "by": by})
            raise
        if answer.get("status") == "already_resolved":
            self._gone(row)
            raise Conflict(gone)
        return self.store.settle_approval(aid, state, by)

    # -- permissions for a short time ------------------------------------------------------------------------

    @staticmethod
    def _timed(row: dict) -> int | None:
        return MINUTES if row["payload"].get("action") in ("screen_access", "browser_send") else None

    @staticmethod
    def _scope(row: dict) -> dict:
        if row["payload"]["action"] == "browser_send":
            return {"kind": "send", "hosts": row["payload"]["facts"]["hosts"]}
        return {"kind": "screen"}

    def permissions(self, contexts, conversation_id: str | None = None) -> list[dict]:
        """The rows of approvals whose time has not run out and that nobody took back."""
        rows = self.store.permissions(contexts, time.time())
        return [r for r in rows if conversation_id in (None, r["conversation_id"])]

    def permission(self, conversation_id: str, kind: str) -> dict | None:
        context = self.store.conversation(conversation_id)["context"]
        rows = self.permissions([context], conversation_id)
        return next((r for r in rows if r["payload"]["permission"]["scope"]["kind"] == kind), None)

    def revoke(self, aid: str, by: str) -> dict:
        row = self.store.approval(aid)
        if not any(r["id"] == aid for r in self.permissions([row["context"]])):
            raise Conflict("This permission has already ended")
        row = self.store.end_permission(aid, by)
        self._write_permissions(row)
        return row

    def _box(self, conversation: dict) -> Path:
        return self.config.contexts[conversation["context"]].hermes_home / "box" / conversation["id"]

    def _write_permissions(self, row: dict) -> None:
        """Tell the jarvis-box plugin. It runs inside of Hermes, and no box can reach this file."""
        scopes: dict = {"screen": 0, "send": {}}
        for given in self.permissions([row["context"]], row["conversation_id"]):
            permission = given["payload"]["permission"]
            if permission["scope"]["kind"] == "screen":
                scopes["screen"] = max(scopes["screen"], permission["until"])
            for host in permission["scope"].get("hosts", ()):
                scopes["send"][host] = max(scopes["send"].get(host, 0), permission["until"])
        folder = self._box({"context": row["context"], "id": row["conversation_id"]})
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = folder / "permissions.new"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(scopes, file)
        temporary.replace(folder / "permissions.json")

    # -- what a client shows -----------------------------------------------------------------------------------

    def digest(self, row: dict) -> str:
        """Stands for everything that the person sees and that the action does."""
        parts = [row["id"], row["context"], row["kind"], row["title"], row["detail"]]
        if row["kind"] == "job":
            job = self.store.job(row["ref"])
            project = self.config.projects.get(job["project"])
            place = (
                (str(project.repo), project.base, project.test_command, project.setup_command)
                if project
                else ()
            )
            parts += [job[k] for k in ("project", "title", "instructions", "worker", "reviewer")]
            parts += [json.dumps(place), json.dumps(self._added(row))]
        else:
            parts += [
                row["payload"].get("prompt", ""),
                json.dumps(row["payload"].get("facts"), sort_keys=True),
            ]
        return fingerprint(*map(str, parts))[:32]

    def _added(self, row: dict) -> list[str]:
        return [steer["text"] for steer in self.store.steers(row["ref"], "pending")]

    def view(self, row: dict) -> dict:
        payload = row["payload"]
        action = "job" if row["kind"] == "job" else payload.get("action", "unknown")
        facts = payload.get("facts") or {}
        made = getattr(self, f"_{action}")(row, facts)
        minutes = self._timed(row)
        shown = {k: row[k] for k in ("id", "context", "conversation_id", "kind", "ref", "title", "detail")}
        shown |= {k: row[k] for k in ("state", "decided_by", "created_at", "decided_at")}
        context = self.config.contexts.get(row["context"])
        permission = payload.get("permission")
        return shown | {
            "context_label": context.label if context else row["context"],
            "action": action,
            "question": made["question"],
            "exact": made.get("exact", row["detail"]),
            "exact_is_code": action in ("browser_send", "command"),
            "reason": payload.get("reason") or payload.get("why") or None,
            "request": self._request(payload.get("run_id")),
            "target": [{"label": label, "value": value} for label, value in made["target"] if value],
            "risk": {"level": made["level"], "label": LEVELS[made["level"]]},
            "consequences": made["consequences"],
            "cost": made.get("cost"),
            "simulated": bool(made.get("simulated")),
            "choices": {
                "once": action != "unknown",
                "once_means": made.get("once", "Only this one action."),
                "minutes": minutes,
                "minutes_mean": made.get("timed") if minutes else None,
            },
            "expires_at": payload.get("expires_at"),
            "note": payload.get("note"),
            "permission": permission,
            "digest": self.digest(row) if row["state"] == "pending" else None,
        }

    def _request(self, run_id: str | None) -> str | None:
        """The person's own words that started this work. Hermes itself seldom says why it asks."""
        said = run_id and self.store.one("SELECT text FROM messages WHERE run_id=? AND kind='user'", run_id)
        return " ".join(said["text"].split())[:240] if said else None

    def _job(self, row: dict, _: dict) -> dict:
        job = self.store.job(row["ref"])
        project = self.config.projects.get(job["project"])
        simulated = job["worker"] == "simulated"
        if not project:  # work without a repository, for which JARVIS cannot promise a copy or a branch
            return {
                "question": "Start this task?",
                "exact": f"{job['title']}\n\n{job['instructions']}",
                "level": "unclear",
                "target": [("Device", this_computer()), ("Done by", job["worker"])],
                "consequences": ["JARVIS cannot tell what this task changes."],
                "cost": self._job_cost(job),
                "simulated": simulated,
                "once": "Starts this task once. You can cancel it at any time.",
            }
        effects = [
            f"A worker changes files in a separate copy on {this_computer()}. Your own files stay as they are.",
            "The result becomes a new branch. Nothing is merged or pushed.",
        ]
        if not simulated:
            who = "Claude Code" if job["worker"] == "claude-code" else "Hermes"
            effects.append(f"{who} sends the instructions and the files that it reads to its model provider.")
        if not project.test_command:
            effects.append("This project has no tests, so the result cannot be verified.")
        added = "".join(f"\n\nAdded later: {text}" for text in self._added(row))
        return {
            "question": "Start this coding task?",
            "exact": f"{job['title']}\n\n{job['instructions']}{added}",
            "level": "low",
            "target": [
                ("Project", project.name),
                ("Repository", f"{project.repo.name}, from {project.base}"),
                ("Device", this_computer()),
                ("Done by", job["worker"]),
                ("Reviewed by", job["reviewer"] or "Nobody"),
            ],
            "consequences": effects,
            "cost": self._job_cost(job),
            "simulated": simulated,
            "once": "Starts this task once. You can cancel it at any time.",
        }

    def _job_cost(self, job: dict) -> str:
        name, rule = job["worker"], self.config.worker_config(job["worker"])
        if name == "simulated":
            return "None. The worker is simulated."
        if name != "claude-code":
            return "Uses the model account of Hermes. JARVIS cannot say how much."
        earlier = [
            row["meta"]["cost_estimate_usd"]
            for row in self.store.all(
                "SELECT e.meta FROM evidence e JOIN jobs j ON j.id=e.job_id WHERE j.context=? AND j.worker=?"
                " AND e.kind='worker_log' ORDER BY e.created_at DESC LIMIT 20",
                job["context"],
                name,
            )
            if row["meta"].get("cost_estimate_usd")
        ]
        text = (
            "Billed to your API key."
            if any("KEY" in k for k in rule.pass_env)
            else "Covered by your Claude subscription."
        )
        if earlier:
            runs = "the last run" if len(earlier) == 1 else f"the last {len(earlier)} runs"
            text += f" About ${sum(earlier) / len(earlier):.2f} of use on average in {runs}."
        if rule.max_budget_usd:
            text += f" It stops at ${rule.max_budget_usd:.2f}."
        return text

    def _screen_access(self, row: dict, _: dict) -> dict:
        effects = [
            "JARVIS sees your screen. The pictures go to the model provider of this context.",
            "It clicks and types in your programs, with your sign-ins.",
        ]
        if self.config.contexts[row["context"]].computer_use_manifest:
            effects.append(
                "Bounded Mode is on: programs outside of your capability manifest stay closed to it."
            )
        return {
            "question": "Use your computer?",
            "level": "external",
            "target": [("Device", this_computer()), ("Program", "Any open program")],
            "consequences": effects,
            "cost": "Each picture uses tokens of the model account of Hermes.",
            "once": "Only this step. The next one asks again.",
            "timed": "Only in this conversation. It still asks before it sends, pays, deletes or publishes, and before "
            "buttons that it does not know as harmless.",
        }

    def _screen_step(self, row: dict, facts: dict) -> dict:
        step, app, window = (unicodedata.normalize("NFC", facts[k]) for k in ("step", "app", "window"))
        effects, cost, level = [], None, "low"
        if screen_rules.needs_person(step, app, window):
            level = "unclear"
            if _MONEY.search(step):
                level, cost = (
                    "irreversible",
                    "May spend money. JARVIS cannot see the amount, so check it on the screen.",
                )
                effects.append("This looks like an order or a payment.")
            elif _LOSS.search(step):
                level = "irreversible"
                effects.append("This looks like deleting or replacing something.")
            elif _SENDING.search(step) or screen_rules.talks(app, window):
                level = "external"
                effects.append("Other people may receive this. It cannot be taken back.")
            elif not app:
                effects.append(
                    "JARVIS could not find out which program this is in. Look at the screen first."
                )
            else:
                effects.append("JARVIS cannot tell what this step does. Look at the screen first.")
            if screen_rules.guarded(app, window):
                effects.append("This place holds passwords, money, settings or commands.")
        else:
            effects.append("An ordinary step. JARVIS did not recognize anything serious in it.")
        return {
            "question": "Do this on your computer?",
            "exact": step,
            "level": level,
            "target": [("Device", this_computer()), ("Program", app or "Not known"), ("Window", window)],
            "consequences": effects,
            "cost": cost,
            "once": "Only this step.",
        }

    def _browser_send(self, row: dict, facts: dict) -> dict:
        hosts = ", ".join(facts["hosts"])
        return {
            "question": f"Send data to {hosts}?",
            "level": "external",
            "target": [("Website", hosts), ("Program", "The separate browser of JARVIS, signed in nowhere")],
            "consequences": [
                f"This step runs, and may send data to {hosts} and its subdomains.",
                "What was sent cannot be taken back.",
            ],
            "once": "Only this step.",
            "timed": f"Only in this conversation, and only to {hosts} and its subdomains.",
        }

    def _command(self, row: dict, facts: dict) -> dict:
        return {
            "question": "Run this command?",
            "level": "unclear",
            "target": [("Device", str(facts.get("runs_on") or this_computer()))],
            "consequences": [
                f"Hermes stopped here because of its own rules: {row['title']}.",
                "JARVIS cannot tell what this command changes.",
            ],
            "once": "Only this command, once.",
        }

    def _unknown(self, row: dict, _: dict) -> dict:
        return {
            "question": row["title"],
            "level": "unclear",
            "target": [("Device", this_computer())],
            "consequences": ["JARVIS refuses actions that it does not know."],
        }
