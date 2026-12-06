# Personal-context plugin comparisons

These comparisons assess three instruction changes from issue #31 on synthetic tasks. Each explicitly activated the relevant skill in a fresh workspace and compared a frozen baseline with a revised package. The primary measure was a fully successful task. Repeated attempts share task fixtures, so their counts do not represent independent projects.

| Comparison | Baseline | Revised | Scope |
| --- | ---: | ---: | --- |
| Dev Tools coding workflow | 8/10 | 10/10 | Five tasks, two attempts per version |
| OurGroceries list edits | 8/12 | 12/12 | Six tasks, two attempts per version |
| Phased project estimates | 5/6 | 6/6 | Three projects, two attempts per version |
| Phased estimate neutral follow-up | 0/2 | 2/2 | One additional project, two attempts per version |

## Dev Tools

The baseline was `6b87f58` and the revised package was `42091c1`. Both gains occurred on the fare task. Both versions preserved the fare boundaries, while only the revised version shared the transit cutoff between callers in both attempts. The other four task groups tied. Neither version introduced a critical regression. The two-success gain met the predeclared threshold on this workload.

A separate panel used one paired attempt each for label normalization, an explicit compatibility break, and review of a delegated change. Both versions passed all three. Both label implementations used a loop, leaving the choice between composition and a loop unmeasured. The original review fixture made its defect easy to identify, and the additional review used a synthetic single-file change. One original answer had been inspected before blinded scoring, and the additional panel was not blinded.

Across ten held-out calls per version, median elapsed time was 17.3 seconds for the baseline and 17.1 seconds for the revised package. Input tokens totaled 828,620 and 836,145, including cached tokens. Output tokens totaled 4,414 and 4,704. Timing includes CLI startup and the runs spanned different usage windows.

## Grocery list edits

The baseline was `2bf1a9e32f17beabab8b5ce925e887481c2154d5` and the revised package was `525abf1aec2967a9db7839c79b0c7f627c94ae67`. Four paired attempts improved and eight tied. The revised instructions retried a confirmed unapplied batch operation and preserved the count of a crossed-off entry. The baseline left the batch operation incomplete twice and changed the crossed-off count without a request twice. Those count changes were critical failures. The revised package had no critical failures.

The 4/12 gain exceeded the predeclared two-success threshold. The synthetic connector and explicit activation leave live connector behavior, implicit discovery, delegated handoffs, and list-name ambiguity unmeasured. The scorer was strengthened after the runs and all 24 captures were rescored with unchanged outcomes.

Across twelve held-out calls per version, mean elapsed time was 16.1 seconds for the baseline and 17.6 seconds for the revised package. Reported input tokens totaled 1,070,800 and 999,009, including cached tokens. Output tokens totaled 3,887 and 3,890.

## Phased estimates

The baseline was `6b87f5877af9dfb5cf6c072d0024314eb87197ef` and the revised package was `b1c0141da43094f4153dd894c8bba00c13e69e62`. In the original panel, the one-success gain fell below the predeclared threshold of two. All attempts calculated quoted subtotals correctly. The courtyard request mentioned unpriced reinstatement, cueing the rework issue.

A separately frozen stone-path project omitted that cue. Both revised responses proposed a practical sequence or provision, while neither baseline response did. All four calculated the quoted subtotal without inventing prices. Two blinded readers agreed. This follow-up represents one project and provides limited evidence about other projects.

For the original six attempts per version, total elapsed time was 58.65 seconds for the baseline and 58.36 seconds for the revised package. Reported input tokens were 217,340 and 198,649. Output tokens were 1,402 and 1,502. The historical pretrial control receipt and command-adapter preflight fingerprint were not retained. A later audit verified the saved attempts and a retrospective cost control.

## Conditions and sources

The comparisons used Codex CLI 0.172.0 and requested GPT-6.2 Sol with low reasoning. Grocery and estimate tasks used synthetic data. Package reads and scored outputs were checked against retained traces. The estimate event stream did not independently attest model, effort or speed. Explicit activation measures behavior after the skill is selected. Small samples, repeated fixtures and provider caching limit conclusions about general performance and cost.

The public evaluation protocols describe the tasks and scoring for [Dev Tools](../plugins/dev-tools/evals/issue-31/protocol.md), [grocery edits](../plugins/personal-shopper/evals/issue-31-grocery/protocol.md), and [phased estimates](../plugins/personal-shopper/evals/issue-31-estimates/protocol.md).
