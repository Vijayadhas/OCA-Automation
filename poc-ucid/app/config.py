"""Settings, read from the environment and from the .env file next to the app.

Every setting has a safe default, so the app starts with no .env at all (offline chat mode).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines. Blank lines and # comments are skipped; quotes are removed."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


@dataclass(frozen=True)
class Settings:
    ai_base_url: str = ""
    ai_model: str = ""
    ai_api_key: str = ""
    ai_mode: str = "auto"          # auto | off
    ai_json_mode: bool = True      # send response_format=json_object
    ai_timeout: float = 120.0
    ucid_style: str = "oca"        # oca (1234567890-01) | readable (UC-2026-000123-01)
    host: str = "127.0.0.1"
    port: int = 8080
    open_browser: bool = True
    data_dir: Path = ROOT / "data"
    catalog_file: Path = ROOT / "data" / "catalog.json"

    @property
    def ai_is_local(self) -> bool:
        return any(h in self.ai_base_url for h in ("://localhost", "://127.0.0.1", "://0.0.0.0", "://[::1]"))

    @property
    def ai_enabled(self) -> bool:
        """On when an AI address and model are set, and a key too unless the AI runs on this machine."""
        if self.ai_mode == "off" or not self.ai_base_url or not self.ai_model:
            return False
        return bool(self.ai_api_key) or self.ai_is_local

    @property
    def db_file(self) -> Path:
        return self.data_dir / "ucid.db"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"


def _bool(value: str, default: bool) -> bool:
    if value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def load_settings(env_file: Path | None = None, overrides: dict[str, str] | None = None) -> Settings:
    merged = read_env_file(env_file if env_file is not None else ROOT / ".env")
    merged.update({k: v for k, v in os.environ.items() if k.startswith(("AI_", "UCID_", "POC_"))})
    if overrides:
        merged.update(overrides)

    def get(key: str, default: str = "") -> str:
        return merged.get(key, default).strip()

    data_dir = Path(get("POC_DATA_DIR") or ROOT / "data")
    catalog = Path(get("POC_CATALOG") or ROOT / "data" / "catalog.json")
    style = get("UCID_STYLE", "oca").lower()
    return Settings(
        ai_base_url=get("AI_BASE_URL").rstrip("/"),
        ai_model=get("AI_MODEL"),
        ai_api_key=get("AI_API_KEY"),
        ai_mode=get("AI_MODE", "auto").lower() or "auto",
        ai_json_mode=_bool(get("AI_JSON_MODE"), True),
        ai_timeout=float(get("AI_TIMEOUT", "120") or 120),
        ucid_style=style if style in ("oca", "readable") else "oca",
        host=get("POC_HOST", "127.0.0.1") or "127.0.0.1",
        port=int(get("POC_PORT", "8080") or 8080),
        open_browser=_bool(get("POC_OPEN_BROWSER"), True),
        data_dir=data_dir,
        catalog_file=catalog,
    )
