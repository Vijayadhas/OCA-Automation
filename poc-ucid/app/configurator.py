"""Turns a request (the spec) into a checked configuration: the parts list, the automatic fixes made,
and anything that still blocks saving.

Rules applied, all read from the catalog:
  - processor count within the model's min and max (fixed to the nearest allowed count)
  - processor choice from a hint ("6520P", "32-core") or a part number, else the model's default
  - parts a processor requires (for example a heat sink kit per processor) are added
  - memory split evenly over the processors with the same DIMM size, within the slots per processor
    (rounded up to the nearest valid total)
  - drives of a type (and interface) the model offers, within its bays; a storage controller is added
    with drives that need one, and the parts the controller needs (a battery for a cache controller)
  - parts every unit needs (power supplies with matching power cords, rails, fans) are added
  - support service experience and term from the model's list (years fixed to the nearest allowed)
  - any other part of the model's menu, named by part number, within OCA's limit for its choice
  - part quantity limits and parts that cannot be combined
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .catalog import Catalog, Model, normalise

SPEC_FIELDS = (
    "model", "processors", "processor", "memory_gb", "drive_type", "drive_interface", "drive_count", "drive_tb",
    "service_level", "service_years", "quantity", "components", "end_bom",
)
# Asked for in the chat when missing. Everything else has a sensible default.
REQUIRED_FIELDS = ("model", "processors", "memory_gb")

QUESTIONS = {
    "model": "Which model do you need? Available: {models}.",
    "processors": "How many processors ({min}-{max})?",
    "memory_gb": "How much memory in GB (for example 64, 128, 256)?",
}
INTERFACES = {"nvme": "NVMe", "sas": "SAS", "sata": "SATA"}


@dataclass
class Line:
    part: str
    description: str
    qty: int
    category: str
    price: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"part": self.part, "description": self.description, "qty": self.qty, "category": self.category,
                "price": self.price}


@dataclass
class Configuration:
    spec: dict[str, Any]
    model: Model | None = None
    lines: list[Line] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)      # automatic fixes and defaults, shown to the user
    issues: list[str] = field(default_factory=list)     # problems that block saving
    missing: list[str] = field(default_factory=list)    # required fields not given yet

    @property
    def ready(self) -> bool:
        return self.model is not None and not self.issues and not self.missing

    def question(self) -> str | None:
        if not self.missing:
            return None
        key = self.missing[0]
        procs = (self.model or {}).get("processors", {"min": 1, "max": 2})
        return QUESTIONS[key].format(models=", ".join(self._model_names), min=procs["min"], max=procs["max"])

    _model_names: list[str] = field(default_factory=list, repr=False)

    @property
    def unit_price(self) -> float:
        """List price of one unit: the parts with a known price."""
        return round(sum((l.price or 0) * l.qty for l in self.lines), 2)

    def as_dict(self) -> dict[str, Any]:
        quantity = self.spec.get("quantity") or 1
        return {
            "spec": self.spec,
            "model": {"id": self.model["id"], "name": self.model["name"], "family": self.model.get("family", ""),
                      "part": self.model.get("part", self.model["base"]["part"])} if self.model else None,
            "lines": [l.as_dict() for l in self.lines],
            "notes": self.notes,
            "issues": self.issues,
            "missing": self.missing,
            "ready": self.ready,
            "quantity": quantity,
            "unit_price": self.unit_price,
            "list_price": round(self.unit_price * quantity, 2),
        }


def _int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(round(float(str(value).replace(",", "").strip())))
    except ValueError:
        return None


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def _bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("yes", "y", "true", "1", "on"):
        return True
    if text in ("no", "n", "false", "0", "off"):
        return False
    return None


def clean_components(value: Any) -> list[dict[str, Any]]:
    """Requested parts as [{"part", "qty", "section"}]; qty None means "one, or what the rules need"."""
    out: list[dict[str, Any]] = []
    for item in value or []:
        if isinstance(item, str):
            item = {"part": item}
        if not isinstance(item, dict) or not str(item.get("part") or "").strip():
            continue
        out.append({"part": str(item["part"]).strip().upper(), "qty": _int(item.get("qty")),
                    "section": str(item.get("section") or "").strip() or None})
    return out


def clean_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Keep known fields only, with numbers as numbers and blanks as None."""
    out: dict[str, Any] = {k: None for k in SPEC_FIELDS}
    for key in SPEC_FIELDS:
        value = spec.get(key)
        if isinstance(value, str):
            value = value.strip() or None
        out[key] = value
    for key in ("processors", "memory_gb", "drive_count", "service_years", "quantity"):
        out[key] = _int(out[key])
    out["drive_tb"] = _float(out["drive_tb"])
    if out["drive_type"]:
        kind = str(out["drive_type"]).upper()
        if kind == "NVME":
            out["drive_interface"] = out["drive_interface"] or "NVMe"
        out["drive_type"] = "SSD" if kind == "NVME" else kind
    if out["drive_interface"]:
        out["drive_interface"] = INTERFACES.get(str(out["drive_interface"]).strip().lower())
    out["components"] = clean_components(out["components"]) or None
    out["end_bom"] = _bool(out["end_bom"])
    return out


