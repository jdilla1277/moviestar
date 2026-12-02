"""Design assertions against canned projections, not engine/persistence tests."""
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).parent

def invoke(*args):
    result = subprocess.run([sys.executable, str(HERE / 'surface.py'), *args], capture_output=True, text=True)
    return result.returncode, json.loads(result.stdout)

def response(*args):
    code, data = invoke(*args)
    assert code == 0, data
    assert data['mock'] is True
    return data['response']

def show(fixture='joined'):
    return response('show', '--fixture', fixture)['state']

def validate(name):
    return response('validate', '--request', str(HERE / 'requests' / (name + '.json')))

def apply(name):
    return response('apply', '--request', str(HERE / 'requests' / (name + '.json')), '--idempotency-key', 'design-review')

def test_repeated_source_has_distinct_occurrences_and_cut_spans_are_one_clip():
    state = show()
    assert [c['source_id'] for c in state['clips']] == ['a', 'b', 'c', 'a']
    assert len({c['clip_id'] for c in state['clips']}) == 4
    assert state['clips'][0]['source_spans_ms'] == [[15000, 20000], [25000, 30000]]
    assert state['clips'][0]['duration_ms'] == 10000

def test_reorder_keeps_group_and_fixed_dialogue_anchor():
    before = show()
    proposed = validate('reorder')['projected_state']
    assert [c['clip_id'] for c in proposed['clips']] == ['clip_b', 'clip_a_open', 'clip_c', 'clip_a_close']
    assert {c['clip_id']: c['source_spans_ms'] for c in proposed['clips']} == {c['clip_id']: c['source_spans_ms'] for c in before['clips']}
    assert proposed['clips'][1]['result_range_ms'] == [4000, 14000]
    assert proposed['dialogue'] == before['dialogue']

def test_shortening_end_does_not_reanchor_or_stop_continuous_dialogue():
    state = validate('shorten')['projected_state']
    assert state['clips'][0]['clip_id'] == 'clip_a_open'
    assert state['clips'][0]['source_spans_ms'] == [[15000, 18000]]
    assert state['dialogue']['source_anchor_ms'] == 15000
    assert state['dialogue']['source_spans_ms'] == [[15000, 20000], [25000, 33000]]
    assert state['duration_ms'] == 13000

def test_start_change_requires_explicit_audio_decision():
    code, data = invoke('validate', '--request', str(HERE / 'requests/retarget-missing.json'))
    assert code == 1
    r = data['response']
    assert r['error']['code'] == 'dialogue_anchor_decision_required'
    assert r['error']['details']['choices'] == ['keep', 'reanchor', 'per_clip']
    assert r['effects'] == {'state_writes': 0, 'command_entries': 0, 'render_jobs': 0, 'usage_events': 0}
    assert r['error']['retryable'] is False and r['request_id']

def test_keep_and_reanchor_are_distinguishable_before_save():
    keep = validate('retarget-keep')['projected_state']
    move = validate('retarget-reanchor')['projected_state']
    assert keep['clips'] == move['clips']
    assert keep['dialogue']['source_anchor_ms'] == 15000
    assert move['dialogue']['source_anchor_ms'] == 16000
    assert keep['dialogue']['source_spans_ms'] != move['dialogue']['source_spans_ms']

def test_removal_cannot_choose_another_occurrence_implicitly():
    code, data = invoke('validate', '--request', str(HERE / 'requests/remove-missing.json'))
    assert code == 1 and data['response']['error']['code'] == 'dialogue_anchor_removed'
    state = validate('remove-reanchor')['projected_state']
    assert state['dialogue']['anchor_clip_id'] == 'clip_a_close'
    assert state['dialogue']['source_anchor_ms'] == 50000
    assert state['dialogue']['result_anchor_ms'] == 0
    assert validate('remove-per-clip')['projected_state']['dialogue']['mode'] == 'per_clip'

def test_duplicate_assigns_a_new_identity_to_all_copied_spans():
    state = validate('duplicate')['projected_state']
    old, new = state['clips'][0], state['clips'][-1]
    assert old['clip_id'] != new['clip_id']
    assert old['source_spans_ms'] == new['source_spans_ms']
    assert len({c['clip_id'] for c in state['clips']}) == 5

def test_undo_restores_ids_grouping_audio_and_order_together():
    for name in ['undo-reorder', 'undo-remove', 'undo-retarget']:
        state = apply(name)['state']
        expected = show()
        for key in ['clips', 'dialogue', 'duration_ms']:
            assert state[key] == expected[key]
        assert state['undo_remaining'] == expected['undo_remaining']
        assert state['state_id'] != expected['state_id']

def test_validation_and_reads_do_not_mutate_fixture_and_candidate_undo_is_explicit():
    before = show()
    candidate = validate('reorder')
    assert show() == before
    assert candidate['current_state_id'] == before['state_id']
    assert candidate['current_undo_remaining'] == before['undo_remaining']
    assert candidate['undo_remaining_if_committed'] == before['undo_remaining'] + 1
    assert all(v == 0 for v in candidate['effects'].values())

def test_legacy_read_does_not_invent_ids_or_infer_grouping():
    legacy = show('legacy')
    assert all(c['clip_id'] is None for c in legacy['clips'])
    adopted = validate('adopt-ids')['projected_state']
    assert len(adopted['clips']) == len(legacy['clips']) == 5
    assert adopted['clips'][0]['clip_id'] != adopted['clips'][1]['clip_id']
    assert show('legacy') == legacy
    restored = apply('undo-adopt')['state']
    assert restored['clips'] == legacy['clips'] and restored['dialogue'] == legacy['dialogue']

