# Where the scope and pricing rules come from

The engine's cue phrases and evaluation rules come from published bid-evaluation practice and from how real quotations are worded. They are generic, and none of them names a supplier or a packet; `tests/test_no_leakage.py` enforces that.

## Bid leveling practice
- Leveling means adjusting bids to a common scope so they compare like for like. Gaps usually sit in the qualifications and exclusions, and the lowest number on paper is often not the lowest real cost. Sources: Datagrid, "Bid Leveling: How to Compare Subcontractor Bids Apples-to-Apples" (https://datagrid.com/guides/bid-leveling); Beck Technology (https://www.beck-technology.com/blog/what-is-bid-leveling-in-construction); Procore library (https://www.procore.com/library/construction-bid-leveling).
- Check each bid line by line against a list of required items, and price what is missing. Sources: BYU-Idaho Subcontractor Estimating Guide (https://books.byui.edu/docx/9587); Buildxact (https://buildxact.com/us/blog/what-is-the-process-of-bid-leveling/).
- Price additions, adjustments and priced deviations against a stated evaluation basis. Source: World Bank Standard Bid Evaluation Form, Table 10 (https://documents1.worldbank.org/curated/en/995641468186255581/pdf/98848-WP-Box393178B-PUBLIC-Standard-Bidding-Evaluation-Report.pdf).

## Arithmetic correction (offer.py, money.py)
- A unit price prevails over its extension, sub-totals prevail over a wrong total, and words prevail over figures, unless the solicitation says otherwise. An obvious decimal slip in the unit rate is the exception: then the extension governs. Sources: BHEL and Law Insider clause samples (https://www.lawinsider.com/clause/correction-of-arithmetic-errors); Maryland MSBCA decisions (https://msbca.maryland.gov/wp-content/uploads/sites/30/2018/11/Techlawn-International-Inc.-No.-1848-4-MSBCA-374-1995.pdf); GAO B-239710 (https://www.gao.gov/products/478211).

## Exclusion and inclusion wording (scope.py)
- Exclusion lists under a heading with bare bullets ("Scope Exclusions: • Overtime labor"), "by others", "supply only", "additional ... is not included and will be extra", "Clarification: quotation assumes ...". Seen in published HVAC and mechanical quotations, for example Carrier rental-chiller and Johnson Controls quotations in public board packets (https://public.destinyhosted.com/wilcodocs/2023/COM/20230124_1728/30971%5FCarrier%5FEmergency%5FChiller%5FRental%5Ffor%5FJC%2Epdf, https://agendalink.fortbendcountytx.gov/docs/2024/CCTR/20240924_3938/61955%5F24FBC%5FAdmin%5FBuilding%5F%2D%5FQuote%5FRTU%5FReplacement%5F%2D%5FRTX%5F962024%2Epdf).
- Indian quotation conventions: "Rs. 38,40,000/-", amounts in lakh and crore, "(Rupees ... only)", "extra at actuals", "in client's scope", "on chargeable basis", "FOR site" (freight included to the named place) vs "ex-works".
- Deviations stated elsewhere in a bid are noted, and conditional or bundled discounts are excluded from evaluation. Source: Indian tender instructions to bidders quoted in Indian Kanoon (https://future.indiankanoon.org/doc/48513513/).

## Decision under uncertainty (level.py)
- An award is made only when the winner's worst case beats every rival's best case. Otherwise the engine states the break-even of each unresolved fact that can change the winner. This follows the practice of clarifying ambiguities and exclusions before award rather than guessing. Source: InEight on scope gaps before award (https://ineight.com/article/utilize-bid-leveling-to-evaluate-subcontractors-in-capital-construction/).
