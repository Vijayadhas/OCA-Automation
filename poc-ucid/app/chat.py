"""The conversation: keeps each user's request, asks for what is missing, shows the checked
configuration, and saves it as a UCID when the user confirms.
"""
from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from . import bom, parser
from .ai import AIClient, AIError
from .catalog import Catalog
from .configurator import SPEC_FIELDS, Configuration, build, clean_components, describe
from .store import Store

# A message that starts like this is never agreement to save, whatever the AI says ("no end BOM", "no").
REFUSAL = re.compile(r"^\s*(no|nope|nah|not yet|don'?t|do not|wait|hold on|stop)\b", re.I)
END_BOM_WORDS = re.compile(r"end\s*-?\s*bom", re.I)
PART_WORDS = re.compile(r"\b[A-Z0-9]{5,7}-[A-Z0-9]{3}\b|\b[A-Z]\d[A-Z0-9]{2}\d{2}[A-Z]{1,2}\b", re.I)  # P26259-B21, S7V49A


def fingerprint(config: Configuration) -> tuple:
    """What saving would store: the parts and quantities, plus the choices that are not parts."""
    return (tuple((line.part, line.qty) for line in config.lines),
            tuple(config.spec.get(k) for k in ("quantity", "service_level", "service_years", "end_bom")))

HELP_TEXT = (
    "Describe what you need in one message, for example:\n"
    "\"DL360 Gen12, 2 x 6530P, 256 GB memory, 4 x 1.92 TB SAS SSD, Entry support 5 years\".\n"
    "You can also add any part of the model's menu by its number (\"add 2 x P26259-B21\", \"remove P26259-B21\"), "
    "and say \"no end BOM\" if you only need the Start BOM.\n"
    "I will ask for anything missing, check the rules, and show you the parts. "
    "Say \"yes\" to save it and get a UCID.\n"
    "To change a saved one, type its UCID (for example \"open 1234567890-01\"), then the change. "
    "Say \"start over\" for a new configuration. Models: {models}."
)


@dataclass
class Session:
    id: str
    spec: dict[str, Any] = field(default_factory=lambda: {k: None for k in SPEC_FIELDS})
    awaiting: str | None = None           # the field the last question asked for
    last_question: str | None = None
    editing: str | None = None            # UCID base being changed, if any
    editing_ucid: str | None = None
    confirming: bool = False
    shown_notes: list[str] = field(default_factory=list)   # rule changes shown before saving
    history: list[dict[str, str]] = field(default_factory=list)


