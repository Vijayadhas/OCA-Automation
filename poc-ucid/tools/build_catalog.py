"""Builds data/catalog.json from OCA pages captured by the automation (the html folders of its runs).

    python tools/build_catalog.py <folder or .zip> [<folder or .zip> ...] [--out data/catalog.json]

Every captured Menu page holds the model's full menu: sections, choices with OCA's own limit
("Memory (max 16)"), and item rows (part number, description, list price, quantity selected).
This tool reads them all, merges the pages of each model, and writes the catalog the app reads.
Nothing about a particular model is written here: the model list comes from the pages, and the
rules come from what the pages show (choice limits, descriptions, what OCA had selected).

Do not commit the captured pages; commit only the catalog this builds.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import zipfile
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent

# --- reading the pages ----------------------------------------------------------------------------

TOKEN = re.compile(r'class="section_header_div"|<span[^>]*class="choice_title"|<tr[^>]*class="item_tr[^"]*"')
MODEL = re.compile(r"((?:HPE)[^<>\[\]]{5,160}?)\s*\[([A-Z0-9]{5,7}(?:-[A-Z0-9]{3})?)\]")


def text_of(fragment: str) -> str:
    fragment = re.sub(r"<script.*?</script>|<style.*?</style>", " ", fragment, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def pages(paths: list[Path]) -> Iterator[tuple[str, str]]:
    """(name, html) of every captured page under the given folders and zip files."""
    def from_zip(source: Path) -> Iterator[tuple[str, str]]:
        try:
            with zipfile.ZipFile(source) as archive:
                for name in archive.namelist():
                    if name.lower().endswith(".html") and ".frame" not in name:
                        yield f"{source}!{name}", archive.read(name).decode("utf-8", "replace")
        except zipfile.BadZipFile:
            return

    for path in paths:
        files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        for file in files:
            if file.suffix.lower() == ".zip":
                yield from from_zip(file)
            elif file.suffix.lower() == ".html" and ".frame" not in file.name:
                yield str(file), file.read_text(encoding="utf-8", errors="replace")


def read_menu(page: str) -> tuple[str, str, list[dict[str, Any]]] | None:
    """(model part number, model name, rows) of a Menu page; None for other pages.
    Each row: section, choice, choice max, part, description, quantity shown, price, messages."""
    if 'class="item_tr' not in page:
        return None
    found = MODEL.search(text_of(page[:3_000_000]))
    if not found:
        return None
    rows: list[dict[str, Any]] = []
    section, choice, choice_max, messages = "", "", None, []
    tokens = list(TOKEN.finditer(page))
    for i, token in enumerate(tokens):
        end = tokens[i + 1].start() if i + 1 < len(tokens) else min(len(page), token.end() + 20000)
        chunk = page[token.start():end]
        kind = token.group(0)
        if "section_header_div" in kind:
            head = re.split(r'<div class="section_counter', chunk, maxsplit=1)[0]
            section = text_of(head.split(">", 1)[1])[:80]
        elif "choice_title" in kind:
            choice = text_of(chunk.split("</span>", 1)[0].split(">", 1)[1])[:100]
            limit = re.search(r"\(max (\d+)\)", text_of(chunk)[:300])
            choice_max = int(limit.group(1)) if limit else None
            messages = [text_of(m)[:300] for m in re.findall(r'<li[^>]*class="message_li[^"]*"[^>]*>(.*?)</li>', chunk, re.S)]
        else:
            part = re.search(r'class="_pid"[^>]*>\s*([^<\s]+)', chunk)
            if not part:
                continue
            desc = re.search(r'class="item_desc"[^>]*>(.*?)</td>', chunk, re.S)
            qty = re.search(r'class="item_qty_div"[^>]*>\s*(\d+)', chunk)
            price = re.search(r'class="[^"]*price[^"]*"[^>]*>\s*([\d,]+\.\d\d)', chunk)
            rows.append({
                "section": section, "choice": choice, "max": choice_max, "messages": messages,
                "part": part.group(1), "description": text_of(desc.group(1))[:200] if desc else "",
                "qty": int(qty.group(1)) if qty else 0,
                "price": float(price.group(1).replace(",", "")) if price else None,
            })
    return found.group(2), found.group(1).strip(), rows


class Menu:
    """One model's menu merged over all its captured pages."""

    def __init__(self, part: str, name: str):
        self.part, self.name, self.pages = part, name, 0
        self.choices: dict[tuple[str, str], dict[str, Any]] = {}

    def add(self, rows: list[dict[str, Any]]) -> None:
        self.pages += 1
        for row in rows:
            choice = self.choices.setdefault((row["section"], row["choice"]), {"max": None, "items": {}, "messages": []})
            if row["max"] is not None:
                choice["max"] = max(choice["max"] or 0, row["max"])
            for message in row["messages"]:
                if message not in choice["messages"]:
                    choice["messages"].append(message)
            item = choice["items"].setdefault(row["part"], {"part": row["part"], "description": "", "price": None, "selected": Counter()})
            item["description"] = row["description"] or item["description"]
            item["price"] = item["price"] or row["price"]
            if row["qty"] > 0:
                item["selected"][row["qty"]] += 1

    def choice(self, section: str | None, title: str) -> dict[str, Any] | None:
        """The choice with this title (in this section when given), matched ignoring case."""
        for (sec, name), choice in self.choices.items():
            if name.lower() == title.lower() and (section is None or sec.lower() == section.lower()):
                return choice
        return None

    def choices_like(self, pattern: str) -> list[tuple[str, dict[str, Any]]]:
        return [(name, c) for (sec, name), c in self.choices.items() if re.search(pattern, name, re.I)]


