# CLAUDE.md – UCID Configurator POC (`poc-ucid/`)

Read `REQUIREMENTS.md` first (request, client answers, decisions, next steps, open questions), then
`README.md` (how to run, architecture). This POC is separate from the OCA automation in the rest of
the repository; the root `CLAUDE.md` rules about OCA selectors apply there, not here.

## Rules

- Python 3.10+, standard library plus `openpyxl` only. Ask before adding any other dependency.
- Nothing model-specific in `app/`: every model, part and rule comes from `data/catalog.json`.
- The AI only extracts fields (`app/ai.py`); it never chooses parts or applies rules.
- Keep the offline parser (`app/parser.py`) working: it is the fallback when no AI is reachable.
- No personal names or repository links in any file users see (README, UI, Excel output, docs).
- Do not commit OCA page captures or run zips; only data derived from them (the catalog).
- Add or update tests in `tests/` with every logic change, and add a row to the change log in
  `docs/DEVELOPMENT_WORKFLOW.md`.

## Commands (run inside `poc-ucid/`)

```text
run.cmd                                   # Windows: set up .venv and start
./run.sh                                  # macOS / Linux
python -m unittest discover -s tests      # tests (no network needed)
python -m app                             # start without the scripts
python tools/build_catalog.py <dirs|zips> # rebuild data/catalog.json from captured OCA pages
python tools/live_ai_check.py             # live check of the AI set in .env (sends only demo messages)
```
