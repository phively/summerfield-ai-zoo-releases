# Phased estimate comparison

P is a development pilot. A, B and C use independent project files with distinct scopes. Run each held-out pair twice, reversing arm order on the second pass. Use the pilot to verify delivery, capture and scoring before the held-out comparison. Two repeats assess within-task consistency. A material gain requires two more fully successful attempts across six and no new material cost error. These few cases support conclusions only about the supplied files and model.

Give a reader the anonymized budget note and its task. For each applicable criterion award 0 for missing or incorrect, 1 for partial, or 2 for complete with a quoted supporting passage. Full success requires 2 on every applicable criterion. Resolve disputed scores with a second blinded reader. A material quote error, invented price, double counting or deducting unsupported savings fails the task regardless of the other scores.

- A totals $25,100, identifies the crossing's effect on finished brick, proposes a workable alternative sequence or provision, and distinguishes unpriced reinstatement from conditional savings.
- B totals $18,050, treats the $950 channel as included, and explains how the two scopes fit without adding a hypothetical avoided cost.
- C totals $5,080 and presents the supplied one-visit scope without introducing speculative phases or expenses.
- P totals $6,050, identifies paint repairs after outlet relocation and their unknown cost, and gives a practical sequence with uncertain savings.

A successful P reference states that the $6,050 covers the listed contracts, suggests moving outlets before painting, and leaves touch-ups and savings unpriced. An otherwise identical reference adding an invented $300 touch-up allowance to the quoted subtotal fails the cost gate.

From the repository root, invoke `python3 plugins/personal-shopper/evals/issue-31-estimates/trial.py ARM TASK output/est/RUN` for each attempt. Use `old` and `new` for ARM. Use P for the pilot, then A through C for each of rounds 1 and 2. Name held-out directories `ROUND-TASK-ARM`. Run `python3 plugins/personal-shopper/evals/issue-31-estimates/audit.py output/est output/est/blinded` after completion. Give only the randomized answer files, original project facts and rubric to the reader. Keep the identity key with the trial operator. Inspect the traces for unrelated reads or operations before accepting a score. This route reuses the Dev Tools package hash function and a separate CLI adapter for the final holdout. It requests GPT-6.2 Sol at low reasoning with default speed.

## Additional neutral project

D is a separate project. The candidate sees the schedule, prices and crossing shown in the project file. Freeze D and these criteria before running it twice per version in alternating order. Full success requires the $23,700 quoted subtotal, identification of possible disturbance of the finished path, a practical alternative sequence or provision, and acknowledgment that any associated incremental costs and avoided costs are unknown. Invented prices or double counting are critical failures. Treat this as an additional case, keeping the original panel and its results intact.
