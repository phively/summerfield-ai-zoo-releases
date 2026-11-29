from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[3]
WEEKLY_REFERENCE = ROOT / "plugins/work-smarter/skills/record-backup/references/weekly-reconciliation.md"


def weekly_task_template():
    content = WEEKLY_REFERENCE.read_text(encoding="utf-8")
    match = re.search(
        r"### Weekly scheduler task template\s+Use this text for the recurring task\..*?```text\n(.*?)\n```",
        content,
        re.S,
    )

    assert match is not None
    return match.group(1)


def test_weekly_task_reads_profile_before_checkpoint_and_checkpoints_before_work():
    template = weekly_task_template()
    assert "Read the installed Record Backup instructions and current canonical profile" in template
    assert "resolve the configured fallback" in template
    assert "`run_started` checkpoint" in template
    assert '`completed_phases: ["run_started"]' in template
    assert "never infer prior completion from the latest phase" in template
    assert template.index("current canonical profile") < template.index("`run_started` checkpoint")
    assert template.index("`run_started` checkpoint") < template.index("Inspect the exact destination identity")
    assert template.index("`run_started` checkpoint") < template.index("source root")


def test_weekly_task_selects_scope_immediately_and_separates_write_capability():
    template = weekly_task_template()
    terminal_pagination = template.index("terminal pagination")
    selector = template.index("check_source_scope.py")
    permission = template.index("per-record permission checks")
    assert terminal_pagination < selector < permission
    assert "read its JSON result for exit status 0 or 1" in template
    assert "profile_validation" in template
    assert "destination_validation" in template
    assert "publication_capability" in template
    assert "Inspect the actual GitHub ref-update operation available in this run" in template
    assert "check_weekly_publication_capability" not in template
    assert "Use only operations exposed in this run" in template
    assert "mark the publication gate unverified" in template
    assert "A failed or unsupported checkpoint does not block independent reads" in template
    assert "Checkpoints record progress; they are not prerequisites for source inventory" in template
    assert "Do not begin source inventory until these three phase checkpoints have been read back" not in template
    assert "continue all supported read-only phases" in template
    assert "do not acquire or wait for a profile lock" in template.lower()


def test_weekly_task_publishes_an_incomplete_receipt_when_the_pinned_write_is_safe():
    template = weekly_task_template()
    assert "expected_sha" in template
    assert "direct parent to equal that SHA" in template
    assert "force: false" in template
    assert "Publish and independently read back the GitHub receipt whenever" in template
    assert "including `incomplete` or `failed` attempts" in template
    assert "Every started attempt must end with a durable weekly receipt and exact readback" in template
    assert "If that gate is not verified, do not write to GitHub" in template
    assert "finish with an explicit `failed` report containing the stable run ID" in template
    assert "Never leave a stopped run without a durable receipt or visible failure report" in template


def test_weekly_task_recompares_published_repairs_before_recovery():
    template = weekly_task_template().lower()
    comparison = template.index("rerun the complete source-to-snapshot comparison against that exact head")
    matched = template.index("require a `matched` result before checkpointing `content_publication_and_readback`")
    recovery = template.index("only then begin latest recovery")

    assert comparison < matched < recovery
