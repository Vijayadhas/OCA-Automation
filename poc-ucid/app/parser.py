"""Offline understanding of chat text, with no AI: pattern matching against the catalog.

Used when no AI is set up or the AI cannot be reached, and to fill in anything the AI missed.
It handles requests such as "DL385 Gen11, 2 x 9354, 128GB, 4 x 1.92TB SSD, Lite 5 years".
"""
from __future__ import annotations

import re
from typing import Any

from .catalog import Catalog
from .configurator import part_numbers
from .store import parse_ucid

# An OCA part number: "P26259-B21", "804398-B21", "R8M41A", "AF593A".
PART = re.compile(r"(?<![\w-])([a-z0-9]{5,7}(?:-[a-z0-9]{3})?)(?![\w-])")

WORD_NUMBERS = {
    "one": 1, "single": 1, "two": 2, "dual": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12,
}
CONFIRM = re.compile(r"^\s*(yes|y|yeah|yep|sure|ok|okay|confirm(ed)?|save|go ahead|looks good|correct|create|proceed|done)\b", re.I)
CHANGE_WORDS = re.compile(r"\b(but|no|not|without|change|instead|except|remove|add|end\s*-?bom)\b", re.I)
RESET = re.compile(r"\b(start over|new config(uration)?|reset|cancel|clear)\b", re.I)
HELP = re.compile(r"^\s*(help|\?|what can you do)\s*\??\s*$", re.I)
OPEN = re.compile(r"\b(open|load|show|edit|change|modify|get)\b", re.I)


def _num(text: str) -> int | None:
    text = text.lower()
    if text in WORD_NUMBERS:
        return WORD_NUMBERS[text]
    try:
        return int(float(text))
    except ValueError:
        return None


NUM = r"(\d+(?:\.\d+)?|one|single|two|dual|three|four|five|six|seven|eight|nine|ten|twelve)"
# A whole count that starts a word, so "Gen11 SSD" is not 11 drives and "1.92 TB" is not 1 drive.
NUMB = r"(?<![\w.])(\d+(?![\d.])|one|single|two|dual|three|four|five|six|seven|eight|nine|ten|twelve)\b"


