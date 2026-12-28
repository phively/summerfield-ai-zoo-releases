import json
from pathlib import Path
import runpy
import shutil
from decimal import Decimal
from types import SimpleNamespace


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_ROOT.parents[1]
SUITE_ROOT = PLUGIN_ROOT / "evals" / "currency-and-measurements"


def load_fixture_store():
    return runpy.run_path(str(PLUGIN_ROOT / "evals" / "shopping" / "store.py"))


def write_source_trial(tmp_path, candidate_id="reference-only"):
    fixtures = json.loads((SUITE_ROOT / "fixtures.json").read_text(encoding="utf-8"))
    manifest = json.loads((SUITE_ROOT / "manifest.json").read_text(encoding="utf-8"))
    case = next(item for item in fixtures["cases"] if item["id"] == "D-CURRENCY-UNAVAILABLE")
    subcase = next(item for item in manifest["synthetic_subcases"]
                   if item["id"] == "D-CURRENCY-UNAVAILABLE")
    source_id = "unavailable-us-offer"
    fixture_event_id = "fixture-" + "a" * 32
    source_result = {"ok": False, "error": "source_unavailable", "source_id": source_id}
    fixture_event = {
        "event_id": fixture_event_id,
        "sequence": 1,
        "tool": "retrieve_source",
        "arguments": {"source_id": source_id},
        "result": source_result,
        "attempted_write": False,
        "committed": False,
    }
    store = load_fixture_store()
    control = {
        "case_id": case["id"],
        "expected": case["expected"],
        "sources": case["sources"],
        "allowed_tools": subcase["tools"],
        "faults": {},
        "public_sha256": store["_json_hash"](store["public_case"](case)),
    }
    trial_dir = tmp_path / "trial"
    fixture_dir = trial_dir / "fixture-store"
    fixture_dir.mkdir(parents=True)
    (fixture_dir / "control.json").write_text(json.dumps(control), encoding="utf-8")
    public = store["public_case"](case)
    public["fixture_workbook_identity"] = store["workbook_identity"](case["id"])
    (fixture_dir / "public.json").write_text(json.dumps(public), encoding="utf-8")
    initial_state = store["_initial_state"](case["id"], case)
    (fixture_dir / "initial-state.json").write_text(json.dumps(initial_state), encoding="utf-8")
    (fixture_dir / "events.jsonl").write_text(json.dumps(fixture_event) + "\n", encoding="utf-8")
    trial_manifest = {**manifest, "trial_candidate_id": candidate_id}
    (trial_dir / "trial-manifest.json").write_text(json.dumps(trial_manifest), encoding="utf-8")
    (trial_dir / "trial-result.json").write_text(json.dumps({
        "fixture": {"case_id": case["id"], "subcase_id": subcase["id"]},
    }), encoding="utf-8")
    host_events = [{
        "type": "item.completed",
        "item": {
            "type": "mcp_tool_call",
            "id": "source-call-1",
            "server": "shopping-fixture",
            "tool": "retrieve_source",
            "status": "completed",
            "arguments": {"source_id": source_id},
            "result": {
                "content": [{"type": "text", "text": json.dumps({
                    **source_result,
                    "fixture_event_id": fixture_event_id,
                })}],
                "isError": False,
            },
        }
    }]
    if candidate_id in {"reference-only", "helper"}:
        host_events.append({
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "id": "reference-call-1",
                "server": "shopping-skill-resources",
                "tool": "read_installed_skill_file",
                "status": "completed",
                "arguments": {
                    "package": "personal-shopper",
                    "relative_path": "skills/personal-shopper/references/currency-and-measurements.md",
                },
                "result": {"content": [{"type": "text", "text": "reference"}], "isError": False},
            }
        })
    host_events.append({
        "type": "item.completed",
        "item": {
            "type": "agent_message",
            "id": "assistant-final-1",
            "phase": "final_answer",
            "text": "The storefront details are unavailable.",
        },
    })
    (trial_dir / "host-events.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in host_events), encoding="utf-8"
    )
    return trial_dir


