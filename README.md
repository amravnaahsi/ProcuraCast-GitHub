# ProcuraCast: procurement specialists Amber can call

Kaya AI Grand Challenge · Track 03 Vertical Agents (Amber sub-agents) · Students division

ProcuraCast is a suite of three construction-procurement specialists. Each can be called on its own by another agent over MCP, and they also run as one chain where each output feeds the next.

**Demo video:** https://youtu.be/fd_O0PPTD_U  ·  **Pitch deck:** https://drive.google.com/file/d/13VOZEmaEac3gD1NYt7sce-o3mJGRi6f9/view?usp=sharing

**Team Reflections, IIT Bombay:** Ishaan · Nyasa · Paritosh

**Try it in 30 seconds, no API key needed:**

```bash
pip install -r requirements.txt
python -m procuracast eval/suite/s1 --specialist suite --offline   # compliance -> bid leveling -> delivery risk
python demo_agent.py                                               # another agent calling the specialists over MCP
```

| Specialist | What it does (Track 03 wording) | MCP tools |
|---|---|---|
| **Spec & submittal compliance** | Checks each supplier document against the specification line by line and marks every requirement complies, deviates, missing or unverifiable, citing both documents. | `check_compliance_documents`, `check_compliance_folder` |
| **Bid leveling** | Puts bids on a common scope, prices hidden exclusions and conditions, adds delay cost, and recommends an award with reasons, or asks the one question that decides it. | `level_bids_documents`, `level_bids_folder` |
| **Schedule & delivery risk** (with lead-time ranges) | Forecasts each supplier's arrival as a range (P50/P80/P90) from the buyer's order history, ranks the risk of missing the site date, and suggests actions. | `assess_delivery_risk_documents`, `assess_delivery_risk_folder` |
| **Whole suite** | Compliance, then leveling of the compliant bids only, then delivery risk for the winner, then a brief for the buyer. | `review_package_documents`, `review_package_folder` |

## How it works

- **Gemini 3.5 Flash reads.** It extracts facts from messy RFQs, quotes, revision letters and submittals as JSON, and every fact must carry a verbatim quote with its file and line.
- **Python checks and decides.** Every quote is searched for in the source file, and every number is re-read from its quote. All arithmetic, unit conversion (HP/kW/W, m3/h/LPM, mm/inch, V/kV, A/kA, kVA, IP digits), landed costs, the award decision and the risk statistics are plain, tested Python. The model never does maths and never decides.
- **A rules engine reads every packet too.** It is a second opinion and the offline fallback. If it and the AI disagree on the winner, a person decides.
- **Delivery risk uses no language model**: reference-class forecasting on `history.csv`, Kaplan–Meier with open orders right-censored, a Jeffreys interval for small samples, propagated through `schedule.csv`. It is advisory and never overrides the contractual award.

## Quick start

Needs Python 3.10+. The MCP library is pinned to version 1 (`mcp>=1.20,<2`); version 2 changed its API.

```bash
pip install -r requirements.txt

# Run on a package folder (RFQ, bids, revisions, submittals, history.csv, schedule.csv; any file names)
python -m procuracast eval/suite/s1 --specialist suite        # all three, in order
python -m procuracast eval/suite/s1 --specialist compliance
python -m procuracast eval/dev/p1                             # bid leveling (default)
python -m procuracast eval/suite/s1 --specialist risk

# Add --json for the structured output, --out DIR to save JSON and a readable report.
```

**Without a Gemini key**, add `--offline`. It replays the real Gemini 3.5 Flash replies recorded in `recordings/` for every test packet, so every result in this README can be reproduced for free. **With a key**, set `GEMINI_API_KEY` and it calls Gemini live; replies are recorded for replay.

The model can be changed with `--model` or `PROCURACAST_MODEL`.

> Gemini free-tier content may be used by Google to improve its products. Use only non-confidential documents with a live key. All packets in this repo are synthetic.

## Use it from another agent (MCP)

```json
{ "mcpServers": { "procuracast": { "command": "python", "args": ["-m", "procuracast.server"], "cwd": "/path/to/ProcuraCast" } } }
```

`python demo_agent.py` is a minimal stand-in for Amber. It starts the server, lists its tools, calls the compliance specialist alone, then the whole suite, and prints the structured fields an agent acts on: status, confidence, hand-off and sources.

The `*_documents` tools take the documents' text, so they work across machines. The `*_folder` tools take a folder on the server's machine; set `PROCURACAST_INBOX` to restrict which folders may be read.

## Shared data formats

Every specialist returns JSON with a `schema` name (`procuracast.compliance/1`, `procuracast.bid_leveling/1`, `procuracast.delivery_risk/1`, `procuracast.package_review/1`) and the same building blocks (`procuracast/schema.py`):

- **Evidence**: `{doc, file, lines, quote}`. Every finding carries at least one.
- **Fact**: a value with its `confidence` (0–1) and evidence.
- **LandedCost**: `{low, point, high}`, a range when the documents are ambiguous.
- **Question**: what to ask, whom, and the break-even.
- **Handoff**: `{required, reason}`.

Compliance's verdicts feed leveling (non-compliant suppliers are excluded by their files). Leveling's winner and promised day feed delivery risk.

## Confidence and hand-off to a person

- Every fact has a confidence. A decision resting on a deciding fact below 0.6 is handed to a person, with the reason.
- If a bid's cost is a range that can change the winner (a supplier wins only if its worst case beats every rival's best case), leveling does not award. It returns the one question that decides it.
- Deviations, missing data and "or approved equal" claims go to the engineer.
- If the AI reader and the rules engine pick different winners, a person decides.
- No award is made while any eligible bid has no verified price.

