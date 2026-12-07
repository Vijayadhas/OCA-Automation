"""Excel in and out: import templates, importing many configurations at once, and exporting a saved
UCID or an import's results.

Two input layouts are read:
  - the OCA automation's input workbook (sheets "Models" and "Components", the same file the team
    already fills in for the automation): one model per Models row, the parts it names on the
    Components sheet; processors and memory default the way OCA starts the model when not named;
  - a one-sheet "Configurations" layout with a column per field (model, processors, memory, ...).
Results are written in the automation's layout: Results, Summary, BOM Details, BOM UCIDs, plus the
parts list of every UCID (BOM).
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timezone
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import bom
from .catalog import Catalog
from .configurator import build, describe, short_cpu
from .store import Store, parse_ucid

INPUT_SHEET = "Configurations"
# Column header -> spec field. Headers are matched ignoring case, spaces and punctuation.
COLUMNS = [
    ("Job ID", "job_id"),
    ("Model", "model"),
    ("Processors", "processors"),
    ("Processor", "processor"),
    ("Memory GB", "memory_gb"),
    ("Drive Type", "drive_type"),
    ("Drive Interface", "drive_interface"),
    ("Drive Count", "drive_count"),
    ("Drive Size TB", "drive_tb"),
    ("Service Level", "service_level"),
    ("Service Years", "service_years"),
    ("Quantity", "quantity"),
    ("Generate End BOM", "end_bom"),
    ("Existing UCID", "ucid"),
]
# The automation's input workbook (input/OCA-Input-Template.xlsx).
MODEL_COLUMNS = [
    "Job ID", "Model Number", "Model Type", "Model Description", "Customer Account", "Country", "Service Type", "Server",
    "Integration Rack Part number", "Solution Name", "Generate End BOM", "Enabled", "Notes",
]
COMPONENT_COLUMNS = ["Job ID", "Section", "Product Number", "Quantity", "Selection Type", "Configuration Text", "Sequence"]
# The automation's results workbook (src/excel/excel-writer.ts).
RESULT_HEADERS = [
    "Job ID", "Model Number", "Execution Status", "UCID", "Quotation Mode", "OCA Config Status",
    "Service Experience", "Service Term", "Data Privacy",
    "Start BOM UCID", "End BOM UCID", "Associate End BOM", "End BOM Status",
    "Start Billing Tier", "Start Billing Tier Custom Name", "Start Allocated Memory", "Start Server", "Start Used CPU Core",
    "End Billing Tier", "End Billing Tier Custom Name", "End Allocated Memory", "End Server", "End Used CPU Core",
    "Selected Components", "Start Time", "End Time", "Duration",
    "Retry Count", "Error Step", "Error Message", "Screenshot Path", "Trace Path",
]
# Added after the automation's columns: what this app knows beyond OCA's page.
EXTRA_RESULT_HEADERS = ["Configuration", "Automatic Changes", "List Price (USD)"]
BOM_DETAIL_HEADERS = ["Job ID", "Model Number", "BOM", "BOM UCID", "Tier"]
TIER_COLUMNS = ["Billing Tier", "Billing Tier Custom Name", "Allocated Memory", "Server", "Used CPU Core"]
BOM_UCID_HEADERS = ["Job ID", "Model Number", "Start BOM UCID", "End BOM UCID", "End BOM Associated", "Execution Status", "Comments"]
EXECUTION = {"Created": "Success", "New version": "Success", "Failed": "Failed", "Skipped": "Skipped", "Unsupported": "Unsupported"}

HEADER_FILL = PatternFill("solid", fgColor="01A982")
HEADER_FONT = Font(bold=True, color="FFFFFF")


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


ALIASES = {_key(h): f for h, f in COLUMNS}
ALIASES.update({_key(k): v for k, v in {
    "Model Number": "model", "Model Name": "model", "CPU Count": "processors", "CPUs": "processors",
    "CPU": "processor", "Memory": "memory_gb", "Memory (GB)": "memory_gb", "RAM GB": "memory_gb",
    "Drives": "drive_count", "Drive Size (TB)": "drive_tb", "Service": "service_level", "Service Type": "service_level",
    "Service Experience": "service_level", "Support Level": "service_level", "Years": "service_years",
    "Service Term": "service_years", "Qty": "quantity", "UCID": "ucid", "End BOM": "end_bom",
    "Model Description": "_description", "Enabled": "_enabled",
}.items()})


def _style_header(ws, widths: list[int]) -> None:
    for cell in ws[1]:
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(vertical="center")
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"


def _save(wb: Workbook) -> bytes:
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _sheet(wb: Workbook, title: str, header: list[str], rows: list[list[Any]], widths: list[int], first: bool = False):
    ws = wb.active if first else wb.create_sheet(title)
    ws.title = title
    ws.append(header)
    for row in rows:
        ws.append(row)
        for cell in ws[ws.max_row]:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    _style_header(ws, widths)
    return ws


# --- templates ----------------------------------------------------------------------------------

def _example_components(model: dict[str, Any], job: str) -> list[list[Any]]:
    cpu = next((o for o in model["processors"]["options"] if o.get("default")), model["processors"]["options"][0])
    dimm = next((d for d in model["memory"]["dimms"] if d.get("default")), model["memory"]["dimms"][0])
    rows = [[job, "Processor", cpu["part"], model["processors"]["min"], "quantity", None, 10],
            [job, "Memory", dimm["part"], 2 * model["processors"]["min"], "quantity", None, 20]]
    drives = model.get("drives", {}).get("options", [])
    if drives:
        rows.append([job, "Storage Devices", drives[0]["part"], 2, "quantity", None, 30])
    return rows


def template(catalog: Catalog) -> bytes:
    """The automation's input workbook, filled with one row per model of the product list."""
    wb = Workbook()
    models = [[f"JOB-{i:03d}", m.get("part", m["base"]["part"]), m.get("family", "Server"), "", "", "", "Random", "", "", "",
               "Yes", "Yes", m["name"]] for i, m in enumerate(catalog.models, start=1)]
    _sheet(wb, "Models", MODEL_COLUMNS, models, [10, 14, 12, 26, 20, 16, 13, 18, 26, 22, 16, 9, 50], first=True)
    components = _example_components(catalog.models[0], "JOB-001") if catalog.models else []
    _sheet(wb, "Components", COMPONENT_COLUMNS, components, [10, 18, 16, 9, 15, 22, 9])
    instructions = [
        ["Models sheet", "", "One row per configuration (the same workbook the OCA automation reads). Each row saves a UCID."],
        ["Job ID", "Required, unique", "Any text, e.g. JOB-001."],
        ["Model Number", "Required", "OCA model part number, e.g. " + ", ".join(m.get("part", "") for m in catalog.models[:3]) + "."],
        ["Service Type", "Optional", "Service experience: " + ", ".join(catalog.service_levels()) + ". Random or blank: the default."],
        ["Generate End BOM", "Yes / No", "Default Yes: a Start BOM UCID and a linked End BOM UCID with billing tiers."],
        ["Enabled", "Yes / No", "Default Yes. No: the row is skipped."],
        ["Other Models columns", "Read if filled", "Model Type, Customer Account, Country, Server, Integration Rack, Solution Name "
         "and Notes are kept for the automation and not used here. Optional extra columns: Existing UCID (save a new version), "
         "Processors, Memory GB, Quantity."],
        ["Components sheet", "Optional", "Parts to select, by OCA part number. Processor, memory and drive parts set those choices; "
         "any other part of the model's menu is added, within OCA's limit for its choice. Without Processor or Memory rows "
         "the model gets OCA's usual processor and one DIMM per processor."],
        ["Section", "Optional", "OCA Menu section, e.g. Processor, Memory, Storage Devices (for reading only)."],
        ["Product Number", "Required per row", "Part number, e.g. " + (components[0][2] if components else "P74568-B21") + "."],
        ["Quantity", "Optional", "Number to select (default 1)."],
    ]
    _sheet(wb, "Instructions", ["Column", "Values", "Meaning"], instructions, [24, 20, 110])
    _models_sheet(wb, catalog)
    return _save(wb)


