# UCID Configurator POC – requirements, decisions and next steps

Read this first when picking the work up. `README.md` covers how to run the app.

## The request

> POC for the new scenario: create a conversational AI application to create the UCID based on the
> chat info or Excel import. Imagine we don't have the OCA application in the backend. We need to
> create an application by using any language such as Python or an LLM model. Expected result: the
> UCID needs to be created with the new application instead of OCA.

A UCID (Unique Configuration ID) is the reference number OCA gives a saved configuration. With it a
configuration can be reopened, changed, shared and passed on to quoting. In this POC the new app
creates and stores the UCID itself.

## What the client answered (questionnaire, 2026-12-03)

| Question | Answer |
|---|---|
| Demo date | **2026-12-09** |
| Success criteria | All of them: configuration and UCID through chat; the same from an Excel import; invalid requests caught and explained; a saved UCID can be opened and changed again |
| Anything else | "To get the success for this POC demo we need to build the strong application same like OCA. OCA is running in Java framework. POC application should have all the features." |
| Everything else (AI provider, data policy, product list, UCID format, Start/End BOM, output, pricing, login, language) | Not answered |

## Decisions taken

- **Separate app, no OCA.** `poc-ucid/` is its own Python app on branch `poc/ucid-chat`; it does not
  use or change the OCA automation. A chat window that drives the existing automation (needs OCA) was
  discussed as a possible later addition, not for this demo.
- **Python** with the standard library plus `openpyxl` only, so installation on office laptops is
  one pip package. Java was mentioned by the client only as what OCA runs on; not confirmed as a requirement.
- **The AI only turns chat text into fields** (model, processors, memory, drives, service, quantity).
  Parts, rules and UCIDs are plain code driven by `data/catalog.json`, so results do not depend on
  which AI is used and a small local model is enough.
- **Any OpenAI-compatible AI, switched in `.env`, no code change:**
  - development and demo: Groq free tier (`https://api.groq.com/openai/v1`, `openai/gpt-oss-20b`);
  - client side, local: Ollama (`http://localhost:11434/v1`), `qwen3:4b` (about 2.5 GB) on a 16 GB
    laptop, `qwen3:8b` (about 5 GB) when memory allows; `gpt-oss:20b` is too heavy for 16 GB;
  - offline parser when no AI is set or the AI cannot be reached, so the demo never stops.
- **Nothing model-specific in the code.** Every rule is read from the catalog (same principle as the
  OCA automation).
- **No personal names or repository links** in anything users see.

## Done (commit dcafc68, 41 offline tests, CI green on Windows and Linux, Python 3.10 and 3.13)

- Browser chat at http://localhost:8080: asks for missing details, applies the rules, lists automatic
  changes, saves a UCID on "yes"; "change …" then "yes" saves the next version (`-02`), old ones kept.
- Rules from the catalog: processor range and choice, parts a processor requires, the same DIMMs on
  every processor within the slots, drive type and bays, controller with drives, required parts,
  service level and years, per-part limits, conflicting parts.
- UCIDs in SQLite (`data/ucid.db`), format `1234567890-01` (`UCID_STYLE=oca`) or
  `UC-2026-000123-01` (`readable`); search, reopen, Excel download.
- Excel template, import (one UCID per row, "Existing UCID" column for a new version) and results file.

## Done (2026-12-07, next steps 1–4; 55 offline tests)

1. **Real product list.** `tools/build_catalog.py <capture folders or zips>` builds `data/catalog.json`
   from captured OCA Menu pages: 7 models (P71437-B21, P75217-B21, P75218-B21, P75220-B21 DL320 Gen12;
   P72176-B21 DL360 Gen12; P83540-B21 DL580 Gen12; S7V49A CM380 Gen12), each with OCA part numbers,
   descriptions, list prices (USD), choice limits and the parts OCA had selected; every other menu part
   can be named by number. P86628-B21 (DL110 Gen12) is skipped: no Processor choice in its captures.
   The `OCA-run-*.zip` files named before (P06011-B21, P46252-B21, P53921-B21, S8J33A, P97048-B21) were
   not on the development PC; add them by running the tool again with those folders. The sample catalog
   is now `tests/fixtures/sample_catalog.json` (rule tests only).
