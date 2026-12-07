"""The AI part: reads one chat message and returns the request as structured fields.

It talks to any OpenAI-compatible chat API, so the same code works with:
  - Groq (free cloud):   AI_BASE_URL=https://api.groq.com/openai/v1
  - Ollama (local):      AI_BASE_URL=http://localhost:11434/v1
  - OpenAI, or any other compatible server.
Only the standard library is used, so there is nothing extra to install.

The AI never decides parts or rules. It only turns text into the fields below; the configurator
and the catalog do everything else. That is why a small local model is enough.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from .catalog import Catalog
from .config import Settings

FIELDS_HELP = """Return ONLY one JSON object with these keys (use null when the message does not say):
{
  "intent": "configure" | "confirm" | "reset" | "open" | "help",
  "model": string or null,           // one of the model names below
  "processors": integer or null,     // number of processors (CPUs)
  "processor": string or null,       // processor named by the user, e.g. "6530P", "32-core" or a part number
  "memory_gb": integer or null,      // total memory in GB (1 TB = 1024)
  "drive_type": "SSD" | "HDD" | null,
  "drive_interface": "NVMe" | "SAS" | "SATA" | null,
  "drive_count": integer or null,
  "drive_tb": number or null,        // size of one drive in TB (960 GB = 0.96)
  "service_level": string or null,   // one of the service levels below
  "service_years": integer or null,
  "quantity": integer or null,       // number of units (servers)
  "components": [{"part": string, "qty": integer or null}] or null,  // parts named by part number, e.g. P26259-B21; qty 0 = remove
  "end_bom": true | false | null,    // false when the user does not want an End BOM, true when they ask for one
  "ucid": string or null             // a UCID the user wants to open, e.g. 1234567890-01
}
Rules:
- intent "confirm" only when the user agrees to save (yes, ok, save, confirm). "no", "not yet",
  "no end BOM" or any change is never "confirm": use "configure" and fill the change.
- intent "reset" when the user wants to start a new configuration.
- intent "open" when the user wants to open or change a saved UCID.
- Only fill what the user says in THIS message. Changes like "make it 256 GB" fill only memory_gb.
- If the message only answers the assistant's question, fill that one field.
- Do not invent values. Do not add any text outside the JSON."""


class AIError(Exception):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after  # seconds, when a rate limit says when to try again


def retry_after(detail: str) -> float | None:
    """Seconds from a rate-limit reply such as "Please try again in 5.95s" or "in 82.49ms"."""
    match = re.search(r"try again in ([\d.]+)\s*(ms|s)\b", detail)
    if not match:
        return None
    return float(match.group(1)) / (1000 if match.group(2) == "ms" else 1)


def build_prompt(catalog: Catalog) -> str:
    # Kept short on purpose: every message sends this prompt, and Groq's free tier allows 8,000 tokens
    # a minute. Processor options are not listed: the AI passes on what the user named ("6530P",
    # "32-core") and the configurator matches it against the catalog.
    models = []
    for m in catalog.summary():
        interfaces = m.get("drive_interfaces") or []
        models.append(
            f"- {m['name']} (model number {m.get('part', '')}): processors {m['processors']['min']}-{m['processors']['max']}; "
            f"drives {'/'.join(m['drive_types']) or 'none'}{(' ' + '/'.join(interfaces)) if interfaces else ''}"
        )
    return (
        "You read messages from a user who is configuring a server or storage product, "
        "and extract their request as JSON.\n\nModels:\n" + "\n".join(models) +
        f"\n\nService levels: {', '.join(catalog.service_levels())}\n\n" + FIELDS_HELP
    )


def extract_json(text: str) -> dict[str, Any]:
    """The first JSON object in a model's reply, ignoring <think> blocks and ``` fences."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    start = text.find("{")
    if start < 0:
        raise AIError("The AI reply had no JSON")
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    value = json.loads(text[start:i + 1])
                except json.JSONDecodeError as error:
                    raise AIError(f"The AI reply was not valid JSON: {error}") from error
                if not isinstance(value, dict):
                    raise AIError("The AI reply was not a JSON object")
                return value
    raise AIError("The AI reply had an unfinished JSON object")


class AIClient:
    def __init__(self, settings: Settings, catalog: Catalog):
        self.settings = settings
        self.catalog = catalog
        self.system_prompt = build_prompt(catalog)
        self._json_mode = settings.ai_json_mode

    @property
    def enabled(self) -> bool:
        return self.settings.ai_enabled

    def describe(self) -> str:
        if not self.enabled:
            return "Offline (no AI)"
        host = re.sub(r"^https?://", "", self.settings.ai_base_url).split("/")[0]
        return f"{self.settings.ai_model} via {host}"

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        url = self.settings.ai_base_url + "/chat/completions"
        # A User-Agent of its own: Groq's Cloudflare front end refuses Python's default one
        # ("Python-urllib/3.x") with HTTP 403 "error code: 1010".
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "ucid-configurator-poc/1.0"}
        if self.settings.ai_api_key:
            headers["Authorization"] = f"Bearer {self.settings.ai_api_key}"
        request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.settings.ai_timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:300]
            if error.code == 429:
                # The provider's text names the account and its plans; users see only this.
                raise AIError("AI service answered HTTP 429: the AI's per-minute limit was reached",
                              retry_after(detail)) from error
            raise AIError(f"AI service answered HTTP {error.code}: {detail}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise AIError(f"AI service not reachable at {url}: {error}") from error

    def _post_retrying(self, body: dict[str, Any]) -> dict[str, Any]:
        """_post, waiting once when a per-minute limit is hit (HTTP 429 "try again in 5.9s" / "in 82ms")."""
        try:
            return self._post(body)
        except AIError as error:
            if error.retry_after is None or error.retry_after > 20:
                raise
            time.sleep(error.retry_after + 0.5)
            return self._post(body)

    def extract(self, message: str, current: dict[str, Any], last_question: str | None) -> dict[str, Any]:
        """The fields in `message`, as a dict (see FIELDS_HELP)."""
        context = {k: v for k, v in current.items() if v is not None}
        user = (
            f"Current configuration: {json.dumps(context)}\n"
            f"Assistant's last question: {last_question or 'none'}\n"
            f"User message: {message}"
        )
        body: dict[str, Any] = {
            "model": self.settings.ai_model,
            "temperature": 0,
            # The JSON needs ~150 tokens; a cap keeps each request small on free tiers that count
            # tokens per minute (Groq free: 8,000).
            "max_tokens": 512,
            "messages": [{"role": "system", "content": self.system_prompt}, {"role": "user", "content": user}],
        }
        if "gpt-oss" in self.settings.ai_model:
            body["reasoning_effort"] = "low"  # reading fields needs no long reasoning; faster and fewer tokens
        if self._json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            reply = self._post_retrying(body)
        except AIError as error:
            # Some servers reject response_format; try once without it and remember.
            if self._json_mode and "HTTP 400" in str(error):
                self._json_mode = False
                body.pop("response_format", None)
                reply = self._post_retrying(body)
            else:
                raise
        try:
            content = reply["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise AIError(f"Unexpected AI reply: {str(reply)[:200]}") from error
        data = extract_json(content)
        return {k: v for k, v in data.items() if v is not None and v != ""}
