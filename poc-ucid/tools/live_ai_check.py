"""Live check of the AI set in .env (Groq, Ollama, ...): does it read the demo messages right?

    python tools/live_ai_check.py            # uses .env
    python tools/live_ai_check.py --quick    # first 3 messages only

Each message goes to the AI alone (no offline help) and the fields it returns are compared with the
expected ones. Then a whole chat runs through the app, to a saved UCID, with the AI reading every
message. Nothing is saved outside a temporary folder. Only the demo messages below are sent.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai import AIClient, AIError  # noqa: E402
from app.catalog import Catalog  # noqa: E402
from app.chat import ChatService  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.store import Store  # noqa: E402

# (message, current configuration, assistant's last question, expected fields)
CASES = [
    ("DL360 Gen12, 2 x 6530P, 100 GB memory, 4 x 1.92 TB SAS SSD, Entry 4 years", {}, None,
     {"model": "DL360", "processors": 2, "processor": "6530P", "memory_gb": 100, "drive_count": 4, "drive_tb": 1.92,
      "drive_type": "SSD", "drive_interface": "SAS", "service_level": "Entry", "service_years": 4}),
    ("add 2 x P26259-B21", {"model": "ProLiant Compute DL360 Gen12 10SFF/20EDSFF Hybrid NC"}, None,
     {"components": [("P26259-B21", 2)]}),
    ("yes, save it", {"model": "ProLiant Compute DL360 Gen12 10SFF/20EDSFF Hybrid NC"}, "Shall I save it as a UCID?",
     {"intent": "confirm"}),
    ("I need a DL320 with the 4 LFF bays, 64 gigs of RAM and six 8 TB hard disks", {}, None,
     {"model": "DL320 Gen12 4LFF", "memory_gb": 64, "drive_count": 6, "drive_tb": 8, "drive_type": "HDD"}),
    ("make the memory half a terabyte", {"model": "ProLiant Compute DL360 Gen12 10SFF/20EDSFF Hybrid NC", "memory_gb": 128}, None,
     {"memory_gb": 512}),
    ("two", {"model": "ProLiant Compute DL580 Gen12"}, "How many processors (1-4)?", {"processors": 2}),
    ("standard support for 3 years, and we don't need an end BOM", {"model": "ProLiant Compute DL580 Gen12"}, None,
     {"service_level": "Standard", "service_years": 3, "end_bom": False}),
    ("please open 5157250710-01", {}, None, {"intent": "open", "ucid": "5157250710-01"}),
    ("start over", {"model": "ProLiant Compute DL580 Gen12"}, None, {"intent": "reset"}),
    ("3 servers with NVMe drives, 4 of them, 3.84TB each", {"model": "ProLiant Compute DL360 Gen12 10SFF/20EDSFF Hybrid NC"}, None,
     {"quantity": 3, "drive_count": 4, "drive_tb": 3.84, "drive_interface": "NVMe"}),
]

CHAT = [
    "DL360 Gen12 with two 6530P processors, about 100 GB of memory, four 1.92 TB SAS SSDs, Entry support for 4 years",
    "also add 2 x P26259-B21",
    "change the memory to 512 GB",
    "yes",
]


def same(field: str, got, want, catalog: Catalog) -> bool:
    if want is None:
        return got in (None, "", [])
    if field == "model":
        found, expected = catalog.find(str(got or "")), catalog.find(want)
        return found is not None and found is expected
    if field == "components":
        pairs = {(str(c.get("part", "")).upper(), c.get("qty")) for c in (got or []) if isinstance(c, dict)}
        return set(want) <= pairs
    if field in ("processor", "service_level", "drive_type", "drive_interface", "intent", "ucid"):
        return str(got or "").strip().lower() == str(want).lower()
    try:
        return abs(float(got) - float(want)) < 0.01
    except (TypeError, ValueError):
        return False


def main() -> int:
    args = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    args.add_argument("--quick", action="store_true")
    opts = args.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    settings = load_settings()
    catalog = Catalog.load(settings.catalog_file)
    ai = AIClient(settings, catalog)
    if not ai.enabled:
        print("No AI is set up: fill AI_BASE_URL, AI_MODEL and AI_API_KEY in .env (see .env.example).")
        return 2
    print(f"AI: {ai.describe()}  (prompt {len(ai.system_prompt):,} characters)\n")

    cases = CASES[:3] if opts.quick else CASES
    passed = fields_ok = fields_all = 0
    times = []
    for message, current, question, expected in cases:
        started = time.perf_counter()
        try:
            found = ai.extract(message, current, question)
        except AIError as error:
            print(f"ERROR  {message!r}: {error}")
            continue
        times.append(time.perf_counter() - started)
        wrong = [f"{k}: got {found.get(k)!r}, want {v!r}" for k, v in expected.items() if not same(k, found.get(k), v, catalog)]
        fields_all += len(expected)
        fields_ok += len(expected) - len(wrong)
        passed += not wrong
        print(f"{'ok   ' if not wrong else 'MISS '} {times[-1]:5.1f}s  {message}")
        for line in wrong:
            print(f"              {line}")
    print(f"\nMessages read right: {passed}/{len(cases)}, fields {fields_ok}/{fields_all}")
    if times:
        print(f"Time per message: average {sum(times) / len(times):.1f}s, slowest {max(times):.1f}s")

    if opts.quick:
        return 0 if passed == len(cases) else 1
    print("\nWhole chat through the app (AI reads, offline fills gaps, rules and UCID as usual):")
    chat = ChatService(catalog, Store(Path(tempfile.mkdtemp()) / "live.db"), ai)
    sid, reply = None, {}
    for message in CHAT:
        started = time.perf_counter()
        reply = chat.handle(sid, message)
        sid = reply["session_id"]
        first = reply["reply"].splitlines()[0]
        print(f"  {time.perf_counter() - started:5.1f}s [{reply['understood_by']}] > {message}\n          < {first}")
        if reply.get("warning"):
            print(f"          ! {reply['warning']}")
    saved = bool(reply.get("ucid")) and bool(reply.get("end_ucid"))
    spec = (reply.get("config") or {}).get("spec") or {}
    print(f"\nSaved: {reply.get('ucid')} with End BOM {reply.get('end_ucid')}; memory {spec.get('memory_gb')} GB, "
          f"parts named: {[c['part'] for c in spec.get('components') or []]}")
    ok = passed == len(cases) and saved and spec.get("memory_gb") == 512
    print("RESULT:", "PASS" if ok else "CHECK THE MISSES ABOVE")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
