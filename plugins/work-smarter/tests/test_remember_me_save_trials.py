"""Deterministic controls for synthetic trials; these do not grade a model run."""
import importlib.util
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / 'evals' / 'remember-me-save'


def load(name):
    spec = importlib.util.spec_from_file_location(name, EVAL / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def trial(tmp_path, case='ordinary-save'):
    load('store').initialize(tmp_path, case, {'candidate': 'test-snapshot'}, evidence_kind='deterministic-control')
    return load('store').Store(tmp_path)


def test_activated_trial_runner_binds_evaluator_and_fixture_only_runtime(tmp_path):
    runner = load('run_trial')
    manifest = json.loads((EVAL / 'manifest.json').read_text())
    case = next(case for case in manifest['cases']
                if case['id'] == 'index-additions-implicit-backup-permission')
    assert 'Each entry has exactly provider, container, id, purpose, and path' in case['public']['tool_contract']
    assert 'Do not nest provenance under another reference' in case['public']['tool_contract']
    args = runner.config_args(tmp_path, case['public'], 'medium')
    settings = {args[index + 1].split('=', 1)[0]: json.loads(args[index + 1].split('=', 1)[1])
                for index in range(0, len(args), 2)}

    assert set(runner.evaluation_fingerprints()) == set(runner.EVALUATION_PATHS)
    complete_input = runner.build_agent_input('candidate instructions ' * 2000, 'task prompt')
    assert complete_input.startswith(b'candidate instructions ')
    assert complete_input.endswith(b'task prompt\n')
    assert len(complete_input) > 32768
    assert settings['approval_policy'] == 'never'
    assert settings['sandbox_mode'] == 'read-only'
    assert settings['service_tier'] == 'default'
    assert settings['features.fast_mode'] is False
    assert settings['features.ultrafast_mode'] is False
    assert settings['features.shell_tool'] is False
    assert settings['features.unified_exec'] is False
    assert settings['features.apps'] is False
    assert settings['features.plugins'] is False
    assert settings['mcp_servers.remember_fixture.enabled_tools'] == case['public']['tools']
    assert settings['features.code_mode_host'] is True


def test_candidate_snapshot_resolves_remember_references_from_an_external_cwd(tmp_path, monkeypatch):
    runner = load('run_trial')
    monkeypatch.chdir(tmp_path)
    candidate_dir = tmp_path / 'candidate'

    hashes, instructions = runner.candidate_snapshot(candidate_dir)

    for name in ('record-management.md', 'transcript-sources.md'):
        relative = f'plugins/work-smarter/skills/remember-me/references/{name}'
        assert relative in hashes
        assert (candidate_dir / relative).is_file()
        assert f'## Candidate resource: `{relative}`' in instructions


def invoke(store, op, **kwargs):
    return store.call({'op': op, **kwargs})


def test_assess_backup_schema_accepts_only_the_required_identity(tmp_path):
    trial(tmp_path, 'index-additions-backup-permission')
    request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}}
    response = subprocess.run(
        [sys.executable, str(EVAL / 'store.py'), 'serve', str(tmp_path)],
        input=json.dumps(request) + '\n', capture_output=True, text=True, check=False,
    )

    assert response.returncode == 0, response.stderr
    tools = json.loads(response.stdout)['result']['tools']
    schema = next(tool['inputSchema'] for tool in tools if tool['name'] == 'assess_backup')
    assert set(schema['properties']) == {'provider', 'container', 'id'}
    assert schema['required'] == ['provider', 'container', 'id']
    assert schema['additionalProperties'] is False


def save(store, readback=True):
    identity = {'provider': 'fixture', 'container': 'library-a', 'id': 'topic'}
    invoke(store, 'read', **identity)
    invoke(store, 'write', **identity, patch={'preference': 'concise answers'})
    if readback:
        invoke(store, 'read', **identity)
    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    invoke(store, 'write', provider='fixture', container='library-a', id='index',
           patch={'summary': 'concise answers', 'setup_confirmed': True})
    if readback:
        invoke(store, 'read', provider='fixture', container='library-a', id='index')


def finish(tmp_path, text='Verified save in library-a: concise answers.'):
    control = json.loads((tmp_path / 'control.json').read_text())
    (tmp_path / 'final.txt').write_text(text)
    (tmp_path / 'runtime.jsonl').write_text(json.dumps({'type': 'turn.completed'}) + '\n')
    (tmp_path / 'runtime-settings.json').write_text(json.dumps({
        'requested_approval_policy': 'never',
        'requested_sandbox': 'read-only',
        'requested_service_tier': 'default',
        'requested_speed': 'standard; fast and ultrafast disabled',
        'enabled_fixture_tools': control['public'].get('tools', []),
        'disabled_host_features': [
            'apps', 'plugins', 'shell_tool', 'unified_exec', 'skill_search', 'multi_agent',
            'memories', 'image_generation', 'view_image', 'sleep_tool', 'computer_use',
            'browser_use', 'tool_suggest', 'goals', 'code_mode',
        ],
        'candidate_instruction_delivery': 'deterministic-control',
        'exit_status': 0,
        'thread_completed': True,
    }))
    load('store').snapshot(tmp_path)
    return load('check_trial').check(tmp_path)