def parse(text: str, catalog: Catalog, awaiting: str | None = None, current_model: str | None = None) -> dict[str, Any]:
    """Fields found in the text, plus an "intent": configure, confirm, reset, open, help.
    `current_model` is the model already chosen, used to recognise its processor names."""
    raw = text or ""
    low = " " + raw.lower().replace(",", " , ") + " "
    found: dict[str, Any] = {}

    ucid = parse_ucid(raw)
    if ucid and (OPEN.search(raw) or raw.strip().upper().startswith(ucid[0])):
        base, version = ucid
        return {"intent": "open", "ucid": f"{base}-{version:02d}" if version else base}
    if HELP.match(raw):
        return {"intent": "help"}
    if RESET.search(raw):
        found["intent"] = "reset"
    elif CONFIRM.match(raw) and len(raw) <= 40 and not re.search(r"\d", raw) and not CHANGE_WORDS.search(raw):
        # "yes", "Yes, save it", "ok go ahead" -- but not "yes, with 256 GB" or "yes, but no end BOM",
        # which are changes
        return {"intent": "confirm"}

    model = catalog.find(raw)
    if model:
        found["model"] = model["name"]
    else:
        model = catalog.find(current_model)

    # Parts by number: "add 2 x P26259-B21", "P78145-B21 x 2", "remove P26259-B21"
    known = part_numbers(model)
    base_part = str((model or {}).get("part") or "").upper()
    components = []
    for match in PART.finditer(low):
        part = match.group(1).upper()
        if part not in known or part == base_part:
            continue
        before, after = low[:match.start()], low[match.end():]
        qty = None
        count_before = re.search(r"(?<![\w.])(\d+)\s*(?:x\s*)?$", before)
        count_after = re.match(r"\s*(?:x|\*|qty|quantity)\s*(\d+)\b", after)
        if count_before:
            qty = int(count_before.group(1))
        elif count_after:
            qty = int(count_after.group(1))
        if re.search(r"\b(remove|delete|drop|without|no)\s+(?:the\s+)?(?:part\s+)?$", before[-25:]):
            qty = 0
        components.append({"part": part, "qty": qty})
        low = low[:match.start()] + " " * len(match.group(0)) + low[match.end():]
    if components:
        found["components"] = components

    # End BOM: "no end bom", "without End BOM", "with end bom"
    if re.search(r"\b(no|without|skip|don'?t generate)\s+(?:an?\s+|the\s+)?end\s*bom\b", low):
        found["end_bom"] = False
    elif re.search(r"\b(with|generate|add|need)\s+(?:an?\s+|the\s+)?end\s*bom\b", low):
        found["end_bom"] = True

    # Drive interface: NVMe, SAS, SATA
    interface = re.search(r"\b(nvme|sata|sas)\b(?!\s*(?:controller|cable))", low)
    if interface:
        found["drive_interface"] = {"nvme": "NVMe", "sas": "SAS", "sata": "SATA"}[interface.group(1)]

    # Drives: "4 x 1.92TB SSD", "4 SSD", "6 drives of 2.4 TB HDD", "2.4tb hdd x 4"
    without_drives = low
    patterns = (
        # count first: "4 x 1.92TB SSD", "4 ssd", "6 drives"
        (NUMB + r"\s*(?:x\s*)?(?:(\d+(?:\.\d+)?)\s*(tb|gb)\s*)?(?:sata\s+|sas\s+|nvme\s+)?(ssd|hdd|nvme|drives?|disks?)s?\b", (1, 2, 3, 4)),
        # size and type first, count after: "2.4tb hdd x 4"
        (r"(\d+(?:\.\d+)?)\s*(tb|gb)\s*(?:sata\s+|sas\s+)?(ssd|hdd|nvme)s?\s*(?:x|\*)\s*" + NUM + r"\b", (4, 1, 2, 3)),
        # size and type only: "1.92 TB SSD"
        (r"(\d+(?:\.\d+)?)\s*(tb|gb)\s*(?:sata\s+|sas\s+)?(ssd|hdd|nvme)s?\b", (None, 1, 2, 3)),
        # type then count: "ssd x 4"
        (r"\b(ssd|hdd|nvme)s?\s*(?:x|\*)\s*(\d+)\b", (2, None, None, 1)),
        # type only: "ssd"
        (r"\b(ssd|hdd|nvme)s?\b", (None, None, None, 1)),
    )
    for pattern, (count_at, size_at, unit_at, kind_at) in patterns:
        match = re.search(pattern, without_drives)
        if not match:
            continue
        if count_at and "drive_count" not in found:
            found["drive_count"] = _num(match.group(count_at))
        if size_at and match.group(size_at) and "drive_tb" not in found:
            size = float(match.group(size_at))
            found["drive_tb"] = size / 1000 if match.group(unit_at) == "gb" else size
        kind = match.group(kind_at)
        if kind in ("ssd", "hdd", "nvme") and "drive_type" not in found:
            found["drive_type"] = "SSD" if kind == "nvme" else kind.upper()
        without_drives = without_drives.replace(match.group(0), " ", 1)
        if "drive_type" in found:
            break
    if found.get("drive_type") and "drive_tb" not in found:
        # Size given apart from the count: "6 hdd 8tb", "4 ssd of 3.84 TB" (TB only, so memory in GB is not taken)
        size = re.search(r"(?:of\s+)?(\d+(?:\.\d+)?)\s*tb\b(?!\s*(?:of\s+)?(?:ram|memory|mem|ddr))", without_drives)
        if size:
            found["drive_tb"] = float(size.group(1))
            without_drives = without_drives.replace(size.group(0), " ", 1)

    # Processors: "2 processors", "2 x 9354", "dual cpu", "single processor"
    cpu = re.search(NUMB + r"\s*(?:x\s*)?(?:processors?|cpus?|sockets?|procs?)\b", without_drives)
    if cpu:
        found["processors"] = _num(cpu.group(1))
    for model_option in (model or {}).get("processors", {}).get("options", []):
        for key in model_option.get("match", []):
            k = re.escape(key.lower())
            hit = re.search(r"(?:" + NUMB + r"\s*x\s*)?\b" + k + r"\b", without_drives)
            if hit:
                found["processor"] = key
                if hit.group(1) and "processors" not in found:
                    found["processors"] = _num(hit.group(1))
                break
        if "processor" in found:
            break

    # Memory: "128GB", "128 GB memory", "1 TB RAM"
    mem = re.search(r"(\d+(?:\.\d+)?)\s*(gb|tb)\s*(?:of\s+)?(?:ram|memory|mem|ddr\d?)\b", without_drives) or re.search(
        r"(?:ram|memory|mem)\s*(?:of\s*|:\s*|=\s*|to\s*)?(\d+(?:\.\d+)?)\s*(gb|tb)\b", without_drives
    ) or re.search(r"(\d+(?:\.\d+)?)\s*(gb|tb)\b", without_drives)
    if mem:
        value = float(mem.group(1))
        found["memory_gb"] = int(value * 1024 if mem.group(2) == "tb" else value)

    # Service: "Lite 5 years", "5 yr essential", "critical support for 3 years"
    for level in catalog.service_levels():
        if re.search(r"\b" + re.escape(level.lower()) + r"\b", low):
            found["service_level"] = level
            break
    years = re.search(r"(\d+)\s*(?:-\s*)?(?:years?|yrs?|yr|y)\b", low)
    if years:
        found["service_years"] = int(years.group(1))

    # Quantity: "qty 3", "quantity: 2", "3 units", "5 servers"
    qty = re.search(r"\b(?:qty|quantity)\s*(?:of\s*|:\s*|=\s*)?(\d+)", low) or re.search(r"\b(\d+)\s*(?:units?|servers?|systems?|nodes?)\b", low)
    if qty:
        found["quantity"] = int(qty.group(1))

    # A bare answer to the question just asked: "2", "128", "dl380"
    fields = {k for k in found if k != "intent"}
    if awaiting and not fields:
        value = re.fullmatch(r"\s*" + NUM + r"\s*(gb|tb)?\s*\.?\s*", raw.lower())
        if value and awaiting in ("processors", "memory_gb"):
            number = _num(value.group(1)) or 0
            if awaiting == "memory_gb" and value.group(2) == "tb":
                number *= 1024
            found[awaiting] = number

    found.setdefault("intent", "configure")
    return found