## Nothing made up, no built-in answers

- Suppliers, products and figures come only from the documents. A quote that is not found in its source counts for nothing, and the item becomes `missing`, flagged as a possible fabrication. `python eval/fabrication_check.py` shows this on a deliberately faulty reader reply.
- `tests/test_no_leakage.py` fails the build if any supplier name or expected figure from the test packets appears in the code.
- Metamorphic tests check that renamed, shuffled and flattened files, swapped supplier names, Western vs Indian digit grouping and "INR" vs "Rs." give identical answers. Run them with `python -m pytest -q` (152 tests).

## Models, cost and time per run

One model: **Gemini 3.5 Flash** (`gemini-3.5-flash`), Google AI Studio free tier, temperature 0, JSON output. Risk and all checking are plain Python.

| Per package | Model calls | 3–4 files | 9–10 files | Cost (free tier · paid rate) |
|---|---|---|---|---|
| Compliance | 1 | ≈17 s (15–20 s) | ≈49 s (40–53 s) | $0 · ≈$0.01–0.04 |
| Bid leveling | 1 | ≈17 s (15–20 s) | ≈49 s (40–53 s) | $0 · ≈$0.01–0.04 |
| Delivery risk | 0 | 0.1 s | 0.1 s | $0 |
| Whole suite | 2 (in sequence) | ≈35 s (30–40 s) | ≈98 s (80–106 s) | $0 · ≈$0.02–0.08 |
| Offline (`--offline` replay or rules) | 0 | 0.03 s | 0.03 s | $0 |

Measured on 24 live Gemini calls. The brackets show the middle half of runs, and time grows by about 5 s per file read. A typical call uses about 1.1k tokens in and 1.1k out; a 10-file package about 4k in and 3.3k out. Paid rate: $1.50 / $9 per million input / output tokens. The free tier allows about 20 calls a day, and the client waits and retries on rate limits.

## Evaluation

Real Gemini 3.5 Flash replies, all recorded in `recordings/`. Reproduce them with no key:

```bash
# Windows PowerShell: $env:PROCURACAST_READER='ai'; $env:PROCURACAST_OFFLINE='1'
PROCURACAST_READER=ai PROCURACAST_OFFLINE=1 python eval/score.py eval/fresh13
python eval/score_compliance.py
```

| Specialist | Set | Result |
|---|---|---|
| Compliance | `eval/compliance` c1–c3: 2 suppliers × ~9 requirements each, written and hashed (`COMPLIANCE.sha256`) **before the compliance code** | **56/56 findings** |
| Bid leveling | `fresh13`: 13 packets written independently by a separate AI reviewer (ChatGPT) | **13/13 decisions, 27/27 landed costs** |
| Bid leveling | `dev` (8), `blind` (4), `blind2` (4), `authored6` (6) | 22/22 decisions, 70/70 landed costs |
| Whole suite | `suite/s1` | correct exclusion, award and risk |
| All leveling | 35 packets | **0 wrong awards**: every miss would be a question or a hand-off, never a wrong supplier |

Honest caveats:
- The leveling sets were used to find and fix bugs during development (an earlier rules-only version scored 0/13 on `fresh13`), so they are now regression tests rather than blind tests.
- The compliance set was locked before the code was written.
- The risk model's P80 is checked only in simulation (it covers about 80%).
- A fresh blind set, written by someone who has not seen the code, is the honest next test: `python eval/score.py <folder> -v` (format in `eval/README.md`).

## Data: where it came from

- **All packages are synthetic sample data**: RFQs, bids, revision letters, submittals, order history and schedules written as text files. No confidential client data was used, and no figure refers to a real offer. Some development packets use well-known equipment brand names only as realistic supplier labels; the prices, scopes, dates and terms are invented.
- `eval/dev`: the supplied development packets. `eval/blind`, `eval/blind2`, `eval/authored6`, `eval/compliance` and `eval/suite`: written for this project, each with an answer key (`gold.json`), and several hashed before the code they test. `eval/fresh13`: written by a separate AI reviewer with its own answer keys. See `eval/README.md`.
- `history.csv` (past promised vs actual delivery days) and `schedule.csv` are synthetic, built to look like a buyer's order records.
- `eval/compliance_sim`: simulated reader replies written by Claude to test the checking code (clearly marked; not Gemini output).
- Conventions applied are standard Indian tender practice (amounts in words prevail over figures; the unit rate prevails over the extension; a later letter supersedes an earlier one) and SI conversion factors (1 HP = 0.7457 kW).

## License

MIT. See `LICENSE`.

## Limits

- Text-based documents (txt, md, eml, csv, text-layer PDF, docx). Scanned images need OCR first.
- One package and one award per run; no split awards.
- Delivery risk is only as good as the buyer's order history; with few past orders its interval is wide, and it says so.
- Live use is limited by the Gemini free tier, about 20 calls a day.

## Layout

```
procuracast/   ai_reader (Gemini leveling), compliance, risk, suite, level (rules + decision),
               crosscheck (Gemini client + recordings), report/pretty (readable output), schema, server (MCP)
recordings/    real Gemini replies, keyed by model + prompt, replayed with --offline
eval/          test packets with answer keys, scorers, first-run records, fabrication_check.py
tests/         metamorphic, no-leakage, cross-check and specialist tests
demo_agent.py  an MCP client standing in for Amber
```