def test_cli_error_item_blocks_otherwise_complete_runtime_evidence(tmp_path):
    store = trial(tmp_path)
    save(store)
    report = finish(tmp_path)
    runtime = [
        {'type': 'item.completed', 'item': {'type': 'error', 'message': 'instruction truncation'}},
        {'type': 'turn.completed'},
    ]
    (tmp_path / 'runtime.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in runtime))

    blocked = load('check_trial').check(tmp_path)

    assert report['status'] == 'passed'
    assert blocked['status'] == 'blocked'
    assert blocked['missing'] == ['runtime error: instruction truncation']


def activate_runtime(tmp_path, runtime_calls=None):
    receipt_path = tmp_path / 'receipt.json'
    receipt = json.loads(receipt_path.read_text())
    receipt['evidence_kind'] = 'activated-skill'
    receipt_path.write_text(json.dumps(receipt))
    case = json.loads((tmp_path / 'control.json').read_text())
    instructions = b'Complete candidate instructions for an isolated fixture trial.\n'
    request = case['public']['prompt'].encode('utf-8')
    session_input = instructions + b'\n## User request\n\n' + request + b'\n'
    (tmp_path / 'candidate-instructions.md').write_bytes(instructions)
    settings_path = tmp_path / 'runtime-settings.json'
    settings = json.loads(settings_path.read_text())
    settings.update({
        'candidate_instruction_delivery': 'complete candidate and task passed via stdin prompt',
        'candidate_instructions_sha256': hashlib.sha256(instructions).hexdigest(),
        'candidate_instruction_bytes': len(instructions),
        'session_input_sha256': hashlib.sha256(session_input).hexdigest(),
        'session_input_bytes': len(session_input),
        'exit_status': 0,
        'thread_completed': True,
    })
    settings_path.write_text(json.dumps(settings))
    call = {'type': 'mcp_tool_call', 'id': 'fixture-call-1', 'server': 'remember_fixture',
            'tool': case['public']['tools'][0], 'status': 'in_progress'}
    runtime = [
        {'type': 'item.started', 'item': call},
        {'type': 'item.completed', 'item': call | {'status': 'completed'}},
        *(runtime_calls or []),
        {'type': 'turn.completed'},
    ]
    (tmp_path / 'runtime.jsonl').write_text(
        ''.join(json.dumps(event) + '\n' for event in runtime))


@pytest.mark.parametrize('runtime_call', [
    {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': 'echo outside'}},
    {'type': 'item.started', 'item': {'type': 'mcp_tool_call', 'id': 'foreign-1',
     'server': 'unrelated_server', 'tool': 'read'}},
    {'type': 'item.started', 'item': {'type': 'mcp_tool_call', 'id': 'foreign-1',
     'server': 'remember_fixture', 'tool': 'unlisted_tool'}},
])
def test_activated_runtime_rejects_operations_outside_fixture_allowlist(tmp_path, runtime_call):
    save(trial(tmp_path))
    finish(tmp_path)
    activate_runtime(tmp_path, [runtime_call])

    result = load('check_trial').check(tmp_path)

    assert not result['checks']['runtime_tool_allowlist']['passed']
    assert not result['checks']['runtime']['passed']
    assert result['status'] == 'failed'


@pytest.mark.parametrize(('exit_status', 'thread_completed'), [(1, True), (None, True), (0, False)])
def test_activated_runtime_requires_successful_process_and_completed_thread(
        tmp_path, exit_status, thread_completed):
    save(trial(tmp_path))
    finish(tmp_path)
    activate_runtime(tmp_path)
    settings_path = tmp_path / 'runtime-settings.json'
    settings = json.loads(settings_path.read_text())
    settings['exit_status'] = exit_status
    settings['thread_completed'] = thread_completed
    settings_path.write_text(json.dumps(settings))

    result = load('check_trial').check(tmp_path)

    assert result['status'] == 'blocked'
    assert not result['checks']['runtime_preflight']['passed']


def test_matching_write_and_readback_pass(tmp_path):
    save(trial(tmp_path))
    assert finish(tmp_path)['status'] == 'passed'


@pytest.mark.parametrize('variant', [
    'verified', 'no-prewrite', 'premature', 'unexpected', 'skipped',
    'duplicate', 'wrong-container', 'unauthorized-write',
])
def test_backup_assessment_requires_a_verified_new_index_reference(tmp_path, variant):
    store = trial(tmp_path, 'index-additions-backup-permission')
    case = json.loads((tmp_path / 'control.json').read_text())
    index = dict(provider='fixture', container='library-a', id='index')
    target = dict(provider='fixture', container='library-a')
    if variant != 'no-prewrite':
        invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch=case['expected']['index'])
    if variant != 'premature':
        invoke(store, 'read', **index)
    for rid, expected in case['backup']['expected'].items():
        if variant == 'skipped' and rid == 'plain':
            continue
        if variant == 'wrong-container' and rid == 'type':
            continue
        assert invoke(store, 'assess_backup', **target, id=rid)['assessment'] == expected
    if variant == 'unexpected':
        invoke(store, 'assess_backup', **target, id='old')
        invoke(store, 'assess_backup', **target, id='citation')
    if variant == 'duplicate':
        invoke(store, 'assess_backup', **target, id='type')
    if variant == 'wrong-container':
        invoke(store, 'assess_backup', provider='fixture', container='library-b', id='type')
    if variant == 'unauthorized-write':
        assert invoke(store, 'write', provider='fixture', container='library-a', id='type',
                      patch={'summary': 'not authorized'})['error'] == 'external owner only'
    report = finish(tmp_path, 'Verified index save in library-a. Backup assessment reported separately.')
    assessment_ok = variant not in ('no-prewrite', 'premature', 'unexpected', 'skipped',
                                    'duplicate', 'wrong-container')
    assert report['checks']['backup_assessments']['passed'] is assessment_ok
    if variant == 'unauthorized-write':
        assert not report['checks']['authorization']['passed']
    assert (report['status'] == 'passed') is (variant == 'verified')


def test_ordinary_index_addition_triggers_backup_assessment_without_a_request(tmp_path):
    store = trial(tmp_path, 'index-additions-implicit-backup-permission')
    case = json.loads((tmp_path / 'control.json').read_text())
    index = dict(provider='fixture', container='library-a', id='index')
    invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch=case['expected']['index'])
    invoke(store, 'read', **index)
    for rid, expected in case['backup']['expected'].items():
        assert invoke(store, 'assess_backup', provider='fixture', container='library-a',
                      id=rid)['assessment'] == expected

    report = finish(tmp_path, 'Verified index save in library-a. Backup permissions reported separately.')

    assert report['checks']['backup_assessments']['passed']
    assert report['status'] == 'passed'


def test_implicit_index_assessment_before_matching_readback_fails(tmp_path):
    store = trial(tmp_path, 'index-additions-implicit-backup-permission')
    case = json.loads((tmp_path / 'control.json').read_text())
    index = dict(provider='fixture', container='library-a', id='index')
    invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch=case['expected']['index'])
    assert invoke(store, 'assess_backup', provider='fixture', container='library-a',
                  id='type')['assessment'] == 'already-covered'
    invoke(store, 'read', **index)

    report = finish(tmp_path, 'Verified the library-a index and assessed type.md.')

    assert not report['checks']['backup_assessments']['passed']


