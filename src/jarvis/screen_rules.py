"""Which steps on the person's screen still need a question, while they allow JARVIS to use the computer in a chat.

Hermes asks before each input. The gateway answers for harmless steps, so that the person says yes once and not a
hundred times. Sending, paying, deleting and publishing, and programs that hold more rights, always go to the person.
So does a button or a menu entry that is not known as harmless.
The gateway only knows names: what a button is called, and which program and window it is in. So these rules catch
the usual cases. They cannot prove that a step is harmless, and in doubt they ask.
"""

from __future__ import annotations

import re
import unicodedata

# The first line of the question that the jarvis-box plugin asks before the first use.
QUESTION = "May JARVIS use your computer in this chat?"

_LOOKING = ("scroll ", "focus ", "bring_to_front", "move ")  # changes nothing, wherever it is
_CLICK = re.compile(r"(?:double_|right_|middle_)?click ")
# Beginnings of words, English and German, and the most common ones in French and Spanish.
_SERIOUS = re.compile(
    r"\b(send|submit|post(?!eingang)|publish|share|buy|order|pay|purchase|checkout|subscribe|book(?!mark)|donate|transfer|confirm|delete"
    r"|remove|erase|trash|discard|empty|sign[ -]?(?:in|up|out)\b|sign\b|log ?in|allow|approve|grant|authori|install|uninstall|accept|call"
    r"|senden|absenden|abschicken|schicken|posten|veröffentlich|teilen|kauf|bestell|bezahl|zahl|kasse|abonnier|buchen"
    r"|spenden|überweis|bestätig|lösch|entfern|papierkorb|verwerf|leeren|anmeld|erlaub|zulassen|genehmig|installier"
    r"|deinstallier|akzeptier|annehmen|zustimm|anruf|replace|overwrite|reset|restore|shut ?down|restart|log ?out|ersetz|überschreib|zurücksetz"
    r"|wiederherstell|ausschalten|neustart|abmeld|kündig|storn|(?:ok|yes|get|ja|laden) \("
    r"|merge|deploy|invite|einlad|comment|kommentier|join|beitreten|react|finish|entleer|close .*\baccount|konto schließen"
    r"|don['’]?t save|nicht (?:sichern|speichern)|envoyer|supprimer|acheter|payer|enviar|eliminar|borrar|comprar|pagar"
    r"|(?:eur|usd|gbp|chf)\b)"
    r"|[€$£]\s?\d|\d\s?[€$£]",
    re.I,
)
# A click on these does something, so its name must be known. Links, tabs, rows and text fields mostly lead somewhere.
_ACTS = re.compile(r"\((?:ax)?(?:push ?|toggle ?|menu ?|popup ?)?(?:button|menu ?item)\)\s*$", re.I)
_HARMLESS = re.compile(
    r"(?:(?:search|find|filter|sort|next|weiter|continue|back|zurück|previous|forward|vorwärts|close|cancel|open|show|hide"
    r"|view|ansicht|more|mehr|less|weniger|expand|collapse|menu|menü|play|pause|new|neue?[rsn]?|edit|rename|copy|paste|cut|undo"
    r"|redo|bold|fett|italic|kursiv|underline|zoom|reload|refresh|home|tabs?|sidebar|bookmarks?|help|hilfe|reply|print|today"
    r"|heute|week|woche|month|monat|day|tag|add to cart|in den (?:warenkorb|einkaufswagen)|no|nein|reject|save|preview"
    r"|vorschau|select|full ?screen|vollbild|file|ablage|datei|window|fenster|format|inbox|posteingang|calendar|kalender)\b"
    r"|such|vorherig|schließen|abbrechen|öffnen|anzeigen|zeige|ausblend|einblend|wiedergabe|bearbeit|umbenenn|kopier|einsetz"
    r"|einfüg|ausschneid|widerruf|rückgängig|aktualisier|seitenleiste|lesezeichen|antwort|druck|ablehn|sicher|speicher"
    r"|auswähl|minimi|maximi)",
    re.I,
)
# Every step here needs a question: more rights, passwords, money, and the page on which the person approves things.
_GUARDED_APP = re.compile(
    r"terminal|iterm|xterm|warp|ghostty|alacritty|kitty|console|konsole|settings|einstellungen|preferences|keychain"
    r"|schlüsselbund|password|passwörter|bitwarden|keepass|lastpass|dashlane|script editor|skripteditor|automator"
    r"|shortcuts|kurzbefehle|installer|installation|wallet|bank|money|paypal|disk utility|festplattendienst|activity monitor|aktivitätsanzeige|migration"
    r"|securityagent|usernotificationcenter|coreservicesuiagent|universalaccess|cua ?driver|hermes agent",
    re.I,
)
_GUARDED_WINDOW = re.compile(
    r"\bjarvis\b|password|passwort|bank|paypal|checkout|\bcart\b|warenkorb|\bkasse\b|payment|zahlung|bezahl",
    re.I,
)
# Here the Return key sends something to another person or agent.
_TALKS = re.compile(
    r"\bmail\b|gmail|outlook|messages|nachrichten|whatsapp|telegram|signal|slack|teams|discord|messenger|skype|facetime"
    r"|zoom|posteingang|inbox|compose|chat|claude|codex|hermes|linkedin|instagram|facebook|reddit|twitter|\bx\.com",
    re.I,
)
_HARMLESS_KEYS = re.compile(
    r"(?:cmd|ctrl|command|control)\+[acvxzfl]|tab|esc(?:ape)?|up|down|left|right|home|end", re.I
)