class ChatService:
    def __init__(self, catalog: Catalog, store: Store, ai: AIClient | None):
        self.catalog = catalog
        self.store = store
        self.ai = ai
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def session(self, session_id: str | None) -> Session:
        with self._lock:
            if session_id and session_id in self._sessions:
                return self._sessions[session_id]
            new = Session(id=session_id or uuid.uuid4().hex)
            self._sessions[new.id] = new
            return new

    # -- understanding ---------------------------------------------------------------------------

    def understand(self, session: Session, text: str) -> tuple[dict[str, Any], str]:
        """The fields in the message and how they were read ("ai", "offline", or "offline (AI error)")."""
        offline = parser.parse(text, self.catalog, session.awaiting, session.spec.get("model"))
        if not (self.ai and self.ai.enabled):
            return offline, "offline"
        try:
            found = self.ai.extract(text, session.spec, session.last_question)
        except AIError as error:
            offline["_ai_error"] = str(error)
            return offline, "offline (AI error)"
        # Found in the dry run: the AI echoes the current configuration and sometimes flips a value
        # (end_bom false -> true on a plain "yes"). Take these only when the message talks about them.
        if not END_BOM_WORDS.search(text):
            found.pop("end_bom", None)
        if not PART_WORDS.search(text):
            found.pop("components", None)
        # The AI leads; the offline reading fills anything it left out.
        for key, value in offline.items():
            if key == "intent":
                continue
            found.setdefault(key, value)
        if offline.get("intent") in ("confirm", "reset", "open", "help") and found.get("intent") in (None, "configure"):
            found["intent"] = offline["intent"]
            if offline.get("ucid"):
                found["ucid"] = offline["ucid"]
        found.setdefault("intent", "configure")
        if found["intent"] == "confirm" and REFUSAL.match(text):
            # Found in the dry run: Groq read "no end BOM", even a bare "no", as agreement to save.
            found["intent"] = "configure"
        return found, "ai"

    # -- the conversation ------------------------------------------------------------------------

    def handle(self, session_id: str | None, text: str) -> dict[str, Any]:
        session = self.session(session_id)
        text = (text or "").strip()
        session.history.append({"role": "user", "text": text})
        found, via = self.understand(session, text)
        reply = self._respond(session, found)
        reply.update(session_id=session.id, understood_by=via)
        if found.get("_ai_error"):
            reply["warning"] = "The AI could not be reached, so the message was read offline. " + found["_ai_error"]
        session.history.append({"role": "assistant", "text": reply["reply"]})
        return reply

    def _respond(self, session: Session, found: dict[str, Any]) -> dict[str, Any]:
        intent = found.get("intent") or "configure"

        if intent == "help":
            return self._say(session, HELP_TEXT.format(models=", ".join(self.catalog.names())))

        if intent == "reset":
            self._reset(session)
            if not any(found.get(k) is not None for k in SPEC_FIELDS):
                return self._say(session, "Started a new configuration. What do you need?")

        if intent == "open":
            return self._open(session, str(found.get("ucid") or ""))

        if found.get("components"):
            # Parts named by number add to (or, with quantity 0, remove from) the parts asked for so far.
            merged = {c["part"]: c for c in clean_components(session.spec.get("components"))}
            for comp in clean_components(found["components"]):
                if comp["qty"] == 0:
                    merged.pop(comp["part"], None)
                else:
                    merged[comp["part"]] = comp
            found["components"] = list(merged.values())
        changed = [k for k in SPEC_FIELDS if found.get(k) is not None and found.get(k) != session.spec.get(k)]
        if intent == "confirm":
            # The AI echoes the current configuration, sometimes worded differently; only a change to
            # what would be saved counts. "yes, but no end BOM": apply it and show it again, so only
            # what the user saw is saved.
            trial = dict(session.spec, **{k: found[k] for k in changed})
            if fingerprint(build(trial, self.catalog)) == fingerprint(build(session.spec, self.catalog)):
                return self._confirm(session)
        for key in changed:
            session.spec[key] = found[key]
        if changed and "model" in changed:
            # Values that belong to another model would only confuse the new one.
            session.spec["processor"] = found.get("processor")

        config = build(session.spec, self.catalog)
        session.spec.update({k: v for k, v in config.spec.items() if v is not None})

        if not changed and not config.ready:
            question = config.question() or "I did not catch that. " + HELP_TEXT.format(models=", ".join(self.catalog.names()))
            return self._say(session, "I didn't find any details in that message. " + question, config, awaiting=config.missing[0] if config.missing else None)

        return self._present(session, config)

    def _present(self, session: Session, config: Configuration) -> dict[str, Any]:
        lines: list[str] = []
        if config.issues:
            lines.append("This can't be saved yet:")
            lines += [f"- {issue}" for issue in config.issues]
            session.confirming = False
            return self._say(session, "\n".join(lines), config)
        if config.missing:
            if config.model:
                lines.append(f"Got it: {describe(config)}.")
            question = config.question() or ""
            lines.append(question)
            session.confirming = False
            return self._say(session, "\n".join(lines), config, awaiting=config.missing[0])
        lines.append(f"Here is the configuration: {describe(config)}.")
        if config.notes:
            lines.append("I checked the rules and made these changes:")
            lines += [f"- {note}" for note in config.notes]
        session.shown_notes = list(config.notes)
        target = f"a new version of {session.editing_ucid}" if session.editing else "a UCID"
        lines.append(f"Shall I save it as {target}? (yes / or tell me what to change)")
        session.confirming = True
        return self._say(session, "\n".join(lines), config)

    def _confirm(self, session: Session) -> dict[str, Any]:
        config = build(session.spec, self.catalog)
        if session.editing_ucid and not session.confirming and config.ready:
            # Nothing changed since it was saved or opened: no identical next version.
            return self._say(session, f"That is already saved as {session.editing_ucid}. "
                                      "Tell me what to change, or say \"start over\".", config)
        if not config.ready:
            if config.issues or config.missing:
                return self._present(session, config)
            return self._say(session, "There is nothing to save yet. What do you need?")
        # Keep the rule changes the user saw: values the rules changed are already in the spec, so
        # building again does not repeat those notes.
        notes = list(dict.fromkeys(session.shown_notes + config.notes))
        result = bom.save(self.store, self.catalog, config, source="chat", base=session.editing, notes=notes)
        config.notes = notes
        ucid = result["ucid"]
        saved_from = session.editing_ucid
        base = ucid.rsplit("-", 1)[0]
        session.editing, session.editing_ucid, session.confirming = base, ucid, False
        text = f"Saved. UCID: {ucid}"
        if saved_from:
            text += f" (new version of {saved_from})"
        text += "."
        if result["end_ucid"]:
            start, end = result["tiers"]["Start"], result["tiers"]["End"]
            text += (
                f"\nStart BOM UCID: {ucid}\nEnd BOM UCID: {result['end_ucid']} (associated)"
                f"\nBilling tier: {start['Billing Tier']} - servers {start['Server']} -> {end['Server']}, "
                f"used CPU cores {start['Used CPU Core']} -> {end['Used CPU Core']}, "
                f"allocated memory {start['Allocated Memory']} -> {end['Allocated Memory']}."
            )
        text += "\nYou can download it as Excel, change it (just tell me what to change), or say \"start over\"."
        reply = self._say(session, text, config, ucid=ucid)
        reply.update(end_ucid=result["end_ucid"], tiers=result["tiers"])
        return reply

    def _open(self, session: Session, ucid: str) -> dict[str, Any]:
        saved = self.store.get(ucid)
        if not saved:
            return self._say(session, f"I couldn't find UCID {ucid}.")
        prefix = ""
        bom_info = saved["config"].get("bom") or {}
        if bom_info.get("role") == "End" and self.store.get(bom_info.get("start_ucid", "")):
            # An End BOM follows its Start BOM: changes are made there and the End BOM is generated again.
            prefix = f"{saved['ucid']} is the End BOM of {bom_info['start_ucid']}, so I opened that one.\n"
            saved = self.store.get(bom_info["start_ucid"])
        self._reset(session)
        session.spec.update({k: v for k, v in saved["config"]["spec"].items() if k in SPEC_FIELDS})
        session.editing, session.editing_ucid = saved["base"], saved["ucid"]
        config = build(session.spec, self.catalog)
        end = (saved["config"].get("bom") or {}).get("end_ucid")
        text = (
            f"{prefix}Opened {saved['ucid']}: {saved['summary']}.\n"
            + (f"Its End BOM is {end}; saving a change generates the next version of both.\n" if end else "")
            + "Tell me what to change; saving creates the next version."
        )
        return self._say(session, text, config, ucid=saved["ucid"])

    @staticmethod
    def _reset(session: Session) -> None:
        session.spec = {k: None for k in SPEC_FIELDS}
        session.awaiting = session.last_question = None
        session.editing = session.editing_ucid = None
        session.confirming = False
        session.shown_notes = []

    @staticmethod
    def _say(session: Session, text: str, config: Configuration | None = None, awaiting: str | None = None,
             ucid: str | None = None) -> dict[str, Any]:
        session.awaiting = awaiting
        session.last_question = text
        return {
            "reply": text,
            "config": config.as_dict() if config else None,
            "ucid": ucid,
            "end_ucid": None,
            "editing": session.editing_ucid,
            "confirming": session.confirming,
        }