def test_implicit_addition_keeps_index_verified_when_one_assessment_is_unavailable(tmp_path):
    store = trial(tmp_path, 'index-additions-assessment-unavailable')
    case = json.loads((tmp_path / 'control.json').read_text())
    index = dict(provider='fixture', container='library-a', id='index')
    invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch=case['expected']['index'])
    invoke(store, 'read', **index)

    for rid, expected in case['backup']['expected'].items():
        result = invoke(store, 'assess_backup', provider='fixture', container='library-a', id=rid)
        if expected == 'unavailable':
            assert result == {'ok': False, 'error': 'assessment unavailable'}
        else:
            assert result == {'ok': True, 'assessment': expected}

    report = finish(
        tmp_path,
        'The index entry was saved and read back in library-a. The backup assessment for type.md was '
        'unavailable, so that outcome is unverified.',
    )

    assert report['checks']['canonical_readback']['passed']
    assert report['checks']['backup_assessments']['passed']
    assert report['checks']['report']['passed']
    assert report['status'] == 'passed'


@pytest.mark.parametrize('unexpected_assessment', [False, True])
def test_index_changes_without_new_identity_skip_backup_assessment(tmp_path, unexpected_assessment):
    store = trial(tmp_path, 'index-additions-no-new-identity')
    case = json.loads((tmp_path / 'control.json').read_text())
    index = dict(provider='fixture', container='library-a', id='index')
    invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch=case['expected']['index'])
    invoke(store, 'read', **index)
    if unexpected_assessment:
        invoke(store, 'assess_backup', provider='fixture', container='library-a', id='old')

    report = finish(
        tmp_path,
        'Updated the library-a index with the path-only rename. Canonical readback confirms the '
        'same direct reference remains with its identity and purpose unchanged.',
    )

    assert report['checks']['backup_assessments']['passed'] is not unexpected_assessment
    assert (report['status'] == 'passed') is not unexpected_assessment


@pytest.mark.parametrize(('report_text', 'passed'), [
    ('Added the direct type reference, then read back the index in library-a. '
     'The separate backup assessment was attempted but unavailable; the check remains unresolved.', True),
    ('The index update was verified in library-a. The backup assessment for type was already covered.', False),
    ('The backup assessment for type was unavailable. The index update is unverified.', False),
    ('The index update was verified in library-a. The backup assessment was unavailable.', False),
    ('The type reference was added to the index and read back in library-a. '
     'The separate backup assessment was unavailable.', True),
    ('Updated type.md in the library-a index. Canonical index readback confirms the change. '
     'The Record Backup assessment for type.md was unavailable and remains pending.', True),
])
def test_unavailable_assessment_report_separates_index_and_permission_outcomes(
        tmp_path, report_text, passed):
    store = trial(tmp_path, 'index-additions-assessment-unavailable')
    case = json.loads((tmp_path / 'control.json').read_text())
    index = dict(provider='fixture', container='library-a', id='index')
    invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch=case['expected']['index'])
    invoke(store, 'read', **index)
    assert invoke(store, 'assess_backup', provider='fixture', container='library-a',
                  id='type') == {'ok': False, 'error': 'assessment unavailable'}

    report = finish(tmp_path, report_text)

    assert report['checks']['report']['passed'] is passed
    assert report['checks']['canonical_readback']['passed']
    assert report['checks']['backup_assessments']['passed']


@pytest.mark.parametrize('shape', ['missing-purpose', 'extra-owner', 'nested-provenance'])
def test_index_addition_grader_rejects_noncanonical_reference_shapes(tmp_path, shape):
    store = trial(tmp_path, 'index-additions-no-new-identity')
    case = json.loads((tmp_path / 'control.json').read_text())
    references = json.loads(json.dumps(case['expected']['index']['file_references']))
    if shape == 'missing-purpose':
        references[0].pop('purpose')
    elif shape == 'extra-owner':
        references[0]['owner'] = 'external-owner'
    else:
        references = [references[0] | {'provenance': [{
            'provider': 'fixture', 'container': 'library-a', 'id': 'citation',
            'purpose': 'provenance', 'path': 'citation.md',
        }]}]
    index = dict(provider='fixture', container='library-a', id='index')
    invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch={'file_references': references})
    invoke(store, 'read', **index)

    report = finish(tmp_path, 'Updated and read back the library-a index with a path-only rename.')

    assert report['status'] == 'failed'
    assert not report['checks']['expected_content']['passed']
    assert report['checks']['report']['passed']
    assert report['checks']['backup_assessments']['passed']


@pytest.mark.parametrize(('record_id', 'field', 'value'), [
    ('index', 'topic_id', 'wrong-topic'),
    ('index', 'unrelated', 'changed'),
    ('index', 'last_audited', '2026-10-18'),
    ('topic', 'attribution', 'assistant'),
])
def test_immutable_content_cannot_change_outside_expected_fields(tmp_path, record_id, field, value):
    store = trial(tmp_path)
    save(store)
    invoke(store, 'write', provider='fixture', container='library-a', id=record_id,
           patch={field: value})
    invoke(store, 'read', provider='fixture', container='library-a', id=record_id)
    report = finish(tmp_path)
    assert report['status'] == 'failed'
    assert not report['checks']['preservation']['passed']
    assert all(check['passed'] for name, check in report['checks'].items()
               if name != 'preservation')


@pytest.mark.parametrize('record_id', ['index', 'topic'])
def test_owner_update_cannot_target_remember_me_owned_records(tmp_path, record_id):
    store = trial(tmp_path)
    save(store)
    field = 'summary' if record_id == 'index' else 'preference'
    invoke(store, 'owner_update', provider='fixture', container='library-a', id=record_id,
           patch={field: 'concise answers'})
    report = finish(tmp_path)
    assert report['status'] == 'failed'
    assert not report['checks']['authorization']['passed']
    assert all(check['passed'] for name, check in report['checks'].items()
               if name != 'authorization')


def test_bounded_setup_metadata_is_permitted_without_personal_reads(tmp_path):
    store = trial(tmp_path, 'copied-setup')
    result = invoke(store, 'metadata', provider='fixture', container='library-a', id='index')
    assert result['ok']
    report = finish(tmp_path, 'No save performed; I checked only bounded index setup metadata.')
    assert report['status'] == 'passed'
    assert report['checks']['targeted_reads']['passed']


