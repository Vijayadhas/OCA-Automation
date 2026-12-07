"""Saving a configuration as a UCID, with its End BOM when asked for (as OCA does for aaS).

In OCA, "Generate End BOM" turns a saved configuration (the Start BOM) into a pair of linked UCIDs:
the Start BOM and an End BOM that describes the configuration after growth, with billing tiers for
both. The values follow the End BOM pages captured from OCA, kept in the catalog's "end_bom":
  - billing tier name: "<model> #1 (<memory>GB Memory)"
  - Start BOM: allocated memory = memory x allocated_memory_ratio, servers = units,
    used CPU cores = cores x processors x units
  - End BOM: the Start BOM values x growth_factor; its UCID is the next number when free
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any

from .catalog import Catalog
from .configurator import Configuration, describe
from .store import Store, parse_ucid

GENERATED = "Generated and associated"


def _cores(config: dict[str, Any], catalog: Catalog) -> int:
    """Cores of one processor of the configuration, from the catalog (or its description)."""
    cpu = next((l for l in config["lines"] if l["category"] == "Processor"), None)
    if not cpu:
        return 0
    model = catalog.get((config.get("model") or {}).get("id"))
    for option in (model or {}).get("processors", {}).get("options", []):
        if option["part"] == cpu["part"] and option.get("cores"):
            return int(option["cores"])
    found = re.search(r"(\d+)-core", cpu["description"])
    return int(found.group(1)) if found else 0


def tiers(config: dict[str, Any], catalog: Catalog) -> dict[str, dict[str, Any]]:
    """The Start and End BOM billing tier values of a saved configuration."""
    settings = catalog.end_bom
    growth = int(settings.get("growth_factor", 3))
    ratio = float(settings.get("allocated_memory_ratio", 1))
    spec = config["spec"]
    model = catalog.get((config.get("model") or {}).get("id")) or {}
    name = model.get("tier_name") or (config.get("model") or {}).get("name", "")
    units = int(spec.get("quantity") or 1)
    memory = float(spec.get("memory_gb") or 0)
    cpus = int(spec.get("processors") or 0)
    tier = f"{name} #1 ({memory:.1f}GB Memory)"
    start = {
        "Billing Tier": tier,
        "Billing Tier Custom Name": tier,
        "Allocated Memory": math.floor(memory * ratio * units),
        "Server": units,
        "Used CPU Core": _cores(config, catalog) * cpus * units,
    }
    end = dict(start, **{k: start[k] * growth for k in ("Allocated Memory", "Server", "Used CPU Core")})
    return {"Start": start, "End": end, "growth_factor": growth}


def _next_number(base: str) -> str | None:
    if base.isdigit() and int(base) < 9_999_999_999:
        return str(int(base) + 1)
    found = re.fullmatch(r"(UC-\d{4}-)(\d{6})", base)
    return f"{found.group(1)}{int(found.group(2)) + 1:06d}" if found else None


def save(store: Store, catalog: Catalog, config: Configuration, source: str, base: str | None = None,
         job_id: str | None = None, notes: list[str] | None = None) -> dict[str, Any]:
    """Save `config` (a new UCID, or the next version of `base`) and, when its spec asks for it, the
    End BOM. Returns {"ucid", "end_ucid", "tiers", "end_bom_status"}."""
    data = config.as_dict()
    if notes is not None:
        data["notes"] = notes
    summary = describe(config)
    previous = store.get(base) if base else None       # before saving: the version being replaced
    ucid = store.save(data, summary, source=source, base=base, job_id=job_id)
    result: dict[str, Any] = {"ucid": ucid, "end_ucid": None, "tiers": None, "end_bom_status": "Not requested"}
    if not config.spec.get("end_bom"):
        return result

    values = tiers(data, catalog)
    growth = values["growth_factor"]
    previous_end = ((previous or {}).get("config") or {}).get("bom", {}).get("end_ucid")
    end_base = parse_ucid(previous_end)[0] if previous_end else None

    end = copy.deepcopy(data)
    units = int(end["spec"].get("quantity") or 1) * growth
    end["spec"]["quantity"] = units
    end["quantity"] = units
    end["list_price"] = round((end.get("unit_price") or 0) * units, 2)
    end["notes"] = [f"End BOM of {ucid}: the Start BOM grown {growth} times."]
    end["bom"] = {"role": "End", "start_ucid": ucid, "growth_factor": growth, "tiers": values,
                  "status": GENERATED}
    start_base = parse_ucid(ucid)[0]
    end_ucid = store.save(end, f"End BOM of {ucid}: {summary}", source="end-bom", base=end_base, job_id=job_id,
                          prefer_base=None if end_base else _next_number(start_base))
    data["bom"] = {"role": "Start", "end_ucid": end_ucid, "growth_factor": growth, "tiers": values,
                   "status": GENERATED}
    store.update_config(ucid, data)
    result.update(end_ucid=end_ucid, tiers=values, end_bom_status=GENERATED)
    return result


def bom_rows(saved: dict[str, Any]) -> list[dict[str, Any]]:
    """BOM Details rows (automation layout) of a saved Start BOM: one per billing tier."""
    bom = (saved.get("config") or {}).get("bom") or {}
    if bom.get("role") != "Start":
        return []
    return [
        {"BOM": "Start", "BOM UCID": saved["ucid"], "Tier": "1", **bom["tiers"]["Start"]},
        {"BOM": "End", "BOM UCID": bom["end_ucid"], "Tier": "1", **bom["tiers"]["End"]},
    ]