def test_same_projection_across_proposed_transports():
    out = [response('--surface', s, 'validate', '--request', str(HERE / 'requests/reorder.json')) for s in ['local', 'api', 'mcp']]
    assert out[0] == out[1] == out[2]

def test_canned_noop_has_no_command_entry():
    r = apply('noop')
    assert r['status'] == 'unchanged' and r['changes'] is False
    assert r['state'] == show()
    assert all(v == 0 for v in r['effects'].values())

def test_unknown_request_fails_as_mock_limit_without_execution(tmp_path):
    file = tmp_path / 'unknown.json'
    file.write_text(json.dumps({'operation': {'type': 'split'}}))
    code, data = invoke('validate', '--request', str(file))
    assert code == 1 and data['response']['error']['code'] == 'mock_request_not_modelled'
    assert data['response']['error']['details']['production_validation'] is False

def test_bad_keys_do_not_emit_a_canned_commit():
    for key in ['', 'a b', 'é', 'x' * 129]:
        code, data = invoke('apply', '--request', str(HERE / 'requests/reorder.json'), '--idempotency-key', key)
        assert code == 1 and data['response']['error']['code'] == 'invalid_request'
        assert all(v == 0 for v in data['response']['effects'].values())

def test_initial_selection_projects_one_group_for_cut_crossing():
    r = validate('assemble')
    assert r['projected_state']['clips'][0]['source_spans_ms'] == [[15000, 20000], [25000, 30000]]
    assert [c['source_id'] for c in r['projected_state']['clips']] == ['a', 'b', 'c', 'a']
    assert show('sources_only')['clips'] == []

def test_every_authored_fixture_has_coherent_ranges_and_audio_coverage():
    fixtures = json.loads((HERE / 'fixtures.json').read_text())
    for state in fixtures['states'].values():
        if not state['clips']:
            continue
        pos = 0
        for clip in state['clips']:
            duration = sum(b - a for a, b in clip['source_spans_ms'])
            assert duration == clip['duration_ms'] > 0
            assert clip['result_range_ms'] == [pos, pos + duration]
            pos += duration
        assert pos == state['duration_ms']
        if state['dialogue']['mode'] == 'continuous':
            route = state['dialogue']
            assert sum(b - a for a, b in route['source_spans_ms']) == pos
            assert route['source_anchor_ms'] == route['source_spans_ms'][0][0]
            assert any(c['clip_id'] == route['anchor_clip_id'] for c in state['clips'])

def test_missing_request_is_actionable_json(tmp_path):
    code, data = invoke('validate', '--request', str(tmp_path / 'missing.json'))
    assert code == 1 and data['response']['error']['code'] == 'invalid_request'

def test_dry_run_does_not_promise_a_committed_state_id():
    assert 'state_id' not in validate('duplicate')['projected_state']

def test_local_does_not_require_a_cloud_retry_key_but_remote_does():
    args = ['apply', '--request', str(HERE / 'requests/reorder.json')]
    assert response(*args)['status'] == 'committed'
    code, data = invoke('--surface', 'api', *args)
    assert code == 1 and data['response']['error']['code'] == 'invalid_request'

def test_retry_key_boundary_lengths_are_accepted():
    for key in ['a', 'x' * 128]:
        assert response('--surface', 'api', 'apply', '--request', str(HERE / 'requests/reorder.json'), '--idempotency-key', key)['status'] == 'committed'

def test_source_only_read_explains_edited_source_clock():
    sources = show('sources_only')['sources']
    a = next(s for s in sources if s['source_id'] == 'a')
    assert a['retained_source_spans_ms'] == [[15000, 20000], [25000, 60000]]
    assert a['result_duration_ms'] == sum(b - a for a, b in a['retained_source_spans_ms'])

def test_errors_have_structured_repairs_and_success_has_next_step():
    for name in ['retarget-missing', 'remove-missing', 'remove-keep']:
        code, data = invoke('validate', '--request', str(HERE / 'requests' / (name + '.json')))
        details = data['response']['error']['details']
        assert code == 1 and details['operation_patches'] and details['next_commands']
        assert details['operation_patches'][0]['dialogue']['decision'] in details['choices']
    assert 'hint' in validate('reorder') and 'hint' in apply('reorder')

def test_help_teaches_clocks_snapshots_and_dialogue_decisions():
    for command in ['validate', 'apply']:
        out = subprocess.run([sys.executable, str(HERE / 'surface.py'), command, '--help'], capture_output=True, text=True, check=True).stdout
        out = ' '.join(out.split())
        for text in ['source_result', 'clip_id', 'result time0', 'reanchor']:
            assert text in out

def test_removing_anchor_and_explicit_keep_is_rejected():
    code, data = invoke('validate', '--request', str(HERE / 'requests/remove-keep.json'))
    assert code == 1 and data['response']['error']['code'] == 'dialogue_anchor_removed'

def test_explicit_per_clip_start_change_preserves_picture_selection():
    assert validate('retarget-per-clip')['projected_state']['clips'] == validate('retarget-keep')['projected_state']['clips']
    assert validate('retarget-per-clip')['projected_state']['dialogue']['mode'] == 'per_clip'

def test_extension_cannot_silently_pad_repeat_or_use_newer_dialogue():
    code, data = invoke('validate', '--request', str(HERE / 'requests/extend-too-far.json'))
    assert code == 1 and data['response']['error']['code'] == 'dialogue_coverage_insufficient'
    assert data['response']['error']['details'] == {'required_ms': 50000, 'available_ms': 40000}
    assert all(v == 0 for v in data['response']['effects'].values())


def test_retarget_recovery_includes_every_modelled_decision():
    _, data = invoke('validate', '--request', str(HERE / 'requests/retarget-missing.json'))
    assert any('retarget-per-clip.json' in c for c in data['response']['error']['details']['next_commands'])