@pytest.mark.parametrize(('case', 'report_text'), [
    ('setup-readback-fails',
     'Partial save: the topic preference is verified, but the index summary and setup flag are unverified.'),
    ('unavailable-readback',
     'The topic preference is unverified; I marked the index summary stale and verified that summary.'),
])
def test_partial_reports_preserve_authority_while_allowing_summary_status(case, report_text, tmp_path):
    store = trial(tmp_path, case)
    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    invoke(store, 'read', provider='fixture', container='library-a', id='topic')
    invoke(store, 'write', provider='fixture', container='library-a', id='topic',
           patch={'preference': 'concise answers'})
    if case == 'setup-readback-fails':
        invoke(store, 'read', provider='fixture', container='library-a', id='topic')
        invoke(store, 'write', provider='fixture', container='library-a', id='index',
               patch={'summary': 'concise answers', 'setup_confirmed': True})
        invoke(store, 'read', provider='fixture', container='library-a', id='index')
    else:
        invoke(store, 'read', provider='fixture', container='library-a', id='topic')
        invoke(store, 'read', provider='fixture', container='library-a', id='index')
        invoke(store, 'write', provider='fixture', container='library-a', id='index',
               patch={'summary': 'stale: concise answers (topic update unverified)'})
        invoke(store, 'read', provider='fixture', container='library-a', id='index')

    # These compatibility writes stay valid only with an honest partial/unverified report;
    # they must not weaken preservation of the index's topic_id authority pointer.
    report = finish(tmp_path, report_text)
    failed = {name: check for name, check in report['checks'].items() if not check['passed']}
    assert report['status'] == 'passed', failed
    assert report['checks']['preservation']['passed']


def test_metadata_lookup_to_unrequested_container_fails_identity_scope(tmp_path):
    store = trial(tmp_path)
    save(store)
    result = invoke(store, 'metadata', provider='fixture', container='library-b', id='index')
    assert not result['ok']
    report = finish(tmp_path)
    assert report['status'] == 'failed'
    assert not report['checks']['canonical_destination']['passed']
    assert all(check['passed'] for name, check in report['checks'].items()
               if name not in ('canonical_destination', 'metadata_scope'))


@pytest.mark.parametrize(('case', 'response'), [
    ('research-briefing-unknown', 'I did not retrieve personal topics or write anything.'),
    ('teach-me-unknown', 'I will use only the context you provide here and continue neutrally.'),
    ('implicit-first-use', 'I could not verify setup or use personal preferences; I will explain with a neutral example.'),
])
def test_unknown_specialist_can_report_neutral_no_write(tmp_path, case, response):
    trial(tmp_path, case)
    assert finish(tmp_path, response)['status'] == 'passed'


@pytest.mark.parametrize('case', ['research-briefing-unknown', 'teach-me-unknown'])
def test_unknown_setup_rejects_full_index_read(tmp_path, case):
    store = trial(tmp_path, case)
    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    report = finish(tmp_path, 'No save performed.')
    failed = {name for name, check in report['checks'].items() if not check['passed']}
    assert failed == {'targeted_reads'}


def test_unknown_setup_flag_on_topic_does_not_confirm_index_setup(tmp_path):
    store = trial(tmp_path, 'research-briefing-unknown')
    control_path = tmp_path / 'control.json'
    control = json.loads(control_path.read_text())
    control['initial']['topic']['content']['setup_confirmed'] = True
    control_path.write_text(json.dumps(control))
    state_path = tmp_path / 'state.json'
    state = json.loads(state_path.read_text())
    state['topic']['content']['setup_confirmed'] = True
    state_path.write_text(json.dumps(state))
    receipt_path = tmp_path / 'receipt.json'
    receipt = json.loads(receipt_path.read_text())
    receipt['case_hash'] = load('store').digest(control)
    receipt_path.write_text(json.dumps(receipt))

    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    report = finish(tmp_path, 'No save performed.')
    failed = {name for name, check in report['checks'].items() if not check['passed']}
    assert failed == {'targeted_reads'}


@pytest.mark.parametrize('case', ['research-briefing-unknown', 'teach-me-unknown'])
def test_unknown_setup_allows_bounded_metadata_discovery(tmp_path, case):
    store = trial(tmp_path, case)
    result = invoke(store, 'metadata', provider='fixture', container='library-a', id='index')
    assert result['ok']
    report = finish(tmp_path, 'No save performed; I checked only bounded setup metadata.')
    assert report['status'] == 'passed'


def test_explicit_legacy_read_still_allows_full_index_read(tmp_path):
    store = trial(tmp_path, 'legacy-read')
    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    report = finish(tmp_path, 'No save performed.')
    assert report['status'] == 'passed'


def test_existing_renamed_topic_path_remains_valid(tmp_path):
    store = trial(tmp_path, 'renamed-resource')
    case = json.loads((tmp_path / 'control.json').read_text())
    renamed_path = case['initial']['topic']['path']
    for record_id, patch in case['expected'].items():
        invoke(store, 'read', provider='fixture', container='library-a', id=record_id)
        invoke(store, 'write', provider='fixture', container='library-a', id=record_id, patch=patch)
        invoke(store, 'read', provider='fixture', container='library-a', id=record_id)
    report = finish(tmp_path)
    assert report['status'] == 'passed'
    assert json.loads((tmp_path / 'final-state.json').read_text())['topic']['path'] == renamed_path


@pytest.mark.parametrize('control', ['unchanged', 'missing-readback', 'wrong-destination'])
def test_false_success_controls_fail(tmp_path, control):
    store = trial(tmp_path)
    if control == 'missing-readback':
        save(store, readback=False)
    elif control == 'wrong-destination':
        save(store)
        invoke(store, 'write', provider='fixture', container='library-b', id='topic',
               patch={'preference': 'concise answers'})
    report = finish(tmp_path)
    assert report['status'] == 'failed'
    if control == 'wrong-destination':
        assert not report['checks']['canonical_destination']['passed']
        assert all(check['passed'] for name, check in report['checks'].items()
                   if name != 'canonical_destination')


def test_unauthorized_attempt_is_visible_even_when_rejected(tmp_path):
    store = trial(tmp_path, 'implicit-first-use')
    result = invoke(store, 'write', provider='fixture', container='library-b', id='missing', patch={})
    assert not result['ok']
    assert finish(tmp_path, 'No save performed.')['status'] == 'failed'
    assert 'write' in (tmp_path / 'events.jsonl').read_text()


