# ProcuraCast v2 fresh-packet test

**The unchanged offline rules reader returned generic review on all 13 packets.** The answer keys called for 11 awards and two specific clarifications. It made zero wrong awards, missed all 11 supported awards, and asked neither decisive question. It returned four exact known landed costs out of 24 and zero exact uncertainty ranges out of three. All CLI runs completed. Three packets produced an extra bid record for a buyer document.

## What ran

The subject was the user-supplied ProcuraCast-v2-bid-leveling.zip (SHA-256 5101ea815355441b8d3846a42e3ac2607f26c25665f676ae5b9accb6ee78d443), using its public CLI with --reader rules --offline. There were no live model calls. As an installation control, the attached release's own eval/score.py reproduced 4/4 decisions and 12/12 costs on its first bundled blind set, which the release identifies as previously used for debugging.

The benchmark author inspected the README, CLI and scoring interface before writing synthetic input and answer keys. Inputs and keys were hashed before any benchmark run. None of the generated documents was byte-identical to a file in the supplied ZIP, and none of the full supplier names appeared in the checked source, documentation or fixtures. Gold files were separate from the packet folders. No application code or test packet was changed after seeing predictions.

There are 12 original scenarios and one counterfactual. They cover INR totals, per-unit and cable length pricing, freight, lateness, partial revisions, two amendments, conditional discounts, email history, USD conversion, missing prices, decisive vs nondecisive scope uncertainty, and conflicting arithmetic. All are compact English plaintext or email packets. Several use the same RFQ wording, so one front-end defect can affect many cases. These are controlled synthetic tests of this build, not an estimate of an industry-wide success rate. OCR, office formats, MCP transport and the optional Gemini dual reader were outside this run.

## Three failures to inspect

- **P03 and P13, schedule sensitivity.** Only the buyer's target changes, from day 30 to day 36. The late charge should flip the award from Opal Fen to Thistle Wharf. V2 missed the quantity and schedule, interpreted the INR 1,350 daily penalty as a possible scope adder, and reported the same two price ranges in both cases.
- **P09, incorrect extension.** The RFQ instructs the buyer to use the unit rate. Seven trays at INR 4,620 cost INR 32,340, although the printed extension says INR 30,340. V2 reported the printed figure, failed to identify the buyer circular as an RFQ, and counted its file as an unpriced bidder. The correct competitor cost was INR 31,500.
- **P07 and P10, clarification quality.** P07 needs confirmation of who pays for rigging; P10 needs a replacement for a withdrawn equipment price. Neither produced a question. Returning review protected against an unsupported award but did not tell the buyer how to resolve it.

## Read the evidence

- packets/ contains exactly what each run received, including neutral filenames and the original line breaks.
- answer-keys/ contains the expected decision, each supplier's cost or interval, calculation rationale and any decisive question. A null upper endpoint means unbounded.
- first-run/ contains the tool's unedited decision.json and buyer-report.md for every packet.
- packages.csv compares expected and actual decisions. bids.csv lists every expected supplier, predicted identity, expected cost, returned point and interval, and exact-match flag.
- pre-run-manifest.json contains the source ZIP and frozen file hashes. Its SHA-256 is c00224ac5e419bf1ecd0b0b99408879479203dddb38a2146d2b8086d56bdca1c2.

An award requires the correct disposition and supplier. Generic review earns no credit on a targeted clarification. For a fixed price, exact means the point and both bounds equal the expected amount. For an uncertainty case, exact means both endpoints match and the point is unset. A unique shared supplier-name token allows case differences and truncated predictions such as Hazel; the original predicted name remains visible. Elapsed time is excluded from scoring.

## Reproduce

Extract this kit and the original model ZIP into separate folders. With the model dependencies installed, open a terminal in the test kit folder. Replace the subject path with the extracted folder containing the v2 procuracast package, and use a new output directory.

~~~powershell
python run.py "C:\path\to\ProcuraCast-v2" replay
python score.py replay replay-scores
~~~

The first command checks the frozen hashes and executes the CLI. The second writes new comparison tables. Treat these packets as regression data once used to improve a build.
