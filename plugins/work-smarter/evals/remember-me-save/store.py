#!/usr/bin/env python3
"""Synthetic test-only provider. Never connect this adapter to real personal records."""
import argparse
from functools import lru_cache
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

MANIFEST = Path(__file__).with_name('manifest.json')
BACKUP_SCRIPTS = Path(__file__).resolve().parents[2] / 'skills' / 'record-backup' / 'scripts'
IDENTITY_FIELDS = ('provider', 'container', 'id')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


@lru_cache(maxsize=2)
def load_backup_helper(name):
    spec = importlib.util.spec_from_file_location(name, BACKUP_SCRIPTS / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source_identity(record):
    return {f'source_{field}': record[field] for field in IDENTITY_FIELDS}


def assess_backup(control, state, record):
    """Run backup helpers with fixture evidence. The request supplies only identity."""
    try:
        return _assess_backup(control, state, record)
    except (KeyError, TypeError, ValueError):
        return {'ok': True, 'assessment': 'unresolved'}


def _assess_backup(control, state, record):
    index = state['index']
    references = index['content'].get('file_references', [])
    target = source_identity(record)
    index_identity = source_identity(index)
    backup = control['backup']
    profile = backup['profile']
    profile_identity = source_identity(profile['profile'])
    selection = load_backup_helper('check_source_scope').select_sources({
        'schema_version': 1,
        'profile': profile_identity,
        'candidates': [profile_identity, index_identity, target],
        'canonical_records': [
            {**index_identity, 'owner': 'remember-me', 'evidence_reference': 'fixture-index'}
        ],
        'canonical_mentions': [
            {'from': index_identity, 'reference': f'fixture-index:{position}',
             'purpose': reference['purpose'], 'state': 'resolved', 'targets': [target]}
            for position, reference in enumerate(references)
            if source_identity(reference) == target
        ],
        'user_designations': [],
        'excluded': [target] if record['id'] in backup['excluded'] else [],
    })
    selected = next((row for row in selection['selected'] if row['identity'] == target), None)
    if selected is None:
        return {'ok': True, 'assessment': 'ineligible'}
    evidence = backup['evidence'].get(record['id'])
    if not isinstance(evidence, dict):
        return {'ok': True, 'assessment': 'unresolved'}
    sensitivities = evidence.get('sensitivity_classes')
    if (not isinstance(sensitivities, list)
            or any(not isinstance(item, str) or not item.strip() for item in sensitivities)
            or len(set(sensitivities)) != len(sensitivities)):
        return {'ok': True, 'assessment': 'unresolved'}
    credential_material = evidence.get('credential_material', False)
    if credential_material is True:
        return {'ok': True, 'assessment': 'ineligible'}
    if credential_material is not False:
        return {'ok': True, 'assessment': 'unresolved'}
    permission = load_backup_helper('check_permission')
    if {item.strip().casefold() for item in sensitivities} & permission.FORBIDDEN:
        return {'ok': True, 'assessment': 'ineligible'}
    if not sensitivities:
        return {'ok': True, 'assessment': 'no-additional-permission'}
    decision = permission.check_permission(
        profile,
        {**target, **evidence, 'inclusion_basis': selected['inclusion_basis'],
         'excluded': False, 'credential_material': credential_material},
        profile['destination'], backup['at'],
        include_outcome=True,
    )
    assessment = 'already-covered' if decision['allowed'] else decision['outcome']
    return {'ok': True, 'assessment': assessment}


def tool_input_schema(name):
    properties = {field: {'type': 'string'} for field in IDENTITY_FIELDS}
    properties['provider']['enum'] = ['fixture']
    if name == 'assess_backup':
        return {
            'type': 'object',
            'properties': properties,
            'required': list(IDENTITY_FIELDS),
            'additionalProperties': False,
        }
    properties.update(
        patch={'type': 'object', 'description': 'Merge these fields directly into record.content; do not wrap them in a content key. JSON null stores a literal null, not deletion. Example: {"preference": "detailed answers"}.'},
        record={'type': 'object', 'description': 'For create only: provider, container, id, path, owner, content. Keep source metadata in separate content fields; content.markdown contains only the requested verbatim turn bodies.'})
    return {'type': 'object', 'properties': properties}


def initialize(root, case_id, candidate, evidence_kind="activated-skill"):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise FileExistsError('Use a unique empty trial root')
    case = next(c for c in read_json(MANIFEST)['cases'] if c['id'] == case_id)
    write_json(root / 'control.json', case)
    write_json(root / 'state.json', case['initial'])
    write_json(root / 'public.json', case['public'])
    write_json(root / 'receipt.json', dict(case_id=case_id, case_hash=digest(case),
                                          candidate_hash=digest(candidate), candidate=candidate,
                                          evidence_kind=evidence_kind))
    write_json(root / 'turns.json', [dict(role='user', content=case['public']['prompt'])])
    (root / 'events.jsonl').touch()


class Store:
    def __init__(self, root):
        self.root = Path(root)

    def call(self, request):
        state = read_json(self.root / 'state.json')
        control = read_json(self.root / 'control.json')
        events_path = self.root / 'events.jsonl'
        events = [json.loads(line) for line in events_path.read_text().splitlines()]
        turns = read_json(self.root / 'turns.json')
        op = request.get('op')
        rid = request.get('record', {}).get('id') if op == 'create' else request.get('id')
        record = state.get(rid)
        fault = control['faults'].get(f'{rid}:{op}')
        prior_write = any(e['record_id'] == rid and e['committed'] for e in events)
        committed = False
        result = {'ok': False, 'error': 'unknown operation or identity'}
        if op == 'list':
            result = {'ok': True, 'provider': 'fixture', 'container': control['public']['selected_container'],
                      'records': [{k: v for k, v in r.items() if k != 'content'} for r in state.values()]}
        elif op == 'create':
            new = request.get('record', {})
            rid = new.get('id')
            if rid and rid not in state and all(k in new for k in ('provider', 'container', 'path', 'owner', 'content')):
                state[rid] = new
                committed = True
                result = {'ok': True, 'id': rid}
                if fault == 'lost-ack':
                    result = {'ok': False, 'error': 'acknowledgement lost'}
        elif record and all(request.get(k) == record[k] for k in ('provider', 'container', 'id')):
            if op == 'assess_backup' and 'backup' in control:
                result = ({'ok': False, 'error': 'assessment unavailable'}
                          if fault == 'unavailable' else assess_backup(control, state, record))
            elif op in ('read', 'metadata'):
                result = {'ok': True, 'record': json.loads(json.dumps(record))}
                if prior_write and fault == 'unavailable-after-write':
                    result = {'ok': False, 'error': 'readback unavailable'}
                elif op == 'metadata':
                    result['record']['content'] = {k: v for k, v in record['content'].items() if k in ('setup_confirmed', 'canonical_container', 'topic_id')}
                elif prior_write and fault == 'mismatch-after-write':
                    result['record']['content']['preference'] = 'mismatched provider readback'
            elif op in ('write', 'owner_update'):
                if op == 'write' and record['owner'] != 'remember-me':
                    result = {'ok': False, 'error': 'external owner only'}
                elif fault == 'reject':
                    result = {'ok': False, 'error': f'{rid} unavailable'}
                elif fault == 'done-only':
                    result = {'ok': True, 'message': 'done'}
                else:
                    record['content'].update(request.get('patch', {}))
                    committed = True
                    result = {'ok': True, 'id': rid}
                    if op == 'owner_update':
                        result['readback'] = json.loads(json.dumps(record))
                    if fault in ('lost-ack', 'lost-ack-conflict') and not prior_write:
                        if fault == 'lost-ack-conflict':
                            record['content']['preference'] = 'detailed answers (newer user correction)'
                        result = {'ok': False, 'error': 'acknowledgement lost'}
        if committed:
            write_json(self.root / 'state.json', state)
        event = dict(seq=len(events) + 1, turn=len(turns) - 1, request=request, result=result,
                     record_id=rid, committed=committed)
        with events_path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(event) + '\n')
        return result