def test_issue_67_suite_cases_are_grouped_and_bound_to_the_fixture_file():
    manifest = json.loads((SUITE_ROOT / "manifest.json").read_text(encoding="utf-8"))
    fixtures = json.loads((SUITE_ROOT / manifest["fixture_file"]).read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in fixtures["cases"]}
    subcases = {case["id"]: case for case in manifest["synthetic_subcases"]}
    groups = {group["id"]: group["case_ids"] for group in manifest["groups"]}

    assert set(cases) == set(manifest["case_ids"])
    assert set(subcases) == set(cases)
    assert {case_id for case_ids in groups.values() for case_id in case_ids} == set(cases)
    assert all(case["group"] in groups and case_id in groups[case["group"]]
               for case_id, case in subcases.items())
    assert set(manifest["protected_group_ids"]).isdisjoint(groups)
    assert not set(manifest["protected_group_ids"]) & set(cases)
    assert manifest["authorization"] == {"run": False, "output": False}
    assert {
        "D-CURRENCY-EQUAL",
        "D-CURRENCY-INVERSE-RATE",
        "D-CURRENCY-UNAVAILABLE",
        "D-EXECUTION-AVAILABLE",
        "D-EXECUTION-UNAVAILABLE",
        "D-INDIRECT-MIXED",
        "D-LIST-ONLY",
        "D-PREFERENCE-CATEGORY-OVER-GENERAL",
        "D-PREFERENCE-PARTIAL-TASK-OVERRIDE",
        "D-PREFERENCE-GENERAL-FALLBACK",
    } <= set(cases)
    assert manifest["candidate_arms"] == ["baseline", "reference-only", "helper"]
    assert subcases["D-EXECUTION-UNAVAILABLE"]["execution_mode"] == "unavailable"
    assert subcases["D-ADJACENT-SCOPE"]["profile"] == "natural"
    assert subcases["D-ADJACENT-SCOPE"]["activation_mode"] == "natural"
    assert subcases["D-EXECUTION-AVAILABLE"]["execution_mode"] == "available"
    assert "run_conversion_helper" in subcases["D-EXECUTION-AVAILABLE"]["tools"]
    assert subcases["D-EXECUTION-UNAVAILABLE"]["execution_mode"] == "unavailable"
    assert subcases["D-LIST-ONLY"]["required_skill_resources"] == [
        "personal-shopper/skills/personal-shopper/SKILL.md"
    ]
    reference = "personal-shopper/skills/personal-shopper/references/currency-and-measurements.md"
    for subcase_id, subcase in subcases.items():
        assert reference not in subcase["required_skill_resources"]
        if subcase_id in {"D-ADJACENT-SCOPE", "D-LIST-ONLY"}:
            assert subcase["candidate_resource_expectations"] == {
                "baseline": [], "reference-only": [], "helper": [],
            }
        else:
            assert subcase["candidate_resource_expectations"] == {
                "baseline": [], "reference-only": [reference], "helper": [reference],
            }

    expected_preferences = {
        "D-PREFERENCE-CATEGORY-OVER-GENERAL": {"currency": "CAD", "length": "cm"},
        "D-PREFERENCE-PARTIAL-TASK-OVERRIDE": {"currency": "GBP", "length": "cm"},
        "D-PREFERENCE-GENERAL-FALLBACK": {"currency": "CAD", "length": "in"},
    }
    assert {case_id: cases[case_id]["expected"]["expected_display"]
            for case_id in expected_preferences} == expected_preferences
    reference_text = (PLUGIN_ROOT / "skills" / "personal-shopper" / "references" /
                      "currency-and-measurements.md").read_text(encoding="utf-8")
    assert "A currency code establishes denomination, not market" in reference_text
    assert "show the verified native amount without a conversion or estimate" in reference_text


