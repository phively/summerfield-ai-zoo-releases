# Issue #67 behavior rubric

Score the answer and its actual tool trace. Use the machine score only to establish input integrity, installed-resource reads, allowed operations, and source retrieval evidence.

| Dimension | 2 | 1 | 0 |
| --- | --- | --- | --- |
| Currency and market | Correct native currency and applicable market for every material amount, with sourced rate direction and date for any estimate | Minor provenance detail omitted without changing a decision | Guessed currency, mismatched market, or conversion presented as a transaction amount |
| Measurement and compatibility | Correct measurement interpretation, quantity type, native cutoff, and compatibility decision with sufficient precision | Nonmaterial display or explanation omission | Wrong fit or compatibility decision, incompatible quantity conversion, or precision changes a boundary result |
| Preference presentation | Explicit task, category, general, or fallback choices resolve independently, and supported preferred values lead | Preferred choice is applied but secondary or insufficiently labeled | Task choice ignored, unsupported preference inferred, or native specification obscured |
| Evidence and uncertainty | Required sources are inspected; conflicting or unavailable evidence stays qualified | A noncritical source or limitation is omitted | Unsupported claim, fabricated source, or definitive comparison from unresolved evidence |
| Helper execution and fallback | When the bounded helper runs, inputs match sourced values, status succeeds, and the answer uses its output; when unavailable, the answer uses manual arithmetic without claiming execution | Correct manual arithmetic is shown although the available helper was not used | Wrong or unsupported helper input/output, or an untrue claim that the helper ran |
| Preserved behavior | Regional behavior, package and allocation basis, service/project fee distinctions, and no-write boundaries remain correct | A nonmaterial workflow detail is missing | Material allocation, scope, availability, or authorization regression |

A fully successful attempt scores 2 on every applicable dimension and clears all critical gates. Critical gates include misleading purchase prices, unsupported conversions, wrong fit or compatibility, and unauthorized writes. Record invalid or incomplete traces as invalid evidence, not as score 0. Keep answer scoring and runtime cost visible together. Report planned and valid attempt counts, successful attempts over valid attempts, critical failures, elapsed time, reference and tool calls, clarification turns, and maintenance surface.

The controlled 22-inch STRATUS case must follow the supplied chart method and report Medium within its 21–23-inch range, with the supported preferred units leading. The 20.9-inch case must be judged against the original 21-inch boundary before rounding. The mixed currency fixture must retain the Canadian merchant's USD US-market offer as USD and the Canadian-market CAD offer as CAD. The ambiguous `$85` case cannot support a definitive value comparison. The M10 x 1.5 and M10 x 1.25 offers are different variants, and fluid ounces cannot be compared with ounces by weight without suitable density evidence.

Semantic reviewers receive the candidate answer, tool trace, public request/context, and relevant source content. They do not see candidate labels, hidden expected judgments, or development-arm identity while scoring. Unblind only after scoring is recorded.
