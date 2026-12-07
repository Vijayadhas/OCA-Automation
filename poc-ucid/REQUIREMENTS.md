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
- **The product list is sample data**: 3 models with placeholder part numbers starting `S-`.

## Next steps, in order (for the 2026-12-09 demo)

1. **Real product list.** Build `data/catalog.json` from the OCA pages captured in the earlier run
   zips (the `html` folders in the OCA-run-*.zip files: P06011-B21, P46252-B21, P53921-B21,
   S8J33A, P97048-B21). Take sections, choices and item rows (part number, description) from them,
   and match models by part number as well as by name (`Catalog.find`). Do not commit the raw page
   captures; commit only the catalog built from them.
2. **Same Excel as the automation.** Import the automation's input template
   (`input/OCA-Input-Template.xlsx`: *Models* sheet = Job ID, Model Number, Model Type, Model
   Description, Customer Account, Country, Service Type, Server, Integration Rack Part number,
   Solution Name, Generate End BOM, Enabled, Notes; *Components* sheet = Job ID, Section, Product
   Number, Quantity, Selection Type, Configuration Text, Sequence). Write results in the automation's
   layout: *Results*, *Summary*, *BOM Details* (Job ID, Model Number, BOM, BOM UCID, Tier + columns),
   *BOM UCIDs* (Job ID, Model Number, Start BOM UCID, End BOM UCID, End BOM Associated, Execution
   Status, Comments).
3. **Start BOM and End BOM** with billing tiers, when "Generate End BOM" is Yes: two linked UCIDs.
   Waiting for the client's example of a successful run (see open questions); until then use a simple,
   clearly labelled rule.
4. **UCID format**: switch `UCID_STYLE` (or add a style) once a real OCA UCID example arrives.
5. Live test with a Groq key, and once with Ollama `qwen3:4b` on the 16 GB laptop.
6. Demo dry run following the script in `README.md`.

## Open questions for the client

- One real UCID example from OCA (digits may be masked). Should POC UCIDs look the same, or clearly
  different so nobody mixes them with real ones?
- Is the Start BOM / End BOM pair with billing tiers needed in the demo, or is one configuration with
  one UCID enough? If needed: one successful run's results file (for example JOB-001, "Passed end to
  end"), which shows real UCIDs, Start/End BOM and tier values.
- May chat text go to a cloud AI (Groq), and whose API key is used? Otherwise local only (Ollama).
- Which models must the demo cover?
- Must it be Java, or is Python fine?
- "All the features of OCA" cannot be rebuilt by 2026-12-09. Proposed demo scope: 2–3 models with
  the main rules, chat + Excel import, UCID create / open / change, Excel download.

## Notes from the earlier run zips

All 8 run zips received so far are failed or unsupported runs (JOB-015, 023, 120–131); none holds a
real UCID, Start/End BOM or billing tier value. They do hold about 220 captured OCA pages with real
part numbers for the models above.