# --- turning a menu into a catalog model ----------------------------------------------------------

def money(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def most_selected(choice: dict[str, Any] | None, accept=lambda item: True) -> tuple[dict[str, Any], int] | None:
    """The item OCA had selected on most captured pages, with its usual quantity."""
    if not choice:
        return None
    best = None
    for item in choice["items"].values():
        if not item["selected"] or not accept(item):
            continue
        times = sum(item["selected"].values())
        qty = item["selected"].most_common(1)[0][0]
        if best is None or times > best[2]:
            best = (item, qty, times)
    return (best[0], best[1]) if best else None


def cheapest(items, accept=lambda item: True) -> dict[str, Any] | None:
    pool = [i for i in items if accept(i)]
    return min(pool, key=lambda i: (i["price"] is None, i["price"] or 0)) if pool else None


def line(item: dict[str, Any], qty: int = 1, **extra: Any) -> dict[str, Any]:
    return {"part": item["part"], "description": item["description"], "qty": qty, "price": money(item["price"]), **extra}


CPU = re.compile(r"(?:Intel Xeon|AMD EPYC)\s+(?:6\s+)?([0-9A-Z]{3,6}[A-Z]?)\s+([\d.]+)GHz\s+(\d+)-core\s+(\d+)W", re.I)
DIMM = re.compile(r"(\d+)GB\s*\(\s*\d+x\d+GB\)", re.I)
DRIVE_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(TB|GB)\b", re.I)


def processors(menu: Menu) -> dict[str, Any] | None:
    choice = menu.choice("Processor", "Processor")
    if not choice or not choice["items"]:
        return None
    usual = most_selected(choice)
    is_heatsink = lambda i: re.search(r"heat\s*sink", i["description"], re.I) is not None
    heatsink_choice = menu.choice(None, "Heatsink Kit")
    heatsink = most_selected(heatsink_choice, is_heatsink)
    if heatsink is None and heatsink_choice:
        found = cheapest(heatsink_choice["items"].values(), is_heatsink)
        heatsink = (found, 1) if found else None
    options = []
    for item in sorted(choice["items"].values(), key=lambda i: (i["price"] is None, i["price"] or 0)):
        spec = CPU.search(item["description"])
        code, cores, watts = (spec.group(1), int(spec.group(3)), int(spec.group(4))) if spec else (None, None, None)
        keys = [k for k in (code and code.lower(), cores and f"{cores}-core", cores and f"{cores} core") if k]
        option = line(item, match=keys, cores=cores, watts=watts)
        option.pop("qty")
        if usual and usual[0]["part"] == item["part"]:
            option["default"] = True
        if heatsink:
            option["requires"] = [line(heatsink[0], 1, per_processor=True, reason="one heat sink kit per processor, as OCA selects it")]
        options.append(option)
    if not any(o.get("default") for o in options):
        options[0]["default"] = True
    return {"min": 1, "max": max(choice["max"] or 1, 1), "options": options}


def memory(menu: Menu, cpu_max: int) -> dict[str, Any] | None:
    choice = menu.choice("Memory", "Memory")
    if not choice:
        return None
    by_size: dict[int, dict[str, Any]] = {}
    for item in choice["items"].values():
        size = DIMM.search(item["description"])
        if not size:
            continue
        gb = int(size.group(1))
        current = by_size.get(gb)
        # Factory-installed (-F21) kits are what OCA selects in a configure-to-order server.
        if current is None or (item["part"].endswith("-F21") and not current["part"].endswith("-F21")):
            by_size[gb] = item
    if not by_size:
        return None
    max_dimms = choice["max"] or 0
    dimms = [dict(line(item), gb=gb) for gb, item in sorted(by_size.items())]
    usual = most_selected(choice, lambda i: i["part"] in {d["part"] for d in dimms})
    for d in dimms:
        d.pop("qty")
        if usual and d["part"] == usual[0]["part"]:
            d["default"] = True
    slots = max(max_dimms // cpu_max, 1) if max_dimms else 8
    # Balanced population: the same DIMM count on every memory channel. Assumed (1, 2, 4, 8, 16 per
    # processor, within the slots); confirm against the HPE memory population rules OCA links to.
    allowed = [n for n in (1, 2, 4, 8, 12, 16) if n <= slots and (n != 12 or slots == 12)]
    return {"slots_per_cpu": slots, "max_dimms": max_dimms or None, "allowed_per_cpu": allowed,
            "_allowed_note": "assumed balanced population; confirm against HPE memory population rules", "dimms": dimms}


def drives(menu: Menu) -> dict[str, Any]:
    cages = menu.choices_like(r"^Hot Plug (SFF|LFF|EDSFF)$")
    keep: dict[tuple, dict[str, Any]] = {}
    for title, choice in cages:
        form = title.split()[-1].upper()
        for item in choice["items"].values():
            desc = item["description"]
            kind = "HDD" if re.search(r"\bHDD\b", desc) else "SSD" if re.search(r"\bSSD\b", desc) else None
            size = DRIVE_SIZE.search(desc)
            if not kind or not size:
                continue
            tb = float(size.group(1)) / (1000 if size.group(2).upper() == "GB" else 1)
            interface = "NVMe" if "NVMe" in desc else "SAS" if " SAS " in f" {desc} " else "SATA" if "SATA" in desc else ""
            key = (kind, interface, round(tb, 2), form)
            if key not in keep or (item["price"] or 1e12) < (keep[key]["price"] or 1e12):
                keep[key] = dict(line(item), type=kind, interface=interface, tb=round(tb, 2), form=form)
    options = sorted(keep.values(), key=lambda o: (o["type"], o["tb"], o["price"] or 0))
    for o in options:
        o.pop("qty")
    # Bays: the count in the model name ("4LFF", "10SFF/20EDSFF"), else the largest drive choice limit OCA showed.
    named = [int(n) for n in re.findall(r"(\d+)(?:SFF|LFF)", menu.name)]
    limits = [c["max"] for _, c in cages if c["max"]]
    bays = max(named + limits) if named or limits else 0
    result: dict[str, Any] = {"bays": bays, "options": options}

    controllers = [c for _, c in menu.choices_like(r"^SAS Controller$")]
    internal = lambda i: "Storage Controller" in i["description"] and not re.search(r"\bE\d{3}e|External", i["description"])
    pick = None
    for choice in controllers:
        usual = most_selected(choice, internal)
        pick = pick or (usual[0] if usual else None)
    if pick is None:
        pick = cheapest([i for c in controllers for i in c["items"].values()], internal)
    if pick:
        controller = line(pick)
        controller.pop("qty")
        controller["for_interfaces"] = ["SAS", "SATA"]
        cached = "Cache" in pick["description"] and "without Cache" not in pick["description"]
        battery_choice = menu.choice(None, "Smart Storage Battery")
        battery = most_selected(battery_choice) if battery_choice else None
        battery_item = battery[0] if battery else cheapest((battery_choice or {"items": {}})["items"].values())
        if cached and battery_item:
            controller["requires"] = [line(battery_item, 1, reason="a controller with cache needs a Smart Storage battery")]
        result["controller"] = controller
    return result


def required(menu: Menu) -> list[dict[str, Any]]:
    """Parts OCA had selected for every unit: power supplies, matching power cords, rail kit, fans."""
    out = []
    psu_choice = menu.choice(None, "Power Supplies")
    psu = most_selected(psu_choice)
    if psu:
        qty = max(psu[1], 2) if (psu_choice["max"] or 1) >= 2 else psu[1]
        out.append(line(psu[0], qty, reason="power supply OCA selects for this model (redundant pair where the model takes two)"))
        cord = most_selected(menu.choice(None, "Power Cords"))
        if cord:
            out.append(line(cord[0], qty, reason="OCA: the number of power cords must match the number of power supplies"))
    rail = most_selected(menu.choice(None, "Rack Options"), lambda i: "Rail" in i["description"])
    if rail:
        out.append(line(rail[0], rail[1], reason="rail kit OCA selects for this model"))
    fans = most_selected(menu.choice(None, "Power Cooling Options"), lambda i: "Fan Kit" in i["description"])
    if fans:
        out.append(line(fans[0], fans[1], reason="fan kit OCA selects for this model"))
    return out


def short_name(name: str) -> str:
    name = re.sub(r"^HPE\s+", "", name)
    name = re.sub(r"\s+(Configure-to-order|Solution)\s+Server$", "", name)
    return name


def tier_name(name: str) -> str:
    found = re.search(r"\b([A-Z]{2,3}\d{2,3}[a-z]?\s+Gen\d+)", name)
    return found.group(1) if found else short_name(name)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def build_model(menu: Menu) -> dict[str, Any] | None:
    procs = processors(menu)
    if not procs:
        return None
    mem = memory(menu, procs["max"])
    if not mem:
        return None
    name = short_name(menu.name)
    family_name = tier_name(menu.name)
    model_word = re.sub(r"\s+Gen\d+$", "", family_name)
    plain = re.sub(r"^ProLiant (Compute )?", "", name)                  # "DL320 Gen12 4LFF"
    variant = plain[len(family_name):].strip() if plain.startswith(family_name) else ""
    aliases = [menu.part, plain] + ([f"{model_word} {variant}"] if variant else [])   # "DL320 4LFF"
    used = set()
    model = {
        "id": slug(plain),
        "name": name,
        "family": "Server",
        "part": menu.part,
        "aliases": aliases,
        "_family_aliases": [family_name, model_word],
        "tier_name": family_name,
        "base": {"part": menu.part, "description": menu.name, "price": None},
        "processors": procs,
        "memory": mem,
        "drives": drives(menu),
        "required": required(menu),
        "services": [],
        "limits": [],
        "conflicts": [],
        "source": {"pages": menu.pages},
    }
    for group in (procs["options"], mem["dimms"], model["drives"]["options"], model["required"]):
        used.update(i["part"] for i in group)
    controller = model["drives"].get("controller")
    for holder in procs["options"] + ([controller] if controller else []):
        used.update(r["part"] for r in holder.get("requires", []))
    if controller:
        used.add(controller["part"])
    # Every other part of the menu, so a request or an Excel row can name any of them by part number.
    options = []
    for (section, title), choice in menu.choices.items():
        for item in choice["items"].values():
            if item["part"] in used or item["part"] == menu.part:
                continue
            options.append([item["part"], item["description"], money(item["price"]), section, title, choice["max"]])
    model["options"] = options
    return model


SERVICES = [
    # The aaS Support Services OCA offers (Service experience and Term radio groups).
    {"level": "Lite", "code": "MBYS", "years": [3, 4, 5]},
    {"level": "Entry", "code": "Entry", "years": [3, 4, 5]},
    {"level": "Standard", "code": "Standard", "years": [3, 4, 5], "default": True},
]


def build(paths: list[Path]) -> dict[str, Any]:
    menus: dict[str, Menu] = {}
    for name, page in pages(paths):
        menu = read_menu(page)
        if not menu:
            continue
        part, model_name, rows = menu
        menus.setdefault(part, Menu(part, model_name)).add(rows)
    models, skipped = [], []
    for menu in sorted(menus.values(), key=lambda m: m.part):
        model = build_model(menu)
        if model:
            model["services"] = [dict(s) for s in SERVICES]
            models.append(model)
        else:
            skipped.append(f"{menu.part} {menu.name} (no Processor or Memory choice in the captured menu)")
    # A family word ("DL320 Gen12", "DL320") names the model with the shortest name in that family.
    owners: dict[str, dict[str, Any]] = {}
    for model in models:
        for alias in model.pop("_family_aliases"):
            key = alias.lower()
            if key not in owners or (len(model["name"]), model["part"]) < (len(owners[key]["name"]), owners[key]["part"]):
                owners[key] = model
    for alias, model in owners.items():
        if alias not in (a.lower() for a in model["aliases"]):
            model["aliases"].append(alias)
    return {
        "_note": ("Built by tools/build_catalog.py from OCA Menu pages captured by the automation on "
                  f"{date.today().isoformat()}. Part numbers, descriptions, list prices (USD) and choice limits are "
                  "OCA's. Standard parts are what OCA had selected in the captured runs."),
        "skipped": skipped,
        "end_bom": {
            "_note": ("From two OCA End BOM pages: Term 5 years; billing tier '<model> #1 (<memory>GB Memory)'; "
                      "End BOM = Start BOM x growth factor 3 (32 GB, 1 server, 24 cores -> 27 allocated memory, "
                      "1 server, 24 used cores at start; 81, 3, 72 at end). The End BOM UCID is the next number."),
            "default": True,
            "growth_factor": 3,
            "allocated_memory_ratio": 0.85,
        },
        "models": models,
    }


def dumps(catalog: dict[str, Any]) -> str:
    """Indented JSON, except each row of a model's "options" list on one line (thousands of rows)."""
    rows: dict[str, list] = {}
    for i, model in enumerate(catalog["models"]):
        rows[f"@options{i}@"] = model["options"]
        model["options"] = f"@options{i}@"
    text = json.dumps(catalog, indent=1, ensure_ascii=False)
    for key, options in rows.items():
        body = ",\n".join("   " + json.dumps(row, ensure_ascii=False) for row in options)
        text = text.replace(f'"{key}"', "[\n" + body + "\n  ]" if options else "[]")
    for i, model in enumerate(catalog["models"]):
        model["options"] = rows[f"@options{i}@"]
    return text + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("inputs", nargs="+", type=Path, help="folders or zip files holding captured OCA pages")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "catalog.json")
    args = parser.parse_args(argv)
    catalog = build(args.inputs)
    if not catalog["models"]:
        print("No OCA Menu pages found; nothing written.", file=sys.stderr)
        return 1
    args.out.write_text(dumps(catalog), encoding="utf-8")
    for model in catalog["models"]:
        print(f"{model['part']:12} {model['name']:55} {len(model['processors']['options']):3} CPUs "
              f"{len(model['memory']['dimms']):2} DIMMs {len(model['drives']['options']):3} drives "
              f"{len(model['options']):4} other parts  ({model['source']['pages']} pages)")
    for line_ in catalog["skipped"]:
        print("skipped:", line_)
    print(f"Written: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
