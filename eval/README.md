# Evaluation packets

All packets are synthetic. Company names in `dev/` came with the supplied development set. `blind/` and `blind2/` use invented names. No figure refers to a real offer.

- `dev/p1..p8`: supplied development packets; `gold.json` is derived from the original answer keys.
- `blind/b1..b4`: written and hashed (`BLIND.sha256`) before the parser existed. First-run record: `results/blind1-first-run.txt`.
- `blind2/b5..b8`: written and hashed (`BLIND2.sha256`) after blind 1 was fixed and before any blind-2 run. First-run record: `results/blind2-first-run.txt`.

Both blind sets were then used to fix the engine, so they are now regression tests. To measure accuracy honestly, have someone who has not read the code write new packets, each with a `gold.json` in this format, and score them once:

```json
{"winner": "Supplier name", "status": "award",
 "landed": {"Supplier name": 12345000, "Other supplier": 12500000}}
```

For a case that should be clarified, use `"winner": null, "status": "clarify"` and `"decisive": {"supplier": "...", "item": "a word from the item"}`.

```bash
python eval/score.py path/to/new/packets -v
```

- `fresh13/P01..P13`: external set written and hashed by a separate reviewer against v2.0. First-run report (0/13 decisions, no wrong awards): `results/fresh13-external-first-run.md` and the CSVs next to it. Used to fix v2.1; now regression.