_FILES = re.compile(r"finder|photos|fotos", re.I)  # here the delete key deletes a whole file


def talks(app: str, window: str) -> bool:
    return bool(_TALKS.search(f"{app}\n{window}"))


def guarded(app: str, window: str) -> bool:
    return bool(_GUARDED_APP.search(app) or _GUARDED_WINDOW.search(window))


def needs_person(step: str, app: str, window: str) -> bool:
    """`step` is what Hermes wants to do, with the name of the button instead of its number."""
    # macOS may write an umlaut as two characters.
    step, app, window = (unicodedata.normalize("NFC", text) for text in (step, app, window))
    if step.startswith(_LOOKING):
        return False
    if not app or guarded(app, window):
        return True
    step = re.sub(r" \[FOREGROUND[^\]]*\]$", "", step)
    if step.startswith("set_value"):
        return False
    talking = talks(app, window)
    if _CLICK.match(step):
        # Without a name nobody can tell what a click does: a bare position, an unknown number, a picture.
        unnamed = re.search(
            r"click(?: element #| at |$)|without a name \((?!(?:ax)?(?:text|entry|searchfield|combobox|statictext|webarea|row|cell|edit|document))",
            step,
            re.I,
        )
        name = step.split("click ", 1)[1]
        acts = _ACTS.search(name) or not re.search(
            r"\(\w[\w ]*\)\s*$", name
        )  # without a kind it may be a button
        plain = re.sub(r"^named control ['\"]?", "", name)
        return bool(unnamed or _SERIOUS.search(name) or (acts and not _HARMLESS.match(plain)))
    if step.startswith("type "):
        # Hermes shortens long texts, so a line break further back would not be visible here.
        return talking and ("\\n" in step or "\\r" in step or step.endswith("..."))
    if keys := re.fullmatch(r"key ['\"](.*)['\"]", step):
        pressed = keys[1].replace(" ", "")
        if talking:
            return not _HARMLESS_KEYS.fullmatch(pressed)
        if _FILES.search(app) and re.search("delete|backspace", pressed, re.I):
            return True
        return bool(
            re.search(r"(?:cmd|command|ctrl|control).*(?:delete|backspace|enter|return)", pressed, re.I)
        )
    return True