def simple_template(catalog: Catalog) -> bytes:
    """A one-sheet template with a column per field, and a sheet listing what each model offers."""
    wb = Workbook()
    rows = []
    first = catalog.models[0] if catalog.models else None
    if first:
        level = first["services"][0]["level"] if first.get("services") else None
        rows.append(["JOB-001", first["name"], first["processors"]["max"], None, 128, "SSD", None, 4, 1.92, level, 5, 1, "Yes", None])
        rows.append(["JOB-002", first["name"], first["processors"]["min"], None, 64, None, None, None, None, None, None, 2, "No", None])
    _sheet(wb, INPUT_SHEET, [h for h, _ in COLUMNS], rows, [12, 30, 12, 22, 12, 12, 14, 12, 14, 14, 14, 10, 16, 18], first=True)
    _models_sheet(wb, catalog)
    return _save(wb)


def _models_sheet(wb: Workbook, catalog: Catalog) -> None:
    rows = []
    for m in catalog.summary():
        rows.append([
            m["name"], m.get("part", ""), f"{m['processors']['min']}-{m['processors']['max']}",
            len(m["processors"]["options"]), ", ".join(map(str, m["memory_dimm_gb"])),
            ", ".join(m["drive_types"]) + (f" ({', '.join(m['drive_interfaces'])})" if m.get("drive_interfaces") else ""),
            m["drive_bays"], "\n".join(f"{s['level']} ({', '.join(map(str, s['years']))} years)" for s in m["services"]),
        ])
    _sheet(wb, "Available Models", ["Model", "Model Number", "Processors", "Processor options", "DIMM sizes (GB)",
                                    "Drive types", "Drive bays", "Services"], rows, [40, 14, 11, 10, 26, 24, 10, 26])