def plan_memory(gb: int, cpus: int, dimms: list[dict[str, Any]], slots_per_cpu: int,
                allowed_per_cpu: list[int] | None = None) -> tuple[dict[str, Any], int] | None:
    """The DIMM and count for at least `gb`: the same count on every processor, within the slots and,
    when given, one of the allowed DIMM counts per processor (population rules).
    Prefers the smallest total, then the fewest DIMMs. None when no layout reaches `gb`."""
    best: tuple[int, int, dict[str, Any]] | None = None
    per_cpu_choices = sorted(n for n in (allowed_per_cpu or range(1, slots_per_cpu + 1)) if 0 < n <= slots_per_cpu)
    for dimm in dimms:
        per_cpu = next((n for n in per_cpu_choices if n * cpus * dimm["gb"] >= gb), None)
        if per_cpu is None:
            continue
        count = per_cpu * cpus
        total = count * dimm["gb"]
        key = (total, count, dimm)
        if best is None or (key[0], key[1]) < (best[0], best[1]):
            best = key
    return (best[2], best[1]) if best else None


def max_memory(model: Model, cpus: int) -> int:
    mem = model["memory"]
    per_cpu = max([n for n in mem.get("allowed_per_cpu") or [] if n <= mem["slots_per_cpu"]] or [mem["slots_per_cpu"]])
    return max(d["gb"] for d in mem["dimms"]) * per_cpu * cpus


def _pick_processor(model: Model, hint: str | None) -> tuple[dict[str, Any], bool]:
    """The processor the hint names (and True), else the model's default (and False)."""
    options = model["processors"]["options"]
    if hint:
        wanted = normalise(hint)
        padded = f" {wanted} "
        for option in options:
            if normalise(option["part"]) == wanted:
                return option, True
        for option in options:
            keys = [normalise(k) for k in option.get("match", [])]
            if any(k and (f" {k} " in padded or (len(k) >= 4 and k in wanted)) for k in keys):
                return option, True
        for option in options:
            if len(wanted) >= 4 and wanted in normalise(option["description"]):
                return option, True
    return next((o for o in options if o.get("default")), options[0]), False


def _pick_drive(options: list[dict[str, Any]], drive_type: str, tb: float | None,
                interface: str | None = None) -> dict[str, Any] | None:
    of_type = [o for o in options if o["type"] == drive_type and (not interface or o.get("interface") == interface)]
    of_type.sort(key=lambda o: (o["tb"], o.get("price") or 0))
    if not of_type:
        return None
    if tb is None:
        return of_type[0]
    exact = [o for o in of_type if abs(o["tb"] - tb) < 0.05]
    if exact:
        return exact[0]
    bigger = [o for o in of_type if o["tb"] >= tb]
    return bigger[0] if bigger else of_type[-1]


def _menu_index(model: Model) -> dict[str, tuple[str, dict[str, Any]]]:
    """Every part of the model by part number: (kind, data)."""
    index: dict[str, tuple[str, dict[str, Any]]] = {}
    for option in model.get("options", []):
        part, description, price, section, choice, limit = (list(option) + [None] * 6)[:6]
        index[str(part).upper()] = ("option", {"part": part, "description": description, "price": price,
                                               "section": section, "choice": choice, "max": limit})
    controller = (model.get("drives") or {}).get("controller")
    holders = model["processors"]["options"] + ([controller] if controller else [])
    for req in model.get("required", []) + [r for h in holders for r in h.get("requires", [])]:
        index[req["part"].upper()] = ("required", req)
    if controller:
        index[controller["part"].upper()] = ("controller", controller)
    for drive in (model.get("drives") or {}).get("options", []):
        index[drive["part"].upper()] = ("drive", drive)
    for dimm in model["memory"]["dimms"]:
        index[dimm["part"].upper()] = ("dimm", dimm)
    for cpu in model["processors"]["options"]:
        index[cpu["part"].upper()] = ("processor", cpu)
    return index