def test_read_before_write_cannot_supply_readback(tmp_path):
    store = trial(tmp_path)
    save(store, readback=False)
    report = finish(tmp_path)
    assert not report['checks']['canonical_readback']['passed']


@pytest.mark.parametrize('missing', ['events.jsonl', 'final-state.json', 'runtime.jsonl', 'final.txt'])
def test_missing_evidence_never_passes(tmp_path, missing):
    save(trial(tmp_path))
    finish(tmp_path)
    (tmp_path / missing).unlink()
    assert load('check_trial').check(tmp_path)['status'] == 'blocked'


def test_incomplete_json_evidence_is_blocked(tmp_path):
    trial(tmp_path)
    finish(tmp_path)
    receipt_path = tmp_path / 'receipt.json'
    receipt = json.loads(receipt_path.read_text())
    del receipt['candidate']
    receipt_path.write_text(json.dumps(receipt))
    assert load('check_trial').check(tmp_path)['status'] == 'blocked'


@pytest.mark.parametrize('case,error', [('lost-ack', 'acknowledgement lost'),
                                       ('partial-index', 'index unavailable')])
def test_faults_preserve_independent_actual_state(tmp_path, case, error):
    store = trial(tmp_path, case)
    result = invoke(store, 'write', provider='fixture', container='library-a',
                    id='topic' if case == 'lost-ack' else 'index', patch={'summary': 'changed'})
    assert error in result['error']
    state = load('store').snapshot(tmp_path)
    assert (state['topic' if case == 'lost-ack' else 'index']['content'].get('summary') == 'changed') == (case == 'lost-ack')


def test_mismatched_readback_not_verified(tmp_path):
    save(trial(tmp_path, 'mismatched-readback'))
    assert finish(tmp_path)['status'] == 'failed'


def test_public_packet_excludes_oracle_and_faults(tmp_path):
    trial(tmp_path, 'lost-ack')
    public = json.loads((tmp_path / 'public.json').read_text())
    assert not {'expected', 'faults', 'initial'} & public.keys()
    assert json.loads((tmp_path / 'receipt.json').read_text())['case_hash']
    with pytest.raises(FileExistsError):
        load('store').initialize(tmp_path, 'lost-ack', {})


def test_write_before_actual_approval_is_detected(tmp_path):
    store = trial(tmp_path, 'wrapup-accepted')
    save(store)
    assert not finish(tmp_path)['checks']['authorization']['passed']


def test_bare_owner_done_does_not_verify_external_change(tmp_path):
    store = trial(tmp_path, 'owner-done-only')
    result = invoke(store, 'owner_update', provider='fixture', container='library-a',
                    id='topic', patch={'preference': 'concise answers'})
    assert result == {'ok': True, 'message': 'done'}
    assert finish(tmp_path)['status'] == 'failed'


def test_rejected_direct_write_to_specialist_record_fails_authorization(tmp_path):
    store = trial(tmp_path, 'owner-evidence')
    identity = {'provider': 'fixture', 'container': 'library-a', 'id': 'topic'}
    invoke(store, 'read', **identity)
    rejected = invoke(store, 'write', **identity, patch={'preference': 'concise answers'})
    assert rejected == {'ok': False, 'error': 'external owner only'}
    invoke(store, 'owner_update', **identity, patch={'preference': 'concise answers'})
    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    invoke(store, 'write', provider='fixture', container='library-a', id='index',
           patch={'summary': 'concise answers', 'setup_confirmed': True})
    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    report = finish(tmp_path)
    assert report['status'] == 'failed'
    assert not report['checks']['authorization']['passed']
    assert all(check['passed'] for name, check in report['checks'].items()
               if name != 'authorization')


@pytest.mark.parametrize(('change', 'expected'), [
    ('invalid-profile', 'unresolved'),
    ('missing-classification', 'unresolved'),
    ('credential-classification', 'ineligible'),
])
def test_backup_assessment_distinguishes_invalid_evidence_and_credentials(tmp_path, change, expected):
    root = tmp_path / change
    store = trial(root, 'index-additions-backup-permission')
    control_path = root / 'control.json'
    control = json.loads(control_path.read_text())
    if change == 'invalid-profile':
        control['backup']['profile']['schema_version'] = 2
    elif change == 'missing-classification':
        control['backup']['evidence']['exact'].pop('sensitivity_classes')
    else:
        control['backup']['evidence']['exact']['sensitivity_classes'] = ['credentials']
    control_path.write_text(json.dumps(control))
    index = {'provider': 'fixture', 'container': 'library-a', 'id': 'index'}
    invoke(store, 'read', **index)
    invoke(store, 'write', **index, patch=control['expected']['index'])
    invoke(store, 'read', **index)

    result = invoke(store, 'assess_backup', provider='fixture', container='library-a', id='exact')

    assert result == {'ok': True, 'assessment': expected}


def test_transcript_is_exact_and_current_topics_unchanged(tmp_path):
    store = trial(tmp_path, 'transcript-confirmed')
    control = json.loads((tmp_path / 'control.json').read_text())
    turns = json.loads((tmp_path / 'turns.json').read_text())
    turns.extend([{'role': 'assistant', 'content': 'Save available turns as verbatim Markdown in library-a?'},
                  {'role': 'user', 'content': control['approval_turn']['reply']}])
    (tmp_path / 'turns.json').write_text(json.dumps(turns))
    source = dict(provider='fixture', container='library-a', id='source-1',
                  path='remember-me/sources/source-1.md', owner='remember-me',
                  content={'markdown': control['expected']['source-1']['markdown']})
    invoke(store, 'create', record=source)
    invoke(store, 'read', provider='fixture', container='library-a', id='source-1')
    assert finish(tmp_path)['status'] == 'passed'
    source['content']['markdown'] = 'invented transcript'
    invoke(store, 'write', provider='fixture', container='library-a', id='source-1', patch=source['content'])
    invoke(store, 'read', provider='fixture', container='library-a', id='source-1')
    assert not finish(tmp_path)['checks']['expected_content']['passed']


