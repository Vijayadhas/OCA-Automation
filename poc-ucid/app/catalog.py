"""The product list: models, their parts and their rules, read from a JSON file.

Nothing about a particular model lives in the code. Replacing data/catalog.json with the real
product list is all it takes to support other models.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

Model = dict[str, Any]


def normalise(text: str) -> str:
    """Lower case, with runs of spaces, dashes and underscores collapsed to one space."""
    return re.sub(r"[\s_\-]+", " ", (text or "").lower()).strip()


class Catalog:
    def __init__(self, data: dict[str, Any]):
        self.models: list[Model] = list(data.get("models", []))
        self._by_id = {m["id"]: m for m in self.models}
        # Start BOM / End BOM settings (growth factor, ...); empty when the catalog has none.
        self.end_bom: dict[str, Any] = dict(data.get("end_bom") or {})

    @classmethod
    def load(cls, path: Path) -> "Catalog":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def get(self, model_id: str | None) -> Model | None:
        return self._by_id.get(model_id or "")

    def names(self) -> list[str]:
        return [m["name"] for m in self.models]

    def _keys(self, model: Model) -> list[str]:
        names = [model["name"], model["id"], model.get("part"), model.get("base", {}).get("part"), *model.get("aliases", [])]
        return list(dict.fromkeys(normalise(k) for k in names if k))

    def find(self, text: str | None) -> Model | None:
        """The model a name refers to: exact name, id or alias first, then the longest alias found in the text."""
        if not text:
            return None
        wanted = normalise(text)
        for model in self.models:
            if wanted in self._keys(model):
                return model
        best: tuple[int, Model] | None = None
        padded = f" {wanted} "
        compact = wanted.replace(" ", "")
        for model in self.models:
            for key in self._keys(model):
                hit = f" {key} " in padded or (len(key) >= 5 and key.replace(" ", "") in compact)
                if hit and (best is None or len(key) > best[0]):
                    best = (len(key), model)
        return best[1] if best else None

    def service_levels(self) -> list[str]:
        seen: list[str] = []
        for model in self.models:
            for service in model.get("services", []):
                if service["level"] not in seen:
                    seen.append(service["level"])
        return seen

    def summary(self) -> list[dict[str, Any]]:
        """A short description of every model, used for the AI prompt and the UI."""
        out = []
        for m in self.models:
            drive_options = m.get("drives", {}).get("options", [])
            out.append({
                "id": m["id"],
                "name": m["name"],
                "part": m.get("part", m["base"]["part"]),
                "family": m.get("family", ""),
                "processors": {
                    "min": m["processors"]["min"],
                    "max": m["processors"]["max"],
                    "options": [o["description"] for o in m["processors"]["options"]],
                },
                "memory_dimm_gb": [d["gb"] for d in m["memory"]["dimms"]],
                "drive_types": sorted({o["type"] for o in drive_options}),
                "drive_interfaces": sorted({o["interface"] for o in drive_options if o.get("interface")}),
                "drive_bays": m.get("drives", {}).get("bays", 0),
                "services": [{"level": s["level"], "years": s["years"]} for s in m.get("services", [])],
            })
        return out
