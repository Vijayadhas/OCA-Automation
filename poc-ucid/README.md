# UCID Configurator – POC

A stand-alone application that creates server and storage configurations and gives each one a
**UCID**, with no OCA behind it. Users describe what they need in a **chat**, or **import an Excel
file**. The application picks the parts from its own product list, checks the rules, and saves the
configuration under a UCID that can be opened, changed (new version) and downloaded as Excel.

## Run it

You need **Python 3.10 or newer** ([python.org](https://www.python.org/downloads/); on Windows tick
*Add python.exe to PATH*). Nothing else: the app uses Python's standard library plus `openpyxl`.

| | |
|---|---|
| Windows | Double-click **`run.cmd`** |
| macOS / Linux | `./run.sh` |
| By hand | `python -m venv .venv`, activate it, `pip install -r requirements.txt`, then `python -m app` |

The first start creates `.venv`, installs `openpyxl` and copies `.env.example` to `.env`. The browser
opens **http://localhost:8080**. Stop with **Ctrl+C**.

Behind a company proxy, set it before the first start so pip can download `openpyxl`:
`set HTTPS_PROXY=http://proxy:port` (Windows) or `export HTTPS_PROXY=...`.

## Choose how the chat understands messages

All AI settings are in `.env`. Restart the app after changing it; the badge in the top right shows
which mode is on.

| Mode | `.env` | Notes |
|---|---|---|
| **Offline** (default) | leave `AI_API_KEY` empty | Pattern matching, no AI, no internet. Handles requests like "DL385 Gen11, 2 x 9354, 128 GB, 4 x 1.92 TB SSD, Lite 5 years". |
| **Groq** (free cloud) | `AI_BASE_URL=https://api.groq.com/openai/v1`<br>`AI_MODEL=openai/gpt-oss-20b`<br>`AI_API_KEY=<your key>` | Free key at [console.groq.com/keys](https://console.groq.com/keys). Understands free text best. Chat text goes to Groq. |
| **Local** (Ollama) | `AI_BASE_URL=http://localhost:11434/v1`<br>`AI_MODEL=qwen3:4b`<br>`AI_API_KEY=ollama` | Nothing leaves the machine. Install [Ollama](https://ollama.com), then `ollama pull qwen3:4b` (about 2.5 GB, fine on a 16 GB laptop) or `qwen3:8b` (about 5 GB, better answers). |

Any other OpenAI-compatible server works the same way (OpenAI, Azure OpenAI, vLLM, LM Studio): set
its address, model and key. **No code changes are needed to switch.** If the AI cannot be reached,
the chat says so and reads the message offline instead, so the demo never stops.

## Demo script

1. *DL385 Gen11, 2 x 9354, 100 GB memory, 4 x 1.92 TB SSD, Lite 4 years*
   – the app adds the fan kit the 280W processor needs and the storage controller the drives need,
   rounds memory to 128 GB (same DIMMs on each processor), and moves 4 years to 5 (Lite is sold
   for 1, 3 or 5 years).
2. *yes* – saved; the UCID is shown with an Excel download.
3. *change memory to 256 GB*, then *yes* – saved as the next version (`…-02`); `-01` is kept.
4. *start over*, then *alletra 4120 1 cpu 64gb 16 ssd critical 5 years* – limited to 12 SSDs.
5. *DL380* then answer the questions it asks (processors, memory).
6. **Saved UCIDs** tab: search, open a UCID back into the chat, download Excel.
7. **Excel import** tab: download the template, upload it – one UCID per row, with a results file
   (status, UCID, problems, automatic changes, and the parts list of every UCID).

## How it works

```
 chat message ──► AI (Groq / Ollama / none) ──► fields: model, CPUs, memory, drives, service, qty
 Excel row ─────────────────────────────────────┘                     │
                                                                      ▼
                         catalog.json ──► configurator (rules) ──► parts list + changes + problems
                                                                      │  user confirms
                                                                      ▼
                                                       store (SQLite) ──► UCID 1234567890-01, -02 …
                                                                      │
                                                                      ▼
                                                           Excel export / search / reopen
```

The AI only turns text into fields. It never chooses parts or applies rules, so a small local model is
enough and results are the same whichever AI is used.

| File | What it does |
|---|---|
| `data/catalog.json` | Models, parts and rules. **Sample data** (part numbers starting `S-`); replace with the real list. |
| `app/configurator.py` | Builds and checks a configuration from the catalog rules. |
| `app/ai.py` | OpenAI-compatible AI client (Groq, Ollama, …). |
| `app/parser.py` | Offline reading of messages, and backup for anything the AI misses. |
| `app/chat.py` | The conversation: asks for missing details, shows changes, saves on "yes". |
| `app/store.py` | UCIDs and versions in `data/ucid.db` (SQLite). |
| `app/excel_io.py` | Template, import, results and UCID Excel files. |
| `app/server.py` | Web server and JSON API; `static/index.html` is the page. |
| `tests/` | 41 offline tests: `python -m unittest discover -s tests` |

### Rules checked (all read from `catalog.json`, nothing model-specific in the code)

- Processor count within the model's range; processor chosen by name ("9354", "gold") or the default.
- Parts a processor requires (for example a fan kit) are added.
- Memory: same number of DIMMs per processor, within the slots, rounded up to a valid total; over the
  maximum blocks saving.
- Drives: type must be offered, count within the bays; a storage controller is added with drives.
- Parts every unit needs (power supplies, rails).
- Support service level must be offered; years moved to the nearest offered.
- Per-part limits (`limits`) and parts that cannot be combined (`conflicts`).

Automatic changes are shown to the user before saving and stored with the UCID. Problems that cannot
be fixed automatically block saving and are explained.

### Add or change models

Edit `data/catalog.json` (or point `POC_CATALOG` in `.env` at another file) and restart. Each model
lists its base part, processor options, DIMMs and slots per processor, drive options, bays and
controller, required parts, services, limits and conflicts.

## Data

Saved UCIDs are in `data/ucid.db`, import results in `data/exports/`. Delete them to start fresh.
Set `POC_DATA_DIR` to keep them elsewhere. `UCID_STYLE=readable` gives UCIDs like `UC-2026-000123-01`.