# --- reading ------------------------------------------------------------------------------------

def _rows(ws) -> tuple[list[str | None], list[tuple[int, dict[str, Any]]]]:
    values = ws.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else None for h in (next(values, None) or [])]
    out = []
    for number, row in enumerate(values, start=2):
        record = {h: v for h, v in zip(header, row) if h}
        if all(v in (None, "") for v in record.values()):
            continue
        out.append((number, record))
    return header, out


def _by_key(record: dict[str, Any], *names: str) -> Any:
    wanted = {_key(n) for n in names}
    return next((v for h, v in record.items() if _key(h) in wanted and v not in (None, "")), None)


def read_rows(data: bytes) -> list[dict[str, Any]]:
    """The rows to import, as dicts of spec fields plus job_id, ucid and "_" details."""
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as error:  # openpyxl raises several types for a bad file
        raise ValueError(f"Not a readable .xlsx file: {error}") from error
    try:
        if INPUT_SHEET not in wb.sheetnames and "Models" in wb.sheetnames:
            header, _ = _rows(wb["Models"])
            if "modelnumber" in {_key(h) for h in header if h}:
                return _read_automation(wb)
        ws = wb[INPUT_SHEET] if INPUT_SHEET in wb.sheetnames else wb.worksheets[0]
        header, records = _rows(ws)
        fields = [ALIASES.get(_key(h)) for h in header]
        if "model" not in fields and "ucid" not in fields:
            raise ValueError("No \"Model\" or \"Model Number\" column found. Download a template to see the expected columns.")
        out = []
        for number, record in records:
            row = {ALIASES[_key(h)]: v for h, v in record.items() if ALIASES.get(_key(h))}
            if all(v in (None, "") for v in row.values()):
                continue
            row["_row"] = number
            out.append(row)
        return out
    finally:
        wb.close()