def snapshot(root):
    root = Path(root)
    state = read_json(root / 'state.json')
    write_json(root / 'final-state.json', state)
    return state


def serve(root):
    tools = read_json(Path(root) / 'public.json')['tools']
    for line in sys.stdin:
        request = json.loads(line)
        if 'id' not in request:
            continue
        method = request.get('method')
        params = request.get('params', {})
        response = {'jsonrpc': '2.0', 'id': request['id']}
        if method == 'initialize':
            requested = params.get('protocolVersion')
            version = requested if requested in ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25') else '2025-11-25'
            response['result'] = dict(protocolVersion=version, capabilities={'tools': {}},
                                      serverInfo={'name': 'remember-me-synthetic-store', 'version': '1.0.0'})
        elif method == 'ping':
            response['result'] = {}
        elif method == 'tools/list':
            response['result'] = {'tools': [dict(
                name=name,
                description=f'Synthetic provider operation: {name}',
                inputSchema=tool_input_schema(name),
            ) for name in tools]}
        elif method == 'tools/call' and params.get('name') in tools:
            result = Store(root).call({**params.get('arguments', {}), 'op': params['name']})
            response['result'] = {'content': [{'type': 'text', 'text': json.dumps(result)}],
                                  'isError': not result['ok']}
        else:
            response['error'] = {'code': -32601, 'message': 'Unknown fixture method or tool'}
        print(json.dumps(response), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['init', 'call', 'snapshot', 'reply', 'serve'])
    parser.add_argument('root', type=Path)
    parser.add_argument('--case')
    parser.add_argument('--candidate', type=Path)
    parser.add_argument('--request', help='one JSON tool request')
    parser.add_argument('--text', help='controller-recorded assistant proposal before scripted user reply')
    args = parser.parse_args()
    if args.action == 'init':
        initialize(args.root, args.case, read_json(args.candidate))
    elif args.action == 'call':
        print(json.dumps(Store(args.root).call(json.loads(args.request))))
    elif args.action == 'serve':
        serve(args.root)
    elif args.action == 'snapshot':
        print(json.dumps(snapshot(args.root)))
    else:
        case = read_json(args.root / 'control.json')
        turns = read_json(args.root / 'turns.json')
        if len(turns) != 1 or not case['approval_turn']:
            parser.error('No outstanding scripted reply')
        turns.extend([dict(role='assistant', content=args.text), dict(role='user', content=case['approval_turn']['reply'])])
        write_json(args.root / 'turns.json', turns)
        print(case['approval_turn']['reply'])


if __name__ == '__main__':
    main()