def part_numbers(model: Model | None) -> set[str]:
    return set(_menu_index(model)) if model else set()


def _apply_components(spec: dict[str, Any], model: Model, config: Configuration) -> list[tuple[dict[str, Any], int]]:
    """Requested parts: processor, DIMM and drive parts become the matching fields; other menu parts
    are returned as (part data, qty) to add. Unknown parts are issues."""
    extras: list[tuple[dict[str, Any], int]] = []
    index = _menu_index(model)
    for comp in spec.get("components") or []:
        kind, data = index.get(comp["part"], (None, None))
        qty = comp["qty"]
        if kind is None:
            config.issues.append(f"Part {comp['part']} is not offered on {model['name']}.")
        elif kind == "processor":
            spec["processor"] = data["part"]
            if spec["processors"] is None and qty:
                spec["processors"] = qty
        elif kind == "dimm":
            spec["_dimm"] = data["part"]
            if spec["memory_gb"] is None:
                spec["memory_gb"] = data["gb"] * (qty or max(spec["processors"] or 1, 1))
        elif kind == "drive":
            spec["_drive"] = data["part"]
            spec.update(drive_type=data["type"], drive_tb=data["tb"], drive_interface=data.get("interface") or None)
            if qty:
                spec["drive_count"] = qty
            elif not spec["drive_count"]:
                spec["drive_count"] = 1
        elif kind in ("required", "controller"):
            config.notes.append(f"{data['part']} ({data['description']}) is added by the rules when this configuration needs it.")
        elif qty != 0:
            extras.append((data, qty or 1))
    return extras


def defaults_for(model: Model, spec: dict[str, Any], notes: list[str]) -> None:
    """Fill processors and memory the way OCA starts a configure-to-order server (used for Excel rows
    that, like the automation's template, name only the model)."""
    procs = model["processors"]
    if spec["processors"] is None:
        spec["processors"] = procs["min"]
        notes.append(f"Processor count not given, so {procs['min']} was used.")
    if spec["memory_gb"] is None:
        dimm = next((d for d in model["memory"]["dimms"] if d.get("default")), model["memory"]["dimms"][0])
        spec["memory_gb"] = dimm["gb"] * spec["processors"]
        notes.append(f"Memory not given, so {spec['memory_gb']} GB was used ({dimm['description']}, one per processor).")


