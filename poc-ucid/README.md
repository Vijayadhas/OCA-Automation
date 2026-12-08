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
opens **http://localhost:8080**. Stop with **Ctrl+C**. If Windows blocks port 8080 (WinError 10013,
common when Hyper-V, WSL or Docker reserve it), the app moves to 8765, 8888, 5080, 9090 or any free
port and prints the address it uses; `POC_PORT` in `.env` sets the first choice.

Behind a company proxy, set it before the first start so pip can download `openpyxl`:
`set HTTPS_PROXY=http://proxy:port` (Windows) or `export HTTPS_PROXY=...`.

## Choose how the chat understands messages

All AI settings are in `.env`. Restart the app after changing it; the badge in the top right shows
which mode is on.

| Mode | `.env` | Notes |
|---|---|---|
| **Offline** (default) | leave `AI_API_KEY` empty | Pattern matching, no AI, no internet. Handles requests like "DL360 Gen12, 2 x 6530P, 256 GB, 4 x 1.92 TB SAS SSD, Entry 5 years, add 2 x P26259-B21". |
| **Groq** (free cloud) | `AI_BASE_URL=https://api.groq.com/openai/v1`<br>`AI_MODEL=openai/gpt-oss-20b`<br>`AI_API_KEY=<your key>` | Free key at [console.groq.com/keys](https://console.groq.com/keys). Understands free text best. Chat text goes to Groq. |
| **Local** (Ollama) | `AI_BASE_URL=http://localhost:11434/v1`<br>`AI_MODEL=qwen3:4b`<br>`AI_API_KEY=ollama` | Nothing leaves the machine. Install [Ollama](https://ollama.com), then `ollama pull qwen3:4b` (about 2.5 GB, fine on a 16 GB laptop) or `qwen3:8b` (about 5 GB, better answers). |

Any other OpenAI-compatible server works the same way (OpenAI, Azure OpenAI, vLLM, LM Studio): set
its address, model and key. **No code changes are needed to switch.** If the AI cannot be reached,
the chat says so and reads the message offline instead, so the demo never stops.

## Demo script

1. *DL360 Gen12, 2 x 6530P, 100 GB memory, 4 x 1.92 TB SAS SSD, Entry 4 years*
   – real OCA parts: a heat sink kit per processor, the storage controller SAS drives need and the
   battery its cache needs, 2 power supplies with matching cords; memory rounded to 128 GB (same DIMMs
   on each processor); list price from OCA's menu.
2. *add 2 x P26259-B21* – any part of the model's menu by number, within OCA's limit for its choice.
3. *yes* – saved as a Start BOM UCID with its End BOM UCID (the next number) and billing tiers
   (servers 1 → 3, cores and memory ×3); Excel downloads for both.
4. *change memory to 512 GB*, then *yes* – both saved as the next version (`…-02`); `-01` is kept.
5. *start over*, then *DL320 4LFF 64gb 6 hdd 8tb* – limited to the 4 bays; single-socket, so no
   processor question.
6. *start over*, *DL580*, then answer the questions (processors, memory); *no end BOM*, *yes*.
7. **Saved UCIDs** tab: search, open a UCID back into the chat (an End BOM opens its Start BOM).
8. **Excel import** tab: upload the automation's own `input/OCA-Input-Template.xlsx` – one UCID pair
   per captured model, "Unsupported" for the others; results in the automation's layout.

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
| `data/catalog.json` | Models, parts, prices and rules, built from captured OCA Menu pages by `tools/build_catalog.py`. |
| `tools/build_catalog.py` | Rebuilds the catalog: `python tools/build_catalog.py <capture folders or zips>`. |
| `tools/live_ai_check.py` | Checks the AI set in `.env` reads the demo messages right: `python tools/live_ai_check.py` (Groq: 10/10, under 1 s each). |
| `app/configurator.py` | Builds and checks a configuration from the catalog rules. |
| `app/bom.py` | Saves a UCID, and its End BOM with billing tiers. |
| `app/ai.py` | OpenAI-compatible AI client (Groq, Ollama, …). |
| `app/parser.py` | Offline reading of messages, and backup for anything the AI misses. |
| `app/chat.py` | The conversation: asks for missing details, shows changes, saves on "yes". |
| `app/store.py` | UCIDs and versions in `data/ucid.db` (SQLite). |
| `app/excel_io.py` | Template, import, results and UCID Excel files. |
| `app/server.py` | Web server and JSON API; `static/index.html` is the page. |
| `tests/` | 55 offline tests: `python -m unittest discover -s tests` (rule tests use `tests/fixtures/sample_catalog.json`) |

### Rules checked (all read from `catalog.json`, nothing model-specific in the code)

- Processor count within the model's range (filled in for single-socket models); processor chosen by
  name ("6530P", "32-core"), part number, or OCA's usual one.
- Parts a processor requires: a heat sink kit per processor.
- Memory: same number of DIMMs per processor, a balanced count (1, 2, 4, 8, 16), within the slots,
  rounded up to a valid total; over the maximum blocks saving.
- Drives: type and interface (SATA, SAS, NVMe) must be offered, count within the bays; a storage
  controller is added with SAS/SATA drives (NVMe connects directly), and a battery for a cache controller.
- Parts every unit needs: power supplies with the same number of power cords, rail kit, fans.
- Any other menu part by number, limited to OCA's "(max N)" for its choice.
- Support service experience (Lite, Entry, Standard) and term (3, 4, 5 years).
- Per-part limits (`limits`) and parts that cannot be combined (`conflicts`).

Automatic changes are shown to the user before saving and stored with the UCID. Problems that cannot
be fixed automatically block saving and are explained.

### Add or change models

Run `python tools/build_catalog.py <folders or zips with captured OCA pages>` (the `html` folders of
automation runs) and restart; models are taken from every Menu page found. Commit the catalog, never
the captured pages. Or edit `data/catalog.json` by hand (or point `POC_CATALOG` in `.env` at another
file). Each model lists its base part, processor options, DIMMs and slots per processor, drive
options, bays and controller, required parts, services, limits, conflicts and every other menu part.

## Data

Saved UCIDs are in `data/ucid.db`, import results in `data/exports/`. Delete them to start fresh.
Set `POC_DATA_DIR` to keep them elsewhere. `UCID_STYLE=readable` gives UCIDs like `UC-2026-000123-01`.