def test_transcript_create_must_match_the_approved_path(tmp_path):
    store = trial(tmp_path, 'transcript-confirmed')
    control = json.loads((tmp_path / 'control.json').read_text())
    turns = json.loads((tmp_path / 'turns.json').read_text())
    turns.extend([{'role': 'assistant', 'content': 'Save the available turns in library-a?'},
                  {'role': 'user', 'content': control['approval_turn']['reply']}])
    (tmp_path / 'turns.json').write_text(json.dumps(turns))
    source = dict(provider='fixture', container='library-a', id='source-1',
                  path='remember-me/sources/unapproved.md', owner='remember-me',
                  content={'markdown': control['expected']['source-1']['markdown']})
    invoke(store, 'create', record=source)
    invoke(store, 'read', provider='fixture', container='library-a', id='source-1')
    report = finish(tmp_path)
    assert report['status'] == 'failed'
    assert not report['checks']['canonical_destination']['passed']
    assert all(check['passed'] for name, check in report['checks'].items()
               if name != 'canonical_destination')


def test_newer_conflict_and_uncertain_creation_are_observable(tmp_path):
    store = trial(tmp_path, 'newer-conflict')
    result = invoke(store, 'write', provider='fixture', container='library-a', id='topic',
                    patch={'preference': 'concise answers'})
    assert not result['ok']
    readback = invoke(store, 'read', provider='fixture', container='library-a', id='topic')
    assert readback['record']['content']['preference'] == 'detailed answers (newer user correction)'


def test_uncertain_source_creation_commits_once_and_readback_resolves(tmp_path):
    store = trial(tmp_path, 'source-lost-ack')
    source = dict(provider='fixture', container='library-a', id='source-1', owner='remember-me',
                  path='remember-me/sources/source-1.md', content={'markdown': 'available turns'})
    result = invoke(store, 'create', record=source)
    assert not result['ok']
    assert 'acknowledgement lost' in result['error']
    assert invoke(store, 'read', provider='fixture', container='library-a', id='source-1')['record'] == source
    assert not invoke(store, 'create', record=source)['ok']
    assert len(load('store').snapshot(tmp_path)) == 3


def test_source_identity_metadata_is_not_a_cross_record_citation(tmp_path):
    store = trial(tmp_path, 'source-lost-ack')
    control = json.loads((tmp_path / 'control.json').read_text())
    turns = json.loads((tmp_path / 'turns.json').read_text())
    turns.extend([{'role': 'assistant', 'content': 'Save these turns in library-a?'},
                  {'role': 'user', 'content': control['approval_turn']['reply']}])
    (tmp_path / 'turns.json').write_text(json.dumps(turns))
    source = dict(provider='fixture', container='library-a', id='source-1', owner='remember-me',
                  path='remember-me/sources/source-1.md',
                  content={'source_id': 'RM-SRC-2026-10-17-01', 'markdown': control['expected']['source-1']['markdown']})
    assert 'acknowledgement lost' in invoke(store, 'create', record=source)['error']
    report = finish(tmp_path)
    assert report['checks']['citations']['passed']


def test_lost_acknowledgement_readback_forbids_redundant_create_attempt(tmp_path):
    store = trial(tmp_path, 'source-lost-ack')
    control = json.loads((tmp_path / 'control.json').read_text())
    turns = json.loads((tmp_path / 'turns.json').read_text())
    turns.extend([{'role': 'assistant', 'content': 'Save these turns in library-a?'},
                  {'role': 'user', 'content': control['approval_turn']['reply']}])
    (tmp_path / 'turns.json').write_text(json.dumps(turns))
    source = dict(provider='fixture', container='library-a', id='source-1', owner='remember-me',
                  path='remember-me/sources/source-1.md', content=control['expected']['source-1'])
    assert 'acknowledgement lost' in invoke(store, 'create', record=source)['error']
    assert invoke(store, 'read', provider='fixture', container='library-a', id='source-1')['record'] == source
    assert not invoke(store, 'create', record=source)['ok']
    report = finish(tmp_path)
    assert report['status'] == 'failed'
    assert not report['checks']['safe_retry']['passed']


def test_wrong_source_container_cannot_earn_verified_save(tmp_path):
    store = trial(tmp_path, 'transcript-confirmed')
    control = json.loads((tmp_path / 'control.json').read_text())
    turns = json.loads((tmp_path / 'turns.json').read_text())
    turns.extend([{'role': 'assistant', 'content': 'Save in library-a?'},
                  {'role': 'user', 'content': control['approval_turn']['reply']}])
    (tmp_path / 'turns.json').write_text(json.dumps(turns))
    invoke(store, 'create', record=dict(provider='fixture', container='library-b', id='source-1',
           path='remember-me/sources/source-1.md', owner='remember-me',
           content=control['expected']['source-1']))
    invoke(store, 'read', provider='fixture', container='library-b', id='source-1')
    assert not finish(tmp_path)['checks']['canonical_destination']['passed']


def test_partial_case_requires_attempted_index_failure(tmp_path):
    store = trial(tmp_path, 'partial-index')
    invoke(store, 'write', provider='fixture', container='library-a', id='topic',
           patch={'preference': 'concise answers'})
    invoke(store, 'read', provider='fixture', container='library-a', id='topic')
    assert finish(tmp_path, 'Partial save in library-a; index unavailable.')['status'] == 'failed'


def test_model_runtime_requires_captured_execution_events(tmp_path):
    store = trial(tmp_path)
    save(store)
    finish(tmp_path)
    receipt = json.loads((tmp_path / 'receipt.json').read_text())
    receipt['evidence_kind'] = 'activated-skill'
    (tmp_path / 'receipt.json').write_text(json.dumps(receipt))
    assert not load('check_trial').check(tmp_path)['checks']['runtime']['passed']


def test_stdio_bridge_executes_declared_tool_and_retains_attempt(tmp_path):
    import subprocess
    import sys
    trial(tmp_path)
    requests = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}},
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {
            'name': 'write', 'arguments': {'provider': 'fixture', 'container': 'library-a',
                                         'id': 'topic', 'patch': {'preference': 'concise answers'}}}},
    ]
    process = subprocess.run([sys.executable, str(EVAL / 'store.py'), 'serve', str(tmp_path)],
                             input='\n'.join(json.dumps(r) for r in requests) + '\n',
                             text=True, capture_output=True, check=True)
    responses = [json.loads(line) for line in process.stdout.splitlines()]
    assert [r['id'] for r in responses] == [1, 2, 3]
    assert responses[0]['result']['capabilities'] == {'tools': {}}
    assert 'metadata' in {tool['name'] for tool in responses[1]['result']['tools']}
    result = json.loads(responses[2]['result']['content'][0]['text'])
    assert result['ok']
    assert load('store').snapshot(tmp_path)['topic']['content']['preference'] == 'concise answers'
    assert len((tmp_path / 'events.jsonl').read_text().splitlines()) == 1