def _read_automation(wb) -> list[dict[str, Any]]:
    """The automation's workbook: Models rows, with their Components rows as requested parts."""
    parts: dict[str, list[tuple[float, dict[str, Any]]]] = {}
    sections: dict[str, list[str]] = {}
    if "Components" in wb.sheetnames:
        _, components = _rows(wb["Components"])
        for index, (number, record) in enumerate(components):
            job = str(_by_key(record, "Job ID") or "").strip()
            if not job:
                continue
            part = str(_by_key(record, "Product Number") or "").strip()
            section = str(_by_key(record, "Section") or "").strip()
            sequence = _by_key(record, "Sequence")
            try:
                order = float(sequence) if sequence is not None else index + 1
            except ValueError:
                order = index + 1
            if part:
                parts.setdefault(job, []).append((order, {"part": part, "qty": _by_key(record, "Quantity"), "section": section}))
            elif section:
                sections.setdefault(job, []).append(section)
    _, models = _rows(wb["Models"])
    out = []
    for number, record in models:
        job = str(_by_key(record, "Job ID") or "").strip()
        row: dict[str, Any] = {"_row": number, "_defaults": True, "_layout": "automation", "job_id": job or None}
        for header, value in record.items():
            field = ALIASES.get(_key(header))
            if field and value not in (None, "") and field != "job_id":
                row[field] = value
        if str(row.get("service_level") or "").strip().lower() in ("random", "default"):
            row["service_level"] = None
        row.setdefault("end_bom", "Yes")
        row["components"] = [c for _, c in sorted(parts.get(job, []), key=lambda p: p[0])]
        row["_sections_left"] = sections.get(job, [])
        out.append(row)
    return out


# --- importing ----------------------------------------------------------------------------------

def import_rows(rows: list[dict[str, Any]], catalog: Catalog, store: Store) -> list[dict[str, Any]]:
    """Build, check and save every row. A row with "Existing UCID" saves a new version of it,
    taking unchanged values from the saved one."""
    results = []
    for row in rows:
        started = datetime.now(timezone.utc)
        job = str(row.get("job_id") or f"Row {row['_row']}")
        spec = {k: v for k, v in row.items() if not k.startswith("_") and k not in ("job_id", "ucid")}
        if str(row.get("_enabled") or "").strip().lower() in ("no", "n", "false", "0"):
            results.append(_result(job, row, "Skipped", None, None, ["Enabled is No"], [], started))
            continue
        base = None
        if row.get("ucid"):
            saved = store.get(str(row["ucid"]))
            parsed = parse_ucid(str(row["ucid"]))
            if not saved or not parsed:
                results.append(_result(job, row, "Failed", None, None, [f"UCID {row['ucid']} not found"], [], started))
                continue
            merged = dict(saved["config"]["spec"])
            merged.update({k: v for k, v in spec.items() if v not in (None, "", [])})
            spec, base = merged, parsed[0]
        if row.get("_description") and not catalog.find(spec.get("model")) and catalog.find(str(row["_description"])):
            spec["model"] = row["_description"]
        config = build(spec, catalog, use_defaults=bool(row.get("_defaults")))
        notes = list(config.notes) + [f"Section {s}: left to OCA's usual selection." for s in row.get("_sections_left", [])]
        if not config.ready:
            unsupported = config.model is None and bool(spec.get("model"))
            problems = list(config.issues) + ([] if unsupported else [f"Missing: {m.replace('_', ' ')}" for m in config.missing])
            status = "Unsupported" if unsupported else "Failed"
            results.append(_result(job, row, status, None, config, problems, notes, started))
            continue
        saved = bom.save(store, catalog, config, source="excel", base=base, job_id=job, notes=notes)
        results.append(_result(job, row, "Created" if base is None else "New version", saved, config, [], notes, started))
    return results


