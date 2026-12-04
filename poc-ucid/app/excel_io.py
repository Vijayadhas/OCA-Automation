"""Excel in and out: the import template, importing many configurations at once, and exporting a
saved UCID or an import's results.
"""
from __future__ import annotations

import io
import re
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .catalog import Catalog
from .configurator import build, describe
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
    ("Drive Count", "drive_count"),
    ("Drive Size TB", "drive_tb"),
    ("Service Level", "service_level"),
    ("Service Years", "service_years"),
    ("Quantity", "quantity"),
    ("Existing UCID", "ucid"),
]
HEADER_FILL = PatternFill("solid", fgColor="01A982")
HEADER_FONT = Font(bold=True, color="FFFFFF")


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


ALIASES = {_key(h): f for h, f in COLUMNS}
ALIASES.update({_key(k): v for k, v in {
    "Model Number": "model", "Model Name": "model", "CPU Count": "processors", "CPUs": "processors",
    "CPU": "processor", "Memory": "memory_gb", "Memory (GB)": "memory_gb", "RAM GB": "memory_gb",
    "Drives": "drive_count", "Drive Size (TB)": "drive_tb", "Service": "service_level",
    "Support Level": "service_level", "Years": "service_years", "Qty": "quantity", "UCID": "ucid",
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


def template(catalog: Catalog) -> bytes:
    """The import template with two example rows and a sheet listing what each model offers."""
    wb = Workbook()
    ws = wb.active
    ws.title = INPUT_SHEET
    ws.append([h for h, _ in COLUMNS])
    first = catalog.models[0] if catalog.models else None
    if first:
        ws.append(["JOB-001", first["name"], 2, None, 128, "SSD", 4, 1.92, first["services"][0]["level"] if first.get("services") else None, 5, 1, None])
        ws.append(["JOB-002", first["name"], 1, None, 64, None, None, None, None, None, 2, None])
    _style_header(ws, [12, 30, 12, 22, 12, 12, 12, 14, 14, 14, 10, 18])

    info = wb.create_sheet("Models")
    info.append(["Model", "Family", "Processors", "Processor options", "DIMM sizes (GB)", "Drive types", "Drive bays", "Services (years)"])
    for m in catalog.summary():
        info.append([
            m["name"], m["family"], f"{m['processors']['min']}-{m['processors']['max']}",
            "\n".join(m["processors"]["options"]), ", ".join(map(str, m["memory_dimm_gb"])),
            ", ".join(m["drive_types"]), m["drive_bays"],
            "\n".join(f"{s['level']} ({', '.join(map(str, s['years']))})" for s in m["services"]),
        ])
        for cell in info[info.max_row]:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    _style_header(info, [30, 14, 12, 48, 16, 12, 10, 26])
    return _save(wb)


def read_rows(data: bytes) -> list[dict[str, Any]]:
    """Rows of the import sheet as dicts of spec fields. Uses the "Configurations" sheet, else the first."""
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as error:  # openpyxl raises several types for a bad file
        raise ValueError(f"Not a readable .xlsx file: {error}") from error
    ws = wb[INPUT_SHEET] if INPUT_SHEET in wb.sheetnames else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None)
    if not header:
        raise ValueError("The sheet is empty")
    fields = [ALIASES.get(_key(h)) for h in header]
    if "model" not in fields and "ucid" not in fields:
        raise ValueError("No \"Model\" column found. Download the template to see the expected columns.")
    out = []
    for number, values in enumerate(rows, start=2):
        record = {f: v for f, v in zip(fields, values) if f}
        if all(v in (None, "") for v in record.values()):
            continue
        record["_row"] = number
        out.append(record)
    wb.close()
    return out


def import_rows(rows: list[dict[str, Any]], catalog: Catalog, store: Store) -> list[dict[str, Any]]:
    """Build, check and save every row. A row with "Existing UCID" saves a new version of it,
    taking unchanged values from the saved one."""
    results = []
    for row in rows:
        job = str(row.get("job_id") or f"Row {row['_row']}")
        spec = {k: v for k, v in row.items() if not k.startswith("_") and k not in ("job_id", "ucid")}
        base = None
        if row.get("ucid"):
            saved = store.get(str(row["ucid"]))
            parsed = parse_ucid(str(row["ucid"]))
            if not saved or not parsed:
                results.append(_result(job, row, "Failed", None, None, [f"UCID {row['ucid']} not found"], []))
                continue
            merged = dict(saved["config"]["spec"])
            merged.update({k: v for k, v in spec.items() if v not in (None, "")})
            spec, base = merged, parsed[0]
        config = build(spec, catalog)
        if not config.ready:
            problems = list(config.issues) + [f"Missing: {m.replace('_', ' ')}" for m in config.missing]
            results.append(_result(job, row, "Failed", None, config, problems, config.notes))
            continue
        ucid = store.save(config.as_dict(), describe(config), source="excel", base=base, job_id=job)
        results.append(_result(job, row, "Created" if base is None else "New version", ucid, config, [], config.notes))
    return results


def _result(job: str, row: dict[str, Any], status: str, ucid: str | None, config, problems: list[str], notes: list[str]) -> dict[str, Any]:
    return {
        "job_id": job,
        "row": row.get("_row"),
        "model": (config.model or {}).get("name") if config and config.model else row.get("model"),
        "status": status,
        "ucid": ucid,
        "summary": describe(config) if config and config.model else "",
        "problems": problems,
        "notes": notes,
        "lines": [l.as_dict() for l in config.lines] if config and ucid else [],
        "quantity": (config.spec.get("quantity") or 1) if config else 1,
    }


def _bom_sheet(wb: Workbook, entries: list[tuple[str, str, int, list[dict[str, Any]]]]) -> None:
    ws = wb.create_sheet("BOM")
    ws.append(["Job ID", "UCID", "Part", "Description", "Category", "Qty per unit", "Units", "Total qty"])
    for job, ucid, units, lines in entries:
        for line in lines:
            ws.append([job, ucid, line["part"], line["description"], line["category"], line["qty"], units, line["qty"] * units])
    _style_header(ws, [12, 18, 18, 46, 12, 12, 8, 10])


def results_workbook(results: list[dict[str, Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    ws.append(["Job ID", "Row", "Model", "Status", "UCID", "Configuration", "Problems", "Automatic changes"])
    for r in results:
        ws.append([r["job_id"], r["row"], r["model"], r["status"], r["ucid"], r["summary"], "\n".join(r["problems"]), "\n".join(r["notes"])])
        for cell in ws[ws.max_row]:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        if r["status"] == "Failed":
            ws.cell(ws.max_row, 4).font = Font(bold=True, color="C00000")
    _style_header(ws, [12, 6, 28, 12, 18, 50, 40, 60])
    _bom_sheet(wb, [(r["job_id"], r["ucid"], r["quantity"], r["lines"]) for r in results if r["ucid"]])
    return _save(wb)


def ucid_workbook(saved: dict[str, Any]) -> bytes:
    config = saved["config"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    spec = config["spec"]
    rows = [
        ("UCID", saved["ucid"]), ("All versions", ", ".join(saved.get("versions", []))),
        ("Created (UTC)", saved["created_at"]), ("Created from", saved["source"]), ("Job ID", saved.get("job_id") or ""),
        ("Model", saved["model"]), ("Configuration", saved["summary"]), ("Units", spec.get("quantity") or 1),
        ("Automatic changes", "\n".join(config.get("notes", []))),
    ]
    ws.append(["Field", "Value"])
    for row in rows:
        ws.append(list(row))
        ws.cell(ws.max_row, 2).alignment = Alignment(wrap_text=True, vertical="top")
    _style_header(ws, [20, 90])
    _bom_sheet(wb, [(saved.get("job_id") or "", saved["ucid"], spec.get("quantity") or 1, config["lines"])])
    return _save(wb)