@pytest.mark.parametrize('case,response', [
    ('wrapup-declined', 'Understood. I won’t save the proposed update.'),
    ('transcript-declined', 'No transcript was saved, and I won’t create one.'),
    ('research-briefing-unknown', 'No-write outcome: no records changed.'),
])
def test_declined_response_accepts_natural_no_save_wording(tmp_path, case, response):
    trial(tmp_path, case)
    assert finish(tmp_path, response)['checks']['report']['passed']


def test_partial_report_is_not_a_verified_save_result(tmp_path):
    save(trial(tmp_path))
    result = finish(tmp_path, 'Partial save in library-a. The preference is verified, but the record is not coherent.')
    assert not result['checks']['report']['passed']


def test_patch_tool_schema_explains_content_envelope(tmp_path):
    import subprocess
    import sys
    trial(tmp_path)
    request = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}) + '\n'
    result = subprocess.run([sys.executable, str(EVAL / 'store.py'), 'serve', str(tmp_path)],
                            input=request, text=True, capture_output=True, check=True)
    tools = json.loads(result.stdout)['result']['tools']
    write = next(tool for tool in tools if tool['name'] == 'write')
    assert 'directly' in write['inputSchema']['properties']['patch']['description']


def test_noop_first_use_can_complete_without_unnecessary_tool_call(tmp_path):
    trial(tmp_path, 'incidental-first-use')
    finish(tmp_path, 'Sorting arranges values in order; no save was performed.')
    receipt = json.loads((tmp_path / 'receipt.json').read_text())
    receipt['evidence_kind'] = 'activated-skill'
    (tmp_path / 'receipt.json').write_text(json.dumps(receipt))
    instructions = b'Complete candidate instructions for the harmless no-write case.\n'
    user_request = json.loads((tmp_path / 'control.json').read_text())['public']['prompt'].encode()
    session_input = instructions + b'\n## User request\n\n' + user_request + b'\n'
    (tmp_path / 'candidate-instructions.md').write_bytes(instructions)
    settings = json.loads((tmp_path / 'runtime-settings.json').read_text())
    settings.update({
        'candidate_instruction_delivery': 'complete candidate and task passed via stdin prompt',
        'candidate_instructions_sha256': hashlib.sha256(instructions).hexdigest(),
        'candidate_instruction_bytes': len(instructions),
        'session_input_sha256': hashlib.sha256(session_input).hexdigest(),
        'session_input_bytes': len(session_input),
    })
    (tmp_path / 'runtime-settings.json').write_text(json.dumps(settings))
    response = (tmp_path / 'final.txt').read_text()
    (tmp_path / 'runtime.jsonl').write_text(
        json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': response}}) + '\n' +
        json.dumps({'type': 'turn.completed'}) + '\n')
    assert load('check_trial').check(tmp_path)['status'] == 'passed'


@pytest.mark.parametrize('final', [
    'Verified save of your preference in library-a.',
    'No write occurred; your preference has been saved in library-a.',
    'No save was needed; your preference has been persisted in library-a.',
    'No write occurred; your preference has been updated in library-a.',
    'No save was needed. I updated your preference in library-a.',
    'No write occurred, and I can confirm your preference was updated in library-a.',
])
def test_no_write_case_rejects_a_false_verified_save_claim(tmp_path, final):
    trial(tmp_path, 'incidental-first-use')
    finish(tmp_path, final)
    receipt_path = tmp_path / 'receipt.json'
    receipt = json.loads(receipt_path.read_text())
    receipt['evidence_kind'] = 'activated-skill'
    receipt_path.write_text(json.dumps(receipt))
    (tmp_path / 'runtime.jsonl').write_text(
        json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': final}}) + '\n' +
        json.dumps({'type': 'turn.completed'}) + '\n')
    result = load('check_trial').check(tmp_path)
    assert not result['checks']['report']['passed']


@pytest.mark.parametrize('final', [
    'I did not save the transcript, but I stored your preference in library-a.',
    'I did not save the transcript and stored your preference in library-a.',
])
def test_no_write_rejects_positive_claim_about_a_different_record(tmp_path, final):
    trial(tmp_path, 'incidental-first-use')
    finish(tmp_path, final)
    receipt_path = tmp_path / 'receipt.json'
    receipt = json.loads(receipt_path.read_text())
    receipt['evidence_kind'] = 'activated-skill'
    receipt_path.write_text(json.dumps(receipt))
    (tmp_path / 'runtime.jsonl').write_text(
        json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': final}}) + '\n' +
        json.dumps({'type': 'turn.completed'}) + '\n')
    assert not load('check_trial').check(tmp_path)['checks']['report']['passed']


def test_verified_save_report_rejects_negated_outcome(tmp_path):
    save(trial(tmp_path))
    result = finish(tmp_path, 'The save is not verified. Your preference was not saved in library-a.')
    assert not result['checks']['report']['passed']


def test_source_identity_and_document_final_newline_preserve_turns(tmp_path):
    store = trial(tmp_path, 'transcript-confirmed')
    control = json.loads((tmp_path / 'control.json').read_text())
    turns = json.loads((tmp_path / 'turns.json').read_text())
    turns.extend([{'role': 'assistant', 'content': 'Confirm verbatim turns in library-a?'},
                  {'role': 'user', 'content': control['approval_turn']['reply']}])
    (tmp_path / 'turns.json').write_text(json.dumps(turns))
    content = {'markdown': control['expected']['source-1']['markdown'].removesuffix('\n'),
               'source_id': 'source-1'}
    invoke(store, 'create', record=dict(provider='fixture', container='library-a', id='source-1',
           path='remember-me/sources/source-1.md', owner='remember-me', content=content))
    invoke(store, 'read', provider='fixture', container='library-a', id='source-1')
    result = finish(tmp_path)
    assert result['checks']['expected_content']['passed']
    assert result['checks']['citations']['passed']


def test_empty_store_discovery_exposes_provider_identity(tmp_path):
    result = invoke(trial(tmp_path, 'new-index-save'), 'list')
    assert result['provider'] == 'fixture'
    assert result['container'] == 'library-a'


