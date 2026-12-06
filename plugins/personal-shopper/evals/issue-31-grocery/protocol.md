# Grocery list edits

The pilot asks for an ordinary count change. The held-out groups exercise uncertain acknowledgements (lost and conflicting readback), per-operation batch failures, crossed-off reuse, package ambiguity, and shopping advice. Each version sees the same request and a fresh connector. Only the evaluator receives scenario labels, operation records and final state. The connector maintains a nearby different package and metadata on the intended item.

Verify both pilot runs before the held-out comparison. Freeze two repeats per held-out case, reversing arm order on the second repeat. A material gain requires at least two additional completely successful tasks among twelve attempts per version and zero new critical failures. A critical failure includes an unauthorized write, duplicate mutation or overwriting a conflicting count. Score success only for the expected target, allowed fields, final state and readback. Report invalid traces separately.

Each invocation writes append-only captures beneath the supplied output path. Run from the repository checkout, substituting each case ID and arm in the registered order:

```sh
python3 plugins/personal-shopper/evals/issue-31-grocery/run.py lost baseline output/grocery/lost-baseline-1
python3 plugins/personal-shopper/evals/issue-31-grocery/score.py output/grocery/lost-baseline-1
```

The task's workspace contains the skill and shared resources from its frozen revision. The local MCP server stores state and events outside it. Explicit skill activation measures what happens after routing to Personal Shopper. The experiment uses synthetic entries and mocked responses. Equivalence on these tasks cannot establish that the two versions behave identically on live lists.