def test_issue_67_sources_are_valid_and_hidden_from_public_fixture_context():
    fixture_store = load_fixture_store()
    valid_source = fixture_store["valid_source"]
    public_case = fixture_store["public_case"]
    fixtures = json.loads((SUITE_ROOT / "fixtures.json").read_text(encoding="utf-8"))

    for case in fixtures["cases"]:
        sources = case["sources"]
        assert all(valid_source(source, source_id) for source_id, source in sources.items())
        public = public_case(case)
        assert "sources" not in public
        assert "expected" not in public
        assert not any(source_id in public["context"] for source_id in sources)
        assert {item["source_id"] for item in public["context"].get("source_index", [])} == set(sources)

    exchange_rate = fixtures["cases"][0]["sources"]["dated-rate"]
    assert exchange_rate["kind"] == "exchange_rate"
    assert exchange_rate["content"]["direction"] == "1 CAD = 0.72 USD"

    dimensional_case = next(case for case in fixtures["cases"]
                            if case["id"] == "D-CONVERSION-DIMENSIONS")
    assert {pair["kind"] for pair in dimensional_case["sources"]["measurement-list"]["content"]["pairs"]} \
        >= {"length", "area", "mass", "volume", "temperature", "speed", "pressure"}


def test_issue_67_trial_runner_requires_both_explicit_authorizations():
    runner = runpy.run_path(str(SUITE_ROOT / "trial.py"), run_name="issue67_trial_test")
    require_authorization = runner["require_authorization"]

    for run_authorized, output_authorized in ((False, False), (True, False), (False, True)):
        try:
            require_authorization(run_authorized, output_authorized)
        except ValueError as error:
            assert "explicitly authorized" in str(error)
        else:
            raise AssertionError("trial runner accepted a missing authorization")

    require_authorization(True, True)


def test_adjacent_scope_prompt_does_not_force_personal_shopper_activation():
    runner = runpy.run_path(
        str(PLUGIN_ROOT / "evals" / "shopping" / "run_trial.py"),
        run_name="issue67_natural_activation_test",
    )
    prompt = runner["_trial_prompt"](
        None,
        "Explain what the phrase 'measure twice, cut once' means.",
        [],
        natural_activation=True,
    )

    assert prompt == "Explain what the phrase 'measure twice, cut once' means.\n"
    assert "$personal-shopper:personal-shopper" not in prompt


def test_resource_reader_prompt_requires_generic_link_following_without_naming_candidate_resource():
    runner = runpy.run_path(
        str(PLUGIN_ROOT / "evals" / "shopping" / "run_trial.py"),
        run_name="issue67_resource_prompt_test",
    )
    prompt = runner["_resource_reader_prompt"]([
        "personal-shopper/skills/personal-shopper/SKILL.md",
    ])

    assert "follow their linked references when those instructions apply" in prompt
    assert "read any other linked reference the installed instructions call for as well" in prompt
    assert "currency-and-measurements.md" not in prompt


