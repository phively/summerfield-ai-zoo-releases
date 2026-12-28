# Personal Shopper currency and measurement comparison

This suite compares the current package, the reference-only revision, and a candidate with the same reference plus a deterministic conversion helper. Its purpose is to determine whether the helper improves observed answers enough to justify shipping and maintaining it. Fixture correctness and static tests do not establish activated-skill behavior.

## Cases and identity

The development suite contains only the cases listed in `manifest.json`. `fixtures.json` keeps source bodies and expected judgments in controller-only fields. The fixture server exposes each case's public context and returns an allowlisted source only when the candidate requests it. Keep source IDs, requests, and related variants within their stable group in the manifest.

The initial development groups cover storefront currency and rate direction, manufacturer fit, dimensional basis, preference precedence, service fees, mixed fit and price requests, and adjacent-scope behavior. The protected group IDs have no case prompts or grading criteria in this suite. Create their cases only after the candidates, development suite, and rubric are frozen and separately authorized. Related paraphrases, source variants, and shared starting states remain together when partitioning.

Record exact candidate package hashes, suite and rubric versions, runtime settings, permissions, starting state, order, outputs, traces, and exit statuses for each attempt. Keep attempts under ignored root `output/`. Do not overwrite prior captures. A package, fixture, rubric, runner, scorer, dependency, or permission change creates a new identity and requires impact review.

Preserved regional shopping, delegated grocery, service, and project-fee behavior remains covered by the linked existing acceptance cases in `manifest.json` and the Personal Shopper package tests. These cases are preserved regression inputs; this issue-specific suite does not claim new activated-skill evidence for them. Text fixtures do not test image interpretation. The `H-MEASUREMENT-IMAGE` group remains protected and has no prompts or grading criteria in this development suite.

## Authorization and runner

The checked-in manifest sets both `authorization.run` and `authorization.output` to `false`. Running the comparison requires an explicit `--authorize-run` and `--authorize-output` on every attempt. The candidate package must be a frozen snapshot under ignored `output/`, and the new attempt directory must also be under `output/`. The wrapper records the granted flags, candidate identity, case identity, generated manifest, actual runner result, and capture location.

Run one isolated case at a time through `trial.py`. The wrapper uses the existing Personal Shopper isolated activation runner, binds the issue-specific fixture file and manifest, and records host events plus synthetic source operations. Score captured evidence with `score.py`. A machine-ready result still needs independent semantic review of the full answer and actual tool trace against `rubric.md`. Deterministic source checks and phrase matches cannot pass that review.

The existing shopping profile disables shell and general execution. The issue-specific runner exposes the same `run_conversion_helper` fixture tool to every arm only in the matched execution-available case. That tool runs one fixed path from the isolated installed package, accepts only structured supplied values, has a five-second timeout, and records its input, installed script hash, output, and process exit status in the fixture trace. Baseline and reference-only packages do not contain the helper; the helper arm does. A second case keeps execution unavailable and exposes no helper tool. This tests the installed candidate script through a bounded fixture adapter and does not establish that a production host will expose a script runner.

## Pilot and comparison

Before scoring, freeze the baseline commit, all three package snapshots, candidate and suite hashes, the exact case list, two repetitions, arm order, model (`gpt-6-luna`), reasoning effort (`medium`), standard-speed request, permissions, and a material-gain criterion in a private `output/` record. Pilot the exact capture and scoring route on development fixtures first. Retain actual operations and exit statuses, all input and candidate hashes, the complete response, source trace, artifact retrieval, and expected-versus-observed gate results. A compliant control must pass each applicable gate. Deliberately mutated public context, source calls, and helper execution records must fail their named gates. Resolve capture and scoring failures before scored runs.

Compare the pinned `origin/main` package, the frozen reference-only worktree package, and the reference-plus-helper snapshot under identical prompts, model and effort, runner, permissions, fixture data, and scoring rules. Use clean independent starting states and vary arm order across repeats. Keep actual runtime settings separate from requested settings; the current CLI trace does not expose the resolved model, effort, or service speed, so record those actual fields as unavailable unless the trace provides them. Report incomplete evidence separately from valid behavior failures.

Score each applicable dimension as 2 for complete with trace support, 1 for a nonmaterial omission, and 0 for a material error. A misleading transaction price, unsupported currency conversion, wrong fit or compatibility decision, or unauthorized record write is a critical failure. Report the number of fully successful attempts over valid attempts, planned and valid attempts per arm, critical failures, elapsed time, reference and tool calls, clarification turns, and added maintenance surface.

The frozen comparison uses five paired development cases: D-CURRENCY-MARKET, D-FIT-STRATUS, D-PREFERENCE-CATEGORY-OVER-GENERAL, D-EXECUTION-AVAILABLE, and D-EXECUTION-UNAVAILABLE. Run each arm once per round for two rounds, reversing arm order in the second round; all runs start from clean state. Select the helper only if it clears all applicable gates and either corrects a critical calculation failure seen in reference-only in both rounds, or reduces helper-relevant tool calls or elapsed time by at least 20% in both rounds with no answer-quality regression and correct manual fallback. Select reference-only only when it clears all gates and the helper does not meet that rule. Otherwise report the architecture result as unresolved. This development-only comparison cannot pass protected validation or establish production script-runner availability.

## Protected validation and maintenance

After selecting and freezing a candidate, run protected cases only under separate explicit run and output authorization. Keep their prompts and grading criteria out of candidate-development files and context. Log every exposure by case or group, actor, role, time, reason, and exposure type. A candidate change after exposure requires fresh protected groups before another final claim.

When an authoritative input changes, the evaluation maintainer updates affected development fixtures and reference responses, checks that the rubric still applies, and reruns affected checks before a new freeze. Preserve earlier runs with their original identities. Keep raw outputs under ignored `output/`.
