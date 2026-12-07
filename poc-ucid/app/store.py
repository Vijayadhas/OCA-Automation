"""Saved configurations and their UCIDs, in a SQLite file.

A UCID is a base number plus a two-digit version: 1234567890-01. Changing a saved configuration
saves it again under the same base with the next version (-02, -03, ...); old versions are kept.
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UCID_PATTERN = re.compile(r"\b(\d{10}|UC-\d{4}-\d{6})(?:-(\d{2}))?\b", re.IGNORECASE)


def parse_ucid(text: str) -> tuple[str, int | None] | None:
    """(base, version) from text holding a UCID; version is None when only the base is given."""
    match = UCID_PATTERN.search(text or "")
    if not match:
        return None
    return match.group(1).upper(), int(match.group(2)) if match.group(2) else None


def format_ucid(base: str, version: int) -> str:
    return f"{base}-{version:02d}"


class Store:
    def __init__(self, db_file: Path, style: str = "oca"):
        self.style = style
        Path(db_file).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(db_file), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.execute(
                """CREATE TABLE IF NOT EXISTS configs (
                    base TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    model TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    source TEXT NOT NULL,
                    job_id TEXT,
                    config_json TEXT NOT NULL,
                    PRIMARY KEY (base, version)
                )"""
            )
            self._db.execute("CREATE TABLE IF NOT EXISTS counter (id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)")
            self._db.execute("INSERT OR IGNORE INTO counter (id, value) VALUES (1, 0)")

    def close(self) -> None:
        self._db.close()

    def _new_base(self, prefer: str | None = None) -> str:
        if prefer and not self._db.execute("SELECT 1 FROM configs WHERE base = ?", (prefer,)).fetchone():
            if self.style == "readable" and prefer.startswith("UC-"):
                self._db.execute("UPDATE counter SET value = MAX(value, ?) WHERE id = 1", (int(prefer.rsplit("-", 1)[1]),))
            return prefer
        if self.style == "readable":
            self._db.execute("UPDATE counter SET value = value + 1 WHERE id = 1")
            value = self._db.execute("SELECT value FROM counter WHERE id = 1").fetchone()[0]
            return f"UC-{datetime.now().year}-{value:06d}"
        while True:
            base = str(random.randint(1_000_000_000, 9_999_999_999))
            if not self._db.execute("SELECT 1 FROM configs WHERE base = ?", (base,)).fetchone():
                return base

    def save(self, config: dict[str, Any], summary: str, source: str = "chat", base: str | None = None,
             job_id: str | None = None, prefer_base: str | None = None) -> str:
        """Save a configuration and return its UCID. With `base`, saves the next version of it; else a
        new UCID, `prefer_base` when that number is free (OCA numbers an End BOM right after its Start BOM)."""
        with self._lock, self._db:
            if base:
                row = self._db.execute("SELECT MAX(version) FROM configs WHERE base = ?", (base,)).fetchone()
                if row[0] is None:
                    raise KeyError(f"UCID {base} not found")
                version = row[0] + 1
            else:
                base, version = self._new_base(prefer_base), 1
            self._db.execute(
                "INSERT INTO configs (base, version, created_at, model, summary, source, job_id, config_json) VALUES (?,?,?,?,?,?,?,?)",
                (
                    base, version, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    (config.get("model") or {}).get("name", ""), summary, source, job_id, json.dumps(config),
                ),
            )
        return format_ucid(base, version)

    def update_config(self, ucid: str, config: dict[str, Any]) -> None:
        """Replace the stored configuration of one saved UCID (used to link a Start BOM to its End BOM)."""
        parsed = parse_ucid(ucid)
        if not parsed or parsed[1] is None:
            raise KeyError(f"UCID {ucid} not found")
        with self._lock, self._db:
            done = self._db.execute("UPDATE configs SET config_json = ? WHERE base = ? AND version = ?",
                                    (json.dumps(config), parsed[0], parsed[1])).rowcount
        if not done:
            raise KeyError(f"UCID {ucid} not found")

    def get(self, ucid: str) -> dict[str, Any] | None:
        """A saved configuration by UCID; a base alone gives its latest version."""
        parsed = parse_ucid(ucid)
        if not parsed:
            return None
        base, version = parsed
        with self._lock:
            if version is None:
                row = self._db.execute("SELECT * FROM configs WHERE base = ? ORDER BY version DESC LIMIT 1", (base,)).fetchone()
            else:
                row = self._db.execute("SELECT * FROM configs WHERE base = ? AND version = ?", (base, version)).fetchone()
            versions = [r[0] for r in self._db.execute("SELECT version FROM configs WHERE base = ? ORDER BY version", (base,))]
        return self._row(row, versions) if row else None

    def list(self, query: str = "", limit: int = 200) -> list[dict[str, Any]]:
        like = f"%{query.strip()}%"
        with self._lock:
            rows = self._db.execute(
                """SELECT * FROM configs
                   WHERE (base || '-' || printf('%02d', version)) LIKE ? OR model LIKE ? OR summary LIKE ? OR IFNULL(job_id,'') LIKE ?
                   ORDER BY created_at DESC, base, version DESC LIMIT ?""",
                (like, like, like, like, limit),
            ).fetchall()
        return [self._row(r, None, full=False) for r in rows]

    @staticmethod
    def _row(row: sqlite3.Row, versions: list[int] | None, full: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ucid": format_ucid(row["base"], row["version"]),
            "base": row["base"],
            "version": row["version"],
            "created_at": row["created_at"],
            "model": row["model"],
            "summary": row["summary"],
            "source": row["source"],
            "job_id": row["job_id"],
        }
        if full:
            out["config"] = json.loads(row["config_json"])
            out["versions"] = [format_ucid(row["base"], v) for v in versions or []]
        return out