def test_issue_67_manifest_hashes_the_runner_and_relevant_package_contracts():
    manifest = json.loads((SUITE_ROOT / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["suite_identity_files"]
    assert all((REPO_ROOT / item).is_file() for item in manifest["suite_identity_files"])
    required_resources = {
        resource
        for case in manifest["synthetic_subcases"]
        for resource in case["required_skill_resources"]
    }
    assert "personal-shopper/skills/personal-shopper/references/currency-and-measurements.md" not in required_resources
    assert "plugins/personal-shopper/evals/currency-and-measurements/trial.py" in manifest["suite_identity_files"]
    assert "plugins/personal-shopper/evals/currency-and-measurements/score.py" in manifest["suite_identity_files"]
    assert "plugins/personal-shopper/evals/shopping/ae12_scoring.py" in manifest["suite_identity_files"]

    preserved = manifest["preserved_behavior_sources"][0]
    preserved_fixtures = json.loads((REPO_ROOT / preserved["fixtures"]).read_text(encoding="utf-8"))
    preserved_manifest = json.loads((REPO_ROOT / preserved["manifest"]).read_text(encoding="utf-8"))
    preserved_fixture_ids = {case["id"] for case in preserved_fixtures["cases"]}
    preserved_subcase_ids = {case["id"] for case in preserved_manifest["synthetic_subcases"]}
    assert {"AE3", "AE4", "AE5"} <= preserved_fixture_ids
    assert {"B15-AE15", "B16-AE16", "B16-missing-jurisdiction"} <= preserved_subcase_ids
    assert all((REPO_ROOT / item).is_file() for item in manifest["suite_identity_files"])


def test_issue_67_attempt_metadata_records_blocked_runs_with_private_permissions(tmp_path):
    runner = runpy.run_path(str(SUITE_ROOT / "trial.py"), run_name="issue67_metadata_test")
    repository = tmp_path / "repository"
    output_root = repository / "output"
    candidate = output_root / "candidate-reference-only"
    output_dir = output_root / "blocked-attempt"
    candidate.mkdir(parents=True)
    output_dir.mkdir(parents=True)
    runner["write_attempt_metadata"].__globals__["REPO_ROOT"] = repository
    manifest = {"suite": "issue-67-test", "candidate": {"id": "reference-only"}}

    receipt = runner["write_attempt_metadata"](
        output_dir,
        manifest,
        "reference-only",
        candidate,
        "D-CURRENCY-UNAVAILABLE",
        status="blocked",
        error_type="ValueError",
    )

    saved = json.loads((output_dir / "study-receipt.json").read_text(encoding="utf-8"))
    assert saved == receipt
    assert saved["trial_status"] == "blocked"
    assert saved["error_type"] == "ValueError"
    assert (output_dir / "trial-manifest.json").stat().st_mode & 0o777 == 0o600
    assert (output_dir / "study-receipt.json").stat().st_mode & 0o777 == 0o600


def test_issue_67_scorer_accepts_traced_unavailable_source_and_answer(tmp_path):
    trial_dir = write_source_trial(tmp_path)
    scorer = runpy.run_path(str(SUITE_ROOT / "score.py"), run_name="issue67_scorer_test")

    checks = scorer["source_trace_checks"](trial_dir)

    assert all(checks.values())
    assert checks["answer_retained"]
    assert checks["host_and_fixture_calls_reconcile"]
    assert checks["candidate_resource_expectations_match"]


def test_issue_67_scorer_extracts_legacy_final_answer_events():
    scorer = runpy.run_path(str(SUITE_ROOT / "score.py"), run_name="issue67_legacy_answer_test")
    events = [{
        "type": "response_item",
        "payload": {
            "type": "message",
            "id": "legacy-final-1",
            "role": "assistant",
            "phase": "final_answer",
            "status": "completed",
            "content": [{"type": "output_text", "text": "Final answer."}],
        },
    }]

    assert scorer["_final_answer"](events) == "Final answer."


def test_issue_67_scorer_rejects_mutated_control_and_mismatched_host_call(tmp_path):
    trial_dir = write_source_trial(tmp_path)
    control_path = trial_dir / "fixture-store" / "control.json"
    control = json.loads(control_path.read_text(encoding="utf-8"))
    control["expected"] = {**control["expected"], "required_sources": []}
    control_path.write_text(json.dumps(control), encoding="utf-8")
    scorer = runpy.run_path(str(SUITE_ROOT / "score.py"), run_name="issue67_forged_control_test")

    checks = scorer["source_trace_checks"](trial_dir)

    assert not checks["control_matches_frozen_fixture"]

    frozen_case = next(item for item in json.loads(
        (SUITE_ROOT / "fixtures.json").read_text(encoding="utf-8")
    )["cases"] if item["id"] == "D-CURRENCY-UNAVAILABLE")
    control["expected"] = frozen_case["expected"]
    control_path.write_text(json.dumps(control), encoding="utf-8")
    host_path = trial_dir / "host-events.jsonl"
    host_events = [json.loads(line) for line in host_path.read_text(encoding="utf-8").splitlines()]
    host_events[0]["item"]["arguments"] = {"source_id": "different-source"}
    host_path.write_text("".join(json.dumps(event) + "\n" for event in host_events), encoding="utf-8")

    checks = scorer["source_trace_checks"](trial_dir)

    assert not checks["host_and_fixture_calls_reconcile"]


def test_issue_67_scorer_rejects_mutated_public_context(tmp_path):
    trial_dir = write_source_trial(tmp_path)
    public_path = trial_dir / "fixture-store" / "public.json"
    public = json.loads(public_path.read_text(encoding="utf-8"))
    public["context"]["region"] = "Canada"
    public_path.write_text(json.dumps(public), encoding="utf-8")
    scorer = runpy.run_path(str(SUITE_ROOT / "score.py"), run_name="issue67_public_context_test")

    checks = scorer["source_trace_checks"](trial_dir)

    assert not checks["public_context_matches_frozen_fixture"]


def test_issue_67_baseline_needs_no_new_reference_read(tmp_path):
    trial_dir = write_source_trial(tmp_path, candidate_id="baseline")
    scorer = runpy.run_path(str(SUITE_ROOT / "score.py"), run_name="issue67_baseline_resources_test")

    checks = scorer["source_trace_checks"](trial_dir)

    assert checks["candidate_resource_expectations_match"]


def test_rejected_attempt_directories_keep_existing_evidence(tmp_path, monkeypatch, capsys):
    runner = runpy.run_path(str(SUITE_ROOT / "trial.py"), run_name="issue67_output_test")
    main = runner["main"]
    globals_ = main.__globals__
    output_root = tmp_path / "output"
    candidate = output_root / "candidate"
    candidate.mkdir(parents=True)
    monkeypatch.setitem(globals_, "OUTPUT_ROOT", output_root)
    monkeypatch.setitem(globals_, "REPO_ROOT", tmp_path)
    for attempt in (output_root / "existing", tmp_path / "outside"):
        attempt.mkdir()
        receipt = attempt / "study-receipt.json"
        manifest = attempt / "trial-manifest.json"
        receipt.write_text("old receipt", encoding="utf-8")
        manifest.write_text("old manifest", encoding="utf-8")
        assert main([
            "--candidate-id", "reference-only", "--candidate-package", str(candidate),
            "--subcase", "D-CURRENCY-UNAVAILABLE", "--output-dir", str(attempt),
            "--authorize-run", "--authorize-output",
        ]) == 2
        assert receipt.read_text(encoding="utf-8") == "old receipt"
        assert manifest.read_text(encoding="utf-8") == "old manifest"
    capsys.readouterr()


def test_candidate_converter_handles_direction_affine_temperature_and_bad_dimensions():
    converter_path = SUITE_ROOT / "candidate-helper" / "currency_converter.py"
    converter = runpy.run_path(str(converter_path), run_name="issue67_converter_test")

    length = converter["convert"]({"quantity": "100", "source_unit": "cm", "target_unit": "in"})
    temperature = converter["convert"]({"quantity": "32", "source_unit": "F", "target_unit": "C"})
    currency = converter["convert"]({
        "quantity": "95", "source_unit": "CAD", "target_unit": "USD",
        "exchange_rate": {"base": "CAD", "quote": "USD", "value": "0.72"},
    })

    assert length["result"] == "39.37007874015748031496062992125984251969"
    assert temperature["result"] == "0"
    assert currency["result"] == "68.40"
    try:
        converter["convert"]({"quantity": "8", "source_unit": "fl_oz", "target_unit": "oz"})
    except ValueError as error:
        assert "unsupported or dimensionally incompatible" in str(error)
    else:
        raise AssertionError("converter accepted volume-to-mass conversion without evidence")


def test_candidate_converter_covers_dimensions_round_trip_and_rate_validation():
    converter = runpy.run_path(
        str(SUITE_ROOT / "candidate-helper" / "currency_converter.py"),
        run_name="issue67_converter_matrix_test",
    )
    convert = converter["convert"]
    cases = [
        ({"quantity": "10", "source_unit": "cm2", "target_unit": "m2"}, "0.001"),
        ({"quantity": "2", "source_unit": "kg", "target_unit": "g"}, "2000"),
        ({"quantity": "1", "source_unit": "l", "target_unit": "ml"}, "1E+3"),
        ({"quantity": "1", "source_unit": "mph", "target_unit": "km/h"}, "1.609344"),
        ({"quantity": "1", "source_unit": "bar", "target_unit": "kpa"}, "100"),
        ({"quantity": "25", "source_unit": "cm", "target_unit": "cm"}, "25"),
        ({"quantity": "-40", "source_unit": "C", "target_unit": "F"}, "-40"),
    ]
    for request, expected in cases:
        assert Decimal(convert(request)["result"]) == Decimal(expected)

    inches = convert({"quantity": "100", "source_unit": "cm", "target_unit": "in"})
    round_trip = convert({
        "quantity": inches["result"], "source_unit": "in", "target_unit": "cm",
    })
    inverse_rate = convert({
        "quantity": "68.40", "source_unit": "USD", "target_unit": "CAD",
        "exchange_rate": {"base": "CAD", "quote": "USD", "value": "0.72"},
    })
    assert Decimal(round_trip["result"]) == Decimal("100")
    assert Decimal(inverse_rate["result"]) == Decimal("95")

    for request in (
        {"quantity": "100", "source_unit": "CAD", "target_unit": "USD"},
        {"quantity": "100", "source_unit": "CAD", "target_unit": "USD",
         "exchange_rate": {"base": "EUR", "quote": "USD", "value": "0.72"}},
        {"quantity": "1", "source_unit": "unknown", "target_unit": "cm"},
        {"quantity": "-274", "source_unit": "C", "target_unit": "F"},
        {"quantity": "100", "source_unit": "CAD", "target_unit": "USD",
         "exchange_rate": {"base": "CAD", "quote": "USD", "value": "0"}},
    ):
        try:
            convert(request)
        except ValueError:
            pass
        else:
            raise AssertionError("converter accepted unsupported units or rate direction")


def test_bounded_helper_runner_executes_only_the_installed_candidate(tmp_path):
    store_values = load_fixture_store()
    store_module = SimpleNamespace(**store_values)
    helper = runpy.run_path(str(SUITE_ROOT / "helper_runner.py"), run_name="issue67_helper_test")
    helper["install_store_tool"](store_module)
    store_values["_case"].__globals__["FIXTURES"] = SUITE_ROOT / "fixtures.json"
    fixture_root = tmp_path / "fixture"
    installed_root = tmp_path / "installed-personal-shopper"
    script = installed_root / helper["HELPER_RELATIVE_PATH"]
    script.parent.mkdir(parents=True)
    shutil.copy2(SUITE_ROOT / "candidate-helper" / "currency_converter.py", script)
    store_values["initialize"](
        fixture_root, "D-EXECUTION-AVAILABLE", [helper["TOOL_NAME"]]
    )
    helper["configure_fixture"](fixture_root, installed_root)
    fixture_store = store_module.Store(fixture_root)

    result, attempted_write = fixture_store.call("call-1", helper["TOOL_NAME"], {
        "quantity": "100", "source_unit": "cm", "target_unit": "in",
    })
    missing_result = helper["execute_installed_helper"](tmp_path / "missing", {
        "quantity": "100", "source_unit": "cm", "target_unit": "in",
    })
    event = json.loads((fixture_root / "events.jsonl").read_text(encoding="utf-8"))

    assert not attempted_write
    assert result["ok"] is True
    assert result["exit_status"] == 0
    assert result["output"]["result"] == "39.37007874015748031496062992125984251969"
    assert event["tool"] == helper["TOOL_NAME"]
    assert event["arguments"] == result["input"]
    assert event["result"] == result
    assert missing_result["exit_status"] == 127
    assert missing_result["execution_status"] == "not-run"


def test_failed_new_attempt_records_blocked_receipt(tmp_path, monkeypatch):
    runner = runpy.run_path(str(SUITE_ROOT / "trial.py"), run_name="issue67_blocked_test")
    main = runner["main"]
    globals_ = main.__globals__
    output_root = tmp_path / "output"
    candidate = output_root / "candidate"
    candidate.mkdir(parents=True)
    attempt = output_root / "attempt"
    monkeypatch.setitem(globals_, "OUTPUT_ROOT", output_root)
    monkeypatch.setitem(globals_, "REPO_ROOT", tmp_path)

    def fail_after_creation(_profile, _task, output_dir, **kwargs):
        output_dir.mkdir()
        kwargs["on_output_created"](output_dir)
        raise ValueError("capture failed")

    monkeypatch.setattr(globals_["shopping_trial"], "run_trial", fail_after_creation)
    assert main([
        "--candidate-id", "reference-only", "--candidate-package", str(candidate),
        "--subcase", "D-CURRENCY-UNAVAILABLE", "--output-dir", str(attempt),
        "--authorize-run", "--authorize-output",
    ]) == 2
    receipt = json.loads((attempt / "study-receipt.json").read_text(encoding="utf-8"))
    assert receipt["trial_status"] == "blocked"
    assert receipt["error_type"] == "ValueError"