2. **Same Excel as the automation.** `input/OCA-Input-Template.xlsx` imports as-is (Models +
   Components; processor and memory default as OCA starts the model); results in the automation's
   layout (Results with its 32 columns, Summary, BOM Details, BOM UCIDs) plus a BOM sheet with prices.
   Models without a captured menu are "Unsupported", as in the automation.
3. **Start BOM / End BOM.** Two captured End BOM pages (DL320 Gen12, DL380 Gen11 Commvault) gave the
   rule: billing tier "<model> #1 (<memory>GB Memory)", Start = memory × 0.85 allocated, servers,
   cores; End = Start × 3; End BOM UCID is the next number (`5157250710-01` → `5157250711-01`). The pair
   is versioned together; opening an End BOM opens its Start BOM. "No end BOM" in the chat or
   Generate End BOM = No saves the Start BOM only.
4. **UCID format.** A real OCA UCID is `5157250710-01`: the existing `UCID_STYLE=oca` format.

5. **Live AI test with Groq** (2026-12-07, `openai/gpt-oss-20b`): `tools/live_ai_check.py` read 10/10
   demo messages right (29/29 fields, 0.6–0.8 s each, including "half a terabyte", "six 8 TB hard
   disks", "we don't need an end BOM", "two" as an answer), and a whole chat saved a Start/End BOM
   pair. Fixed on the way: a User-Agent of the app's own (Groq's Cloudflare refused Python's default
   with 403 "error code: 1010"); a shorter prompt (no processor lists: 10,000 → 2,600 characters),
   `max_tokens` 512 and low reasoning effort, because the free tier allows 8,000 tokens a minute;
   one wait-and-retry when that limit is hit.

6. **Demo dry run** (2026-12-07, development PC, Groq): the README demo script over HTTP and in a
   headless browser, at presenter pace. Every message read by the AI in 0.4–1 s; Excel downloads; the
   automation template import gives 6 UCID pairs and 14 unsupported. Fixed on the way: Groq read "no
   end BOM", even a bare "no", as agreement to save, and on a plain "yes" echoed the configuration
   with the End BOM switched back on; the app now never saves on a refusal, shows a change made
   together with "yes" before saving, takes End BOM and part numbers from the AI only when the
   message names them, and says "already saved" instead of making an identical next version. "No
   End BOM" now shows in the reply and the panel. The 429 retry reads waits in milliseconds, and
   Groq's raw error text (account id, plans) no longer reaches the chat.

## Next steps, in order (for the 2026-12-09 demo)

1. Demo dry run on the laptop: copy `.env`, start with `run.cmd`, follow the script in `README.md`.
2. Optional: live test with Ollama `qwen3:4b` on the laptop (`python tools/live_ai_check.py`), only
   if the client asks for no cloud AI. If Groq is unreachable, type numbers as digits ("2 x 6530P").
3. If the client sends more run zips, rebuild the catalog with them (`tools/build_catalog.py`).

## Assumptions in the catalog to confirm

- DIMM counts per processor 1, 2, 4, 8, 16 (balanced population); OCA links to HPE's population rules.
- "Standard parts" (power supplies ×2 with matching cords, rail, fan kits, heat sink, controller) are
  what OCA had selected in the captured runs, not OCA's own defaults.
- The billing tier code OCA appends (e.g. "D2E", "52E") is not reproduced.

## Open questions for the client

- POC UCIDs now look exactly like OCA's (`5157250710-01`). Keep that, or use `UCID_STYLE=readable`
  (`UC-2026-000123-01`) so nobody mixes them with real ones?
- Is the Start BOM / End BOM pair needed in the demo (on by default now)? Is growth ×3 right for all
  models, or does it depend on the deal?
- May chat text go to a cloud AI (Groq), and whose API key is used? Otherwise local only (Ollama).
- Which models must the demo cover?
- Must it be Java, or is Python fine?
- "All the features of OCA" cannot be rebuilt by 2026-12-09. Proposed demo scope: 2–3 models with
  the main rules, chat + Excel import, UCID create / open / change, Excel download.

## Notes from the earlier run zips

(Earlier note.) All 8 run zips received so far are failed or unsupported runs (JOB-015, 023, 120–131); none holds a
real UCID, Start/End BOM or billing tier value. They do hold about 220 captured OCA pages with real
part numbers for the models above.
