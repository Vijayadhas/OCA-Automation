"""Turns a request (the spec) into a checked configuration: the parts list, the automatic fixes made,
and anything that still blocks saving.

Rules applied, all read from the catalog:
  - processor count within the model's min and max (fixed to the nearest allowed count)
  - processor choice from a hint ("9354", "gold"), else the model's default
  - parts a processor requires (for example a fan kit) are added
  - memory split evenly over the processors with the same DIMM size, within the slots per processor
    (rounded up to the nearest valid total)
  - drives of a type the model offers, within its bays; a storage controller is added with drives
  - parts every unit needs (power supplies, rails) are added
  - support service level and years from the model's list (years fixed to the nearest allowed)
  - part quantity limits and parts that cannot be combined
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .catalog import Catalog, Model, normalise

SPEC_FIELDS = (
    "model", "processors", "processor", "memory_gb", "drive_type", "drive_count", "drive_tb",
    "service_level", "service_years", "quantity",
)
# Asked for in the chat when missing. Everything else has a sensible default.
REQUIRED_FIELDS = ("model", "processors", "memory_gb")

QUESTIONS = {
    "model": "Which model do you need? Available: {models}.",
    "processors": "How many processors ({min}-{max})?",
    "memory_gb": "How much memory in GB (for example 64, 128, 256)?",
}


@dataclass
class Line:
    part: str
    description: str
    qty: int
    category: str

    def as_dict(self) -> dict[str, Any]:
        return {"part": self.part, "description": self.description, "qty": self.qty, "category": self.category}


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

    def as_dict(self) -> dict[str, Any]:
        return {
            "spec": self.spec,
            "model": {"id": self.model["id"], "name": self.model["name"], "family": self.model.get("family", "")} if self.model else None,
            "lines": [l.as_dict() for l in self.lines],
            "notes": self.notes,
            "issues": self.issues,
            "missing": self.missing,
            "ready": self.ready,
            "quantity": self.spec.get("quantity") or 1,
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
        out["drive_type"] = str(out["drive_type"]).upper().replace("NVME", "SSD")
    return out


def plan_memory(gb: int, cpus: int, dimms: list[dict[str, Any]], slots_per_cpu: int) -> tuple[dict[str, Any], int] | None:
    """The DIMM and count for at least `gb`: the same count on every processor, within the slots.
    Prefers the smallest total, then the fewest DIMMs. None when no layout reaches `gb`."""
    best: tuple[int, int, dict[str, Any]] | None = None
    max_dimms = slots_per_cpu * cpus
    for dimm in dimms:
        count = max(cpus, math.ceil(gb / dimm["gb"]))
        count = math.ceil(count / cpus) * cpus
        if count > max_dimms:
            continue
        total = count * dimm["gb"]
        key = (total, count, dimm)
        if best is None or (key[0], key[1]) < (best[0], best[1]):
            best = key
    return (best[2], best[1]) if best else None


def max_memory(model: Model, cpus: int) -> int:
    mem = model["memory"]
    return max(d["gb"] for d in mem["dimms"]) * mem["slots_per_cpu"] * cpus


def _pick_processor(model: Model, hint: str | None) -> tuple[dict[str, Any], bool]:
    """The processor the hint names (and True), else the model's default (and False)."""
    options = model["processors"]["options"]
    if hint:
        wanted = normalise(hint)
        for option in options:
            keys = [normalise(k) for k in option.get("match", [])] + [normalise(option["part"])]
            if any(k and k in wanted for k in keys) or wanted in normalise(option["description"]):
                return option, True
    return next((o for o in options if o.get("default")), options[0]), False


def _pick_drive(options: list[dict[str, Any]], drive_type: str, tb: float | None) -> dict[str, Any] | None:
    of_type = sorted((o for o in options if o["type"] == drive_type), key=lambda o: o["tb"])
    if not of_type:
        return None
    if tb is None:
        return of_type[0]
    exact = [o for o in of_type if abs(o["tb"] - tb) < 0.05]
    if exact:
        return exact[0]
    bigger = [o for o in of_type if o["tb"] >= tb]
    return bigger[0] if bigger else of_type[-1]


