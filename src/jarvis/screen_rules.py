"""Which steps on the person's screen still need a question, after they allowed JARVIS to use the computer in a chat.

Hermes asks before each input. The gateway answers for harmless steps, so that the person says yes once and not a
hundred times. Sending, paying, deleting and publishing, and programs that hold more rights, always go to the person.
The gateway only knows names: what a button is called, and which program and window it is in. So these rules catch
the usual cases. They cannot prove that a step is harmless, and in doubt they ask.
"""

from __future__ import annotations

import re

# The first line of the question that the jarvis-box plugin asks before the first use.
QUESTION = "May JARVIS use your computer in this chat?"

_FREE = ("scroll ", "focus ", "bring_to_front", "move ", "drag ", "set_value")
_CLICK = re.compile(r"(?:double_|right_|middle_)?click ")
# Beginnings of words, English and German.
_SERIOUS = re.compile(
    r"\b(send|submit|post|publish|share|buy|order|pay|purchase|checkout|subscribe|book(?!mark)|donate|transfer|confirm|delete"
    r"|remove|erase|trash|discard|empty|sign[ -]?(?:in|up|out)\b|sign\b|log ?in|allow|approve|grant|authori|install|uninstall|accept|call"
    r"|senden|absenden|abschicken|schicken|posten|veröffentlich|teilen|kauf|bestell|bezahl|zahl|kasse|abonnier|buchen"
    r"|spenden|überweis|bestätig|lösch|entfern|papierkorb|verwerf|leeren|anmeld|erlaub|zulassen|genehmig|installier"
    r"|deinstallier|akzeptier|annehmen|zustimm|anruf)",
    re.I,
)
# Every step here needs a question: more rights, passwords, money, and the page on which the person approves things.
_GUARDED_APP = re.compile(
    r"terminal|iterm|xterm|warp|ghostty|alacritty|kitty|console|konsole|settings|einstellungen|preferences|keychain"
    r"|schlüsselbund|password|passwörter|bitwarden|keepass|lastpass|dashlane|script editor|skripteditor|automator"
    r"|shortcuts|kurzbefehle|installer|installation|wallet|bank|money|paypal",
    re.I,
)
_GUARDED_WINDOW = re.compile(
    r"\bjarvis\b|password|passwort|bank|paypal|checkout|\bkasse\b|payment|zahlung|bezahl", re.I
)
# Here the Return key sends something to another person or agent.
_TALKS = re.compile(
    r"\bmail\b|gmail|outlook|messages|nachrichten|whatsapp|telegram|signal|slack|teams|discord|messenger|skype|facetime"
    r"|zoom|posteingang|inbox|compose|chat|claude|codex|hermes|linkedin|instagram|facebook|reddit|twitter|\bx\.com",
    re.I,
)
_HARMLESS_KEYS = re.compile(
    r"(?:cmd|ctrl|command|control)\+[acvxzfl]|tab|esc(?:ape)?|space|up|down|left|right|home|end", re.I
)


def needs_person(step: str, app: str, window: str) -> bool:
    """`step` is what Hermes wants to do, with the name of the button instead of its number."""
    if not app or _GUARDED_APP.search(app) or _GUARDED_WINDOW.search(window):
        return True
    step = re.sub(r" \[FOREGROUND[^\]]*\]$", "", step)
    if step.startswith(_FREE):
        return False
    talks = bool(_TALKS.search(f"{app}\n{window}"))
    if _CLICK.match(step):
        # Without a name nobody can tell what a click does: a bare position, an unknown number, a picture.
        unnamed = re.search(
            r"click(?: element #| at |$)|without a name \((?!(?:ax)?(?:text|edit|document|web|group))",
            step,
            re.I,
        )
        return bool(unnamed or _SERIOUS.search(step.split("click ", 1)[1]))
    if step.startswith("type "):
        # Hermes shortens long texts, so a line break further back would not be visible here.
        return talks and ("\\n" in step or "\\r" in step or step.endswith("..."))
    if keys := re.fullmatch(r"key ['\"](.*)['\"]", step):
        pressed = keys[1].replace(" ", "")
        if talks:
            return not _HARMLESS_KEYS.fullmatch(pressed)
        return bool(
            re.search(r"(?:cmd|command|ctrl|control).*(?:delete|backspace|enter|return)", pressed, re.I)
        )
    return True