def build(spec_in: dict[str, Any], catalog: Catalog, use_defaults: bool = False) -> Configuration:
    spec = clean_spec(spec_in)
    config = Configuration(spec=spec)
    config._model_names = catalog.names()

    model = catalog.find(spec["model"])
    if model is None:
        if spec["model"]:
            config.issues.append(f"Model \"{spec['model']}\" is not in the product list. Available: {', '.join(catalog.names())}.")
        config.missing = [k for k in REQUIRED_FIELDS if not spec.get(k)]
        return config
    config.model = model
    spec["model"] = model["name"]
    notes = config.notes
    extras = _apply_components(spec, model, config)
    if spec["processors"] is None and model["processors"]["min"] == model["processors"]["max"]:
        spec["processors"] = model["processors"]["min"]      # nothing to ask: the model takes one count only
    if use_defaults:
        defaults_for(model, spec, notes)
    config.missing = [k for k in REQUIRED_FIELDS if not spec.get(k)]

    lines = config.lines
    base = model["base"]
    lines.append(Line(base["part"], base["description"], 1, "Base", base.get("price")))

    # Processors
    procs = model["processors"]
    cpus = spec["processors"]
    if cpus is not None:
        allowed = min(max(cpus, procs["min"]), procs["max"])
        if allowed != cpus:
            takes = (f"{procs['min']} processor{'s' if procs['min'] > 1 else ''}" if procs["min"] == procs["max"]
                     else f"{procs['min']}-{procs['max']} processors")
            notes.append(f"{model['name']} takes {takes}, so {cpus} was changed to {allowed}.")
            cpus = spec["processors"] = allowed
        cpu, matched = _pick_processor(model, spec["processor"])
        if spec["processor"] and not matched:
            notes.append(f"Processor \"{spec['processor']}\" is not offered on this model, so the default {cpu['description']} was used.")
        elif not spec["processor"] and len(procs["options"]) > 1:
            notes.append(f"Processor not given, so the default {cpu['description']} was used.")
        lines.append(Line(cpu["part"], cpu["description"], cpus, "Processor", cpu.get("price")))
        for req in cpu.get("requires", []):
            qty = req.get("qty", 1) * (cpus if req.get("per_processor") else 1)
            lines.append(Line(req["part"], req["description"], qty, "Required", req.get("price")))
            notes.append(f"Added {qty} x {req['description']}: {req.get('reason', 'required by the processor')}.")

    # Memory
    gb = spec["memory_gb"]
    if gb is not None and cpus:
        dimms = model["memory"]["dimms"]
        wanted = spec.pop("_dimm", None)
        if wanted:
            dimms = [d for d in dimms if d["part"] == wanted] or dimms
        if gb <= 0:
            config.issues.append("Memory must be more than 0 GB.")
        else:
            plan = plan_memory(gb, cpus, dimms, model["memory"]["slots_per_cpu"], model["memory"].get("allowed_per_cpu"))
            if plan is None:
                config.issues.append(
                    f"{gb} GB is more than {model['name']} supports with {cpus} processor(s) "
                    f"(maximum {max_memory(model, cpus)} GB)."
                )
            else:
                dimm, count = plan
                total = dimm["gb"] * count
                if total != gb:
                    notes.append(
                        f"Memory changed from {gb} GB to {total} GB so each processor has the same number of DIMMs "
                        f"({count // cpus} x {dimm['gb']} GB per processor)."
                    )
                    spec["memory_gb"] = total
                lines.append(Line(dimm["part"], dimm["description"], count, "Memory", dimm.get("price")))
    spec.pop("_dimm", None)

    # Drives and controller
    drives = model.get("drives") or {}
    count = spec["drive_count"] or 0
    wanted_drive = spec.pop("_drive", None)
    if count > 0 or spec["drive_type"]:
        if count <= 0:
            count = 1
            notes.append("Drive count not given, so 1 drive was used.")
        types = sorted({o["type"] for o in drives.get("options", [])})
        interface = spec["drive_interface"]
        with_interface = sorted({o["type"] for o in drives.get("options", []) if o.get("interface") == interface})
        dtype = spec["drive_type"] or (with_interface or types or ["SSD"])[0]
        option = next((o for o in drives.get("options", []) if o["part"] == wanted_drive), None) \
            or _pick_drive(drives.get("options", []), dtype, spec["drive_tb"], interface)
        if option is None and interface:
            offered = sorted({o.get("interface") for o in drives.get("options", []) if o["type"] == dtype and o.get("interface")})
            config.issues.append(f"{model['name']} does not offer {interface} {dtype} drives. Available: {', '.join(offered) or 'none'}.")
        elif option is None:
            config.issues.append(f"{model['name']} does not offer {dtype} drives. Available: {', '.join(types) or 'none'}.")
        else:
            bays = drives.get("bays", count)
            if count > bays:
                notes.append(f"{model['name']} has {bays} drive bays, so {count} drives was changed to {bays}.")
                count = bays
            if not wanted_drive and spec["drive_tb"] is None:
                notes.append(f"Drive size not given, so {option['description']} was used.")
            elif not wanted_drive and abs(option["tb"] - spec["drive_tb"]) >= 0.05:
                notes.append(f"No {spec['drive_tb']} TB {dtype} on this model, so {option['description']} was used.")
            # The interface stays what the user asked for (or none): one picked here must not carry over
            # to another model. The one used is kept for display.
            spec.update(drive_count=count, drive_type=option["type"], drive_tb=option["tb"],
                        drive_interface_used=option.get("interface") or spec["drive_interface"])
            lines.append(Line(option["part"], option["description"], count, "Storage", option.get("price")))
            controller = drives.get("controller")
            needs = controller and (not controller.get("for_interfaces") or option.get("interface") in controller["for_interfaces"]
                                    or not option.get("interface"))
            if needs:
                lines.append(Line(controller["part"], controller["description"], 1, "Required", controller.get("price")))
                notes.append(f"Added {controller['description']}, required when {option.get('interface') or ''} drives are added.".replace("  ", " "))
                for req in controller.get("requires", []):
                    lines.append(Line(req["part"], req["description"], req.get("qty", 1), "Required", req.get("price")))
                    notes.append(f"Added {req['description']}: {req.get('reason', 'required by the controller')}.")
            elif controller:
                notes.append(f"{option.get('interface')} drives connect directly, so no storage controller was added.")

    # Parts every unit needs
    for req in model.get("required", []):
        lines.append(Line(req["part"], req["description"], req.get("qty", 1), "Required", req.get("price")))

    # Other parts named by part number, within OCA's limit for their choice
    for data, qty in extras:
        limit = data.get("max")
        if limit and qty > limit:
            notes.append(f"OCA allows at most {limit} in \"{data['choice']}\", so {data['part']} was changed from {qty} to {limit}.")
            qty = limit
        lines.append(Line(data["part"], data["description"], qty, "Option", data.get("price")))
        notes.append(f"Added {qty} x {data['part']} ({data['description']}) from {data['section']} / {data['choice']}.")

    # Support service
    services = model.get("services", [])
    if services:
        level = spec["service_level"]
        service = None
        if level:
            service = next((s for s in services if normalise(s["level"]) == normalise(level)
                            or normalise(s.get("code", "")) == normalise(level)), None)
            if service is None:
                config.issues.append(
                    f"Service \"{level}\" is not offered on {model['name']}. Available: {', '.join(s['level'] for s in services)}."
                )
        else:
            service = next((s for s in services if s.get("default")), services[0])
            notes.append(f"Support service not given, so {service['level']} was used.")
        if service is not None:
            years = spec["service_years"]
            allowed_years = service["years"]
            if years is None:
                years = max(allowed_years)
                notes.append(f"Service years not given, so {years} years was used.")
            elif years not in allowed_years:
                nearest = min(allowed_years, key=lambda y: (abs(y - years), -y))
                notes.append(f"{service['level']} is offered for {', '.join(map(str, allowed_years))} years, so {years} was changed to {nearest}.")
                years = nearest
            spec.update(service_level=service["level"], service_years=years)
            if service.get("part_prefix"):
                lines.append(Line(f"{service['part_prefix']}-{years}Y", f"{service['level']} support, {years} years", 1, "Service"))

    # Quantity limits and conflicts
    for limit in model.get("limits", []):
        for line in lines:
            if line.part == limit["part"] and line.qty > limit["max"]:
                notes.append(f"{limit['message']}, so {line.qty} was changed to {limit['max']}.")
                line.qty = limit["max"]
                if line.category == "Storage":
                    spec["drive_count"] = limit["max"]
    parts = {l.part for l in lines}
    for conflict in model.get("conflicts", []):
        if all(p in parts for p in conflict["parts"]):
            config.issues.append(conflict["message"])

    quantity = spec["quantity"]
    if quantity is None or quantity < 1:
        spec["quantity"] = 1
    if spec["end_bom"] is None:
        spec["end_bom"] = bool((catalog.end_bom or {}).get("default", False))
    return config