def build(spec_in: dict[str, Any], catalog: Catalog) -> Configuration:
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
    config.missing = [k for k in REQUIRED_FIELDS if not spec.get(k)]

    lines = config.lines
    notes = config.notes
    lines.append(Line(model["base"]["part"], model["base"]["description"], 1, "Base"))

    # Processors
    procs = model["processors"]
    cpus = spec["processors"]
    if cpus is not None:
        allowed = min(max(cpus, procs["min"]), procs["max"])
        if allowed != cpus:
            notes.append(f"{model['name']} takes {procs['min']}-{procs['max']} processors, so {cpus} was changed to {allowed}.")
            cpus = spec["processors"] = allowed
        cpu, matched = _pick_processor(model, spec["processor"])
        if spec["processor"] and not matched:
            notes.append(f"Processor \"{spec['processor']}\" is not offered on this model, so the default {cpu['description']} was used.")
        elif not spec["processor"] and len(procs["options"]) > 1:
            notes.append(f"Processor not given, so the default {cpu['description']} was used.")
        lines.append(Line(cpu["part"], cpu["description"], cpus, "Processor"))
        for req in cpu.get("requires", []):
            lines.append(Line(req["part"], req["description"], req.get("qty", 1), "Required"))
            notes.append(f"Added {req['description']}: {req.get('reason', 'required by the processor')}.")

    # Memory
    gb = spec["memory_gb"]
    if gb is not None and cpus:
        if gb <= 0:
            config.issues.append("Memory must be more than 0 GB.")
        else:
            plan = plan_memory(gb, cpus, model["memory"]["dimms"], model["memory"]["slots_per_cpu"])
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
                lines.append(Line(dimm["part"], dimm["description"], count, "Memory"))

    # Drives and controller
    drives = model.get("drives") or {}
    count = spec["drive_count"] or 0
    if count > 0 or spec["drive_type"]:
        if count <= 0:
            count = 1
            notes.append("Drive count not given, so 1 drive was used.")
        dtype = spec["drive_type"] or (sorted({o["type"] for o in drives.get("options", [])}) or ["SSD"])[0]
        option = _pick_drive(drives.get("options", []), dtype, spec["drive_tb"])
        if option is None:
            types = sorted({o["type"] for o in drives.get("options", [])})
            config.issues.append(f"{model['name']} does not offer {dtype} drives. Available: {', '.join(types) or 'none'}.")
        else:
            bays = drives.get("bays", count)
            if count > bays:
                notes.append(f"{model['name']} has {bays} drive bays, so {count} drives was changed to {bays}.")
                count = bays
            if spec["drive_tb"] is None:
                notes.append(f"Drive size not given, so {option['description']} was used.")
            elif abs(option["tb"] - spec["drive_tb"]) >= 0.05:
                notes.append(f"No {spec['drive_tb']} TB {dtype} on this model, so {option['description']} was used.")
            spec.update(drive_count=count, drive_type=option["type"], drive_tb=option["tb"])
            lines.append(Line(option["part"], option["description"], count, "Storage"))
            controller = drives.get("controller")
            if controller:
                lines.append(Line(controller["part"], controller["description"], 1, "Required"))
                notes.append(f"Added {controller['description']}, required when drives are added.")

    # Parts every unit needs
    for req in model.get("required", []):
        lines.append(Line(req["part"], req["description"], req.get("qty", 1), "Required"))

    # Support service
    services = model.get("services", [])
    if services:
        level = spec["service_level"]
        service = None
        if level:
            service = next((s for s in services if normalise(s["level"]) == normalise(level)), None)
            if service is None:
                config.issues.append(
                    f"Service \"{level}\" is not offered on {model['name']}. Available: {', '.join(s['level'] for s in services)}."
                )
        else:
            service = services[0]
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
    return config


def describe(config: Configuration) -> str:
    """One-paragraph plain summary of a configuration."""
    s = config.spec
    if not config.model:
        return "No model chosen yet."
    bits = [config.model["name"]]
    if s.get("processors"):
        cpu = next((l for l in config.lines if l.category == "Processor"), None)
        bits.append(f"{s['processors']} x {cpu.description if cpu else 'processor'}")
    if s.get("memory_gb"):
        bits.append(f"{s['memory_gb']} GB memory")
    if s.get("drive_count"):
        bits.append(f"{s['drive_count']} x {s['drive_tb']} TB {s['drive_type']}")
    if s.get("service_level"):
        bits.append(f"{s['service_level']} support {s['service_years']} years")
    if (s.get("quantity") or 1) > 1:
        bits.append(f"quantity {s['quantity']}")
    return ", ".join(bits)
