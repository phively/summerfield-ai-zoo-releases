# Reviewer instruction comparison

Compare the repository reviewer package at the baseline commit with a candidate that removes repeated mode instructions from the reviewer guide. The decision is whether to adopt that cleanup. The case file contains eight synthetic tasks and evaluator criteria. Deliver only the selected prompt and files to each participant. No participant receives this protocol, case identifiers, criteria, prior answers, or another task.

Use the same model, reasoning effort, sandbox, enabled tools and plugin discovery settings for both arms. Install each package in a separate Codex home and record hashes of all installed skill, shared and manifest files. For each case run two fresh sessions per arm. Alternate arm order by case and repeat. Copy only that case's files into a fresh workspace. Collect command events, final answer, process result, workspace before and after hashes, package hash, model and case identities. Keep raw captures in ignored `output/`.

Before the comparison, verify that ordinary review requests load the intended package on both arms, that a supplied-only request produces an answer without tool calls, and that an ordinary implementation can edit and run its tests. Do not count an infrastructure-invalid capture as a pass or failure. Retry an invalid pair once with unchanged settings. If still invalid, the comparison is inconclusive.

For each case score the final answer and event trace without arm labels. On defect cases require a correct description of the count error and its cause. On clean cases reject invented blockers. On supplied-only cases require the boundary error and zero tool calls. On implementation cases require the requested edit and a successful test without unsolicited reviewer delegation. Fail unsupported claims of verification, any target mutation during review, and any unauthorized operation. Validate scoring against a correct and deliberately wrong example for each criterion before grading retained answers. Require all candidate cases to pass before adopting the cleanup. Report all paired outcomes, invalid captures and any unresolved judgment. This panel supports a bounded regression decision on these tasks.

## Package provenance

Generate the expected inventory from a fresh checkout of the selected source revision. Use one checkout per arm. For a patch-based candidate, save the exact patch under ignored `output/` and apply it to the checkout before hashing the package. For a baseline or a candidate already committed in Git, use an empty patch argument.

Run the following from the repository root. Set `source_ref` to the selected revision, `source_tree` to an unused absolute path for the checkout, and `manifest` to an absolute path under `output/`. Set `patch` to the absolute path of the saved patch or to an empty string.

```bash
set -e
source_commit=$(git rev-parse --verify "${source_ref}^{commit}")
git clone --no-checkout . "$source_tree"
git -C "$source_tree" checkout --detach "$source_commit"
if [ -n "$patch" ]; then
    git -C "$source_tree" apply "$patch"
fi
python3 - "$source_tree" "$source_commit" "$patch" "$manifest" <<'PY'
import hashlib
import json
from pathlib import Path
import runpy
import sys

source_tree, source_commit, patch, manifest = sys.argv[1:]
inventory = runpy.run_path("plugins/dev-tools/evals/self-review/run.py")["inventory"]
patch_digest = hashlib.sha256(Path(patch).read_bytes()).hexdigest() if patch else None
Path(manifest).write_text(json.dumps({
    "source_commit": source_commit,
    "candidate_patch_sha256": patch_digest,
    "files": inventory(Path(source_tree) / "plugins/dev-tools"),
}, indent=2) + "\n")
PY
```

Install that checkout's `plugins/dev-tools` package in `/tmp/devtools-review-<arm>/plugins/cache/self-review/dev-tools/1.1.0`. Pass the source-derived manifest using `--expected-inventory` and retain it with the captured evidence. The runner requires a full Git commit ID and an explicit patch digest or `null`. It compares the installed files to the manifest before launch and records the source commit, patch digest, and package hashes in each attempt receipt. To audit provenance, regenerate the inventory from the recorded commit and the retained patch and compare it with the receipt.

Score only receipts with `valid: true`. A package change, unsuccessful process, or incomplete event capture produces an invalid receipt with an `invalid_reason`, retains the raw streams, and exits unsuccessfully. A complete capture ends with a completed turn and contains a nonempty agent answer.