def describe(config: Configuration) -> str:
    """One-paragraph plain summary of a configuration."""
    s = config.spec
    if not config.model:
        return "No model chosen yet."
    bits = [config.model["name"]]
    if s.get("processors"):
        cpu = next((l for l in config.lines if l.category == "Processor"), None)
        bits.append(f"{s['processors']} x {short_cpu(cpu.description) if cpu else 'processor'}")
    if s.get("memory_gb"):
        bits.append(f"{s['memory_gb']} GB memory")
    if s.get("drive_count"):
        kind = " ".join(x for x in (s.get("drive_interface_used") or s.get("drive_interface"), s["drive_type"]) if x)
        bits.append(f"{s['drive_count']} x {s['drive_tb']} TB {kind}")
    options = sum(1 for l in config.lines if l.category == "Option")
    if options:
        bits.append(f"{options} added option{'s' if options > 1 else ''}")
    if s.get("service_level"):
        bits.append(f"{s['service_level']} support {s['service_years']} years")
    if (s.get("quantity") or 1) > 1:
        bits.append(f"quantity {s['quantity']}")
    if s.get("end_bom") is False:
        bits.append("no End BOM")  # the default (with End BOM) is not repeated in every reply
    return ", ".join(bits)


def short_cpu(description: str) -> str:
    """'Intel Xeon 6520P 2.4GHz 24-core 210W Processor for HPE' -> 'Intel Xeon 6520P 2.4GHz 24-core 210W'."""
    return re.sub(r"\s+Processor( for HPE)?$", "", description or "")