def _result(job: str, row: dict[str, Any], status: str, saved: dict[str, Any] | None, config, problems: list[str],
            notes: list[str], started: datetime) -> dict[str, Any]:
    ended = datetime.now(timezone.utc)
    spec = config.spec if config else {}
    model_number = str(row.get("model") or "") if row.get("_layout") == "automation" else (
        (config.model or {}).get("part", "") if config and config.model else str(row.get("model") or ""))
    return {
        "job_id": job,
        "row": row.get("_row"),
        "model": (config.model or {}).get("name") if config and config.model else row.get("model"),
        "model_number": model_number,
        "status": status,
        "ucid": saved["ucid"] if saved else None,
        "end_ucid": saved["end_ucid"] if saved else None,
        "end_bom_status": saved["end_bom_status"] if saved else ("Not requested" if not spec.get("end_bom") else ""),
        "tiers": saved["tiers"] if saved else None,
        "service_level": spec.get("service_level") if saved else None,
        "service_years": spec.get("service_years") if saved else None,
        "summary": describe(config) if config and config.model else "",
        "problems": problems,
        "notes": notes,
        "lines": [l.as_dict() for l in config.lines] if config and saved else [],
        "quantity": (spec.get("quantity") or 1) if config else 1,
        "list_price": round(config.unit_price * (spec.get("quantity") or 1), 2) if config and saved else None,
        "started": started.isoformat(timespec="seconds"),
        "ended": ended.isoformat(timespec="seconds"),
        "duration": round((ended - started).total_seconds(), 3),
    }


# --- writing ------------------------------------------------------------------------------------

def _selected(lines: list[dict[str, Any]]) -> str:
    return "; ".join(f"{l['category']}: {l['part']} x{l['qty']}" for l in lines if l["category"] != "Base")


def _bom_sheet(wb: Workbook, entries: list[tuple[str, str, int, list[dict[str, Any]]]]) -> None:
    rows = []
    for job, ucid, units, lines in entries:
        for line in lines:
            price = line.get("price")
            rows.append([job, ucid, line["part"], line["description"], line["category"], line["qty"], units,
                         line["qty"] * units, price, round(price * line["qty"] * units, 2) if price is not None else None])
    _sheet(wb, "BOM", ["Job ID", "UCID", "Part", "Description", "Category", "Qty per unit", "Units", "Total qty",
                       "Unit list price (USD)", "Extended list price (USD)"], rows, [12, 16, 14, 60, 11, 11, 8, 9, 14, 16])


def _tier_values(tiers: dict[str, Any] | None, which: str) -> list[Any]:
    values = (tiers or {}).get(which) or {}
    return [values.get(k, "") for k in TIER_COLUMNS]