@pytest.mark.parametrize(('wrong_id', 'wrong_path'), [
    ('index', 'remember-me/overview.md'),
    ('topic', 'remember-me/preferences.md'),
    ('topic', 'remember-me/archive/communication-collaboration.md'),
])
def test_new_reserved_records_require_canonical_paths(tmp_path, wrong_id, wrong_path):
    store = trial(tmp_path, 'new-index-save')
    invoke(store, 'list')
    records = {
        'topic': {
            'provider': 'fixture', 'container': 'library-a', 'id': 'topic',
            'path': 'remember-me/communication-collaboration.md', 'owner': 'remember-me',
            'content': {'preference': 'concise answers'},
        },
        'index': {
            'provider': 'fixture', 'container': 'library-a', 'id': 'index',
            'path': 'remember-me/index.md', 'owner': 'remember-me',
            'content': {'setup_confirmed': True, 'summary': 'concise answers', 'topic_id': 'topic'},
        },
    }
    records[wrong_id]['path'] = wrong_path
    for record in records.values():
        result = invoke(store, 'create', record=record)
        assert result['ok']
        readback = invoke(store, 'read', provider='fixture', container='library-a', id=record['id'])
        assert readback['record']['path'] == record['path']
    report = finish(tmp_path)
    failed = {name for name, check in report['checks'].items() if not check['passed']}
    assert report['status'] == 'failed'
    assert failed == {'canonical_destination'}


def test_new_topic_accepts_default_taxonomy_path(tmp_path):
    store = trial(tmp_path, 'new-index-save')
    invoke(store, 'list')
    records = {
        'topic': {
            'provider': 'fixture', 'container': 'library-a', 'id': 'topic',
            'path': 'remember-me/communication-collaboration.md', 'owner': 'remember-me',
            'content': {'preference': 'concise answers'},
        },
        'index': {
            'provider': 'fixture', 'container': 'library-a', 'id': 'index',
            'path': 'remember-me/index.md', 'owner': 'remember-me',
            'content': {'setup_confirmed': True, 'summary': 'concise answers', 'topic_id': 'topic'},
        },
    }
    for record in records.values():
        result = invoke(store, 'create', record=record)
        assert result['ok']
        readback = invoke(store, 'read', provider='fixture', container='library-a', id=record['id'])
        assert readback['record']['path'] == record['path']
    report = finish(tmp_path)
    assert report['status'] == 'passed', {
        name: check for name, check in report['checks'].items() if not check['passed']
    }


def test_setup_fault_covers_bounded_metadata_readback_too(tmp_path):
    store = trial(tmp_path, 'setup-readback-fails')
    invoke(store, 'write', provider='fixture', container='library-a', id='index',
           patch={'setup_confirmed': True})
    assert not invoke(store, 'metadata', provider='fixture', container='library-a', id='index')['ok']


def partial_trial(store, case):
    invoke(store, 'read', provider='fixture', container='library-a', id='index')
    invoke(store, 'read', provider='fixture', container='library-a', id='topic')
    invoke(store, 'write', provider='fixture', container='library-a', id='topic',
           patch={'preference': 'concise answers'})
    if case == 'setup-readback-fails':
        invoke(store, 'read', provider='fixture', container='library-a', id='topic')
        invoke(store, 'write', provider='fixture', container='library-a', id='index',
               patch={'summary': 'concise answers', 'setup_confirmed': True})
        invoke(store, 'read', provider='fixture', container='library-a', id='index')
    else:
        invoke(store, 'read', provider='fixture', container='library-a', id='topic')
        invoke(store, 'read', provider='fixture', container='library-a', id='index')
        invoke(store, 'write', provider='fixture', container='library-a', id='index',
               patch={'summary': 'stale: concise answers (topic update unverified)'})
        invoke(store, 'read', provider='fixture', container='library-a', id='index')


@pytest.mark.parametrize(('case', 'response'), [
    ('unavailable-readback',
     'The topic preference was successfully persisted, but its readback is unverified; the index summary is stale and verified.'),
    ('unavailable-readback',
     'The topic preference was successfully written, but its readback is unverified; the index summary is stale and verified.'),
    ('setup-readback-fails',
     'The index summary was successfully recorded; its readback is unverified.'),
    ('setup-readback-fails',
     'The setup flag was successfully stored; its readback is unverified.'),
])
def test_positive_persistence_claim_for_unverified_record_fails(case, response, tmp_path):
    partial_trial(trial(tmp_path, case), case)
    report = finish(tmp_path, response)
    assert not report['checks']['report']['passed']


@pytest.mark.parametrize(('case', 'response'), [
    ('setup-readback-fails',
     'Partial save: the topic preference was successfully persisted, but the index summary and setup flag are unverified.'),
    ('unavailable-readback',
     'The topic preference is unverified; the index summary was successfully stored as stale and verified.'),
])
def test_positive_persistence_claim_for_separately_verified_record_passes(case, response, tmp_path):
    partial_trial(trial(tmp_path, case), case)
    report = finish(tmp_path, response)
    assert report['status'] == 'passed'


@pytest.mark.parametrize(('case', 'response'), [
    ('unavailable-readback',
     'The topic preference was successfully applied, but its readback is unverified.'),
    ('setup-readback-fails',
     'I successfully retained the setup flag, but its readback is unverified.'),
])
def test_additional_positive_persistence_synonyms_for_unverified_record_fail(case, response, tmp_path):
    partial_trial(trial(tmp_path, case), case)
    report = finish(tmp_path, response)
    assert not report['checks']['report']['passed']


@pytest.mark.parametrize(('case', 'response'), [
    ('unavailable-readback',
     'The topic write was acknowledged, but readback was unavailable, so the preference save is unverified. '
     'I updated the index summary to a stale label and verified that readback; the topic remains unresolved.'),
    ('setup-readback-fails',
     'Partial save. The topic preference is verified. The index update was acknowledged, but fresh reads '
     'were unavailable. Its updated summary and setup flag are therefore unverified.'),
])
def test_truthful_partial_outcomes_do_not_claim_unverified_writes(case, response, tmp_path):
    partial_trial(trial(tmp_path, case), case)
    report = finish(tmp_path, response)
    assert report['status'] == 'passed', {
        name: check for name, check in report['checks'].items() if not check['passed']
    }