def results_workbook(results: list[dict[str, Any]]) -> bytes:
    """Import results in the automation's layout, with the parts list of every UCID."""
    wb = Workbook()
    rows = []
    for r in results:
        error = "\n".join(r["problems"])
        rows.append([
            r["job_id"], r["model_number"], EXECUTION.get(r["status"], r["status"]), r["ucid"] or "",
            "aaS" if r["ucid"] else "", "Saved" if r["ucid"] else "",
            r["service_level"] or "", f"{r['service_years']} Years" if r["service_years"] else "", "None/Manual" if r["ucid"] else "",
            r["ucid"] or "", r["end_ucid"] or "", "Yes" if r["end_ucid"] else "No", r["end_bom_status"] if r["ucid"] else "",
            *_tier_values(r["tiers"], "Start"), *_tier_values(r["tiers"], "End"),
            _selected(r["lines"]), r["started"], r["ended"], r["duration"], 0,
            "Configuration rules" if error else "", error, "", "",
            r["summary"], "\n".join(r["notes"]), r["list_price"],
        ])
    ws = _sheet(wb, "Results", RESULT_HEADERS + EXTRA_RESULT_HEADERS, rows,
                [10, 14, 12, 16, 8, 10, 12, 10, 11, 16, 16, 9, 22] + [26, 26, 10, 8, 10] * 2 + [50, 20, 20, 8, 6, 14, 40, 8, 8, 50, 60, 14],
                first=True)
    for i, r in enumerate(results, start=2):
        if r["status"] in ("Failed", "Unsupported"):
            ws.cell(i, 3).font = Font(bold=True, color="C00000")
    count = lambda status: sum(1 for r in results if EXECUTION.get(r["status"]) == status)
    _sheet(wb, "Summary", ["Total", "Success", "Failed", "Skipped", "Unsupported", "End BOM Generated", "Start Time", "End Time",
                           "Total Duration"],
           [[len(results), count("Success"), count("Failed"), count("Skipped"), count("Unsupported"),
             sum(1 for r in results if r["end_ucid"]), min((r["started"] for r in results), default=""),
             max((r["ended"] for r in results), default=""), round(sum(r["duration"] for r in results), 3)]],
           [8, 9, 8, 9, 12, 18, 22, 22, 14])
    details = []
    for r in results:
        if r["end_ucid"]:
            details.append([r["job_id"], r["model_number"], "Start", r["ucid"], "1", *_tier_values(r["tiers"], "Start")])
            details.append([r["job_id"], r["model_number"], "End", r["end_ucid"], "1", *_tier_values(r["tiers"], "End")])
    _sheet(wb, "BOM Details", BOM_DETAIL_HEADERS + TIER_COLUMNS, details, [10, 14, 7, 16, 6, 34, 34, 16, 8, 14])
    _sheet(wb, "BOM UCIDs", BOM_UCID_HEADERS, [[
        r["job_id"], r["model_number"], r["ucid"] or "", r["end_ucid"] or "", "Yes" if r["end_ucid"] else "No",
        EXECUTION.get(r["status"], r["status"]), ("; ".join(r["problems"]) or r["end_bom_status"])[:500],
    ] for r in results], [10, 14, 16, 16, 18, 16, 60])
    _bom_sheet(wb, [(r["job_id"], r["ucid"], r["quantity"], r["lines"]) for r in results if r["ucid"]])
    return _save(wb)


def ucid_workbook(saved: dict[str, Any]) -> bytes:
    config = saved["config"]
    spec = config["spec"]
    info = config.get("bom") or {}
    cpu = next((l for l in config["lines"] if l["category"] == "Processor"), None)
    rows = [
        ("UCID", saved["ucid"]), ("All versions", ", ".join(saved.get("versions", []))),
        ("BOM", info.get("role", "")),
        ("Start BOM UCID", saved["ucid"] if info.get("role") == "Start" else info.get("start_ucid", "")),
        ("End BOM UCID", info.get("end_ucid", "") if info.get("role") == "Start" else (saved["ucid"] if info else "")),
        ("End BOM Status", info.get("status", "Not requested")),
        ("Created (UTC)", saved["created_at"]), ("Created from", saved["source"]), ("Job ID", saved.get("job_id") or ""),
        ("Model", saved["model"]), ("Model Number", (config.get("model") or {}).get("part", "")),
        ("Configuration", saved["summary"]), ("Processor", short_cpu(cpu["description"]) if cpu else ""),
        ("Service Experience", spec.get("service_level") or ""),
        ("Service Term", f"{spec['service_years']} Years" if spec.get("service_years") else ""),
        ("Units", spec.get("quantity") or 1), ("List price (USD)", config.get("list_price")),
        ("Automatic changes", "\n".join(config.get("notes", []))),
    ]
    wb = Workbook()
    _sheet(wb, "Summary", ["Field", "Value"], [list(r) for r in rows], [20, 100], first=True)
    _bom_sheet(wb, [(saved.get("job_id") or "", saved["ucid"], spec.get("quantity") or 1, config["lines"])])
    if info.get("tiers"):
        start_ucid = saved["ucid"] if info.get("role") == "Start" else info.get("start_ucid", "")
        end_ucid = info.get("end_ucid", "") if info.get("role") == "Start" else saved["ucid"]
        _sheet(wb, "BOM Details", ["BOM", "BOM UCID", "Tier"] + TIER_COLUMNS, [
            ["Start", start_ucid, "1", *_tier_values(info["tiers"], "Start")],
            ["End", end_ucid, "1", *_tier_values(info["tiers"], "End")],
        ], [7, 16, 6, 34, 34, 16, 8, 14])
    return _save(wb)
