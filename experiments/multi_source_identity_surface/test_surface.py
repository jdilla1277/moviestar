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
    return response('validate', '--request', str(HERE / 'requests' / (name + '.json')), '--details')

def apply(name):
    return response('apply', '--request', str(HERE / 'requests' / (name + '.json')), '--idempotency-key', 'design-review', '--details')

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
            if route['anchor_binding'] == 'source_snapshot':
                assert route['anchor_clip_id'] is None and route['anchor_origin_clip_id']
            else:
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


def test_remove_all_a_picture_can_explicitly_preserve_a_dialogue_and_undo():
    before = show()
    projected = validate('picture-only-preserve')['projected_state']
    assert [c['source_id'] for c in projected['clips']] == ['b', 'c']
    assert projected['duration_ms'] == before['duration_ms'] == 20000
    old, new = before['dialogue'], projected['dialogue']
    for field in ['source_id', 'source_edit_state_id', 'media_dependency_id',
                  'source_anchor_ms', 'source_spans_ms', 'retained_source_spans_ms']:
        assert new[field] == old[field]
    assert new['anchor_clip_id'] is None
    assert new['anchor_binding'] == 'source_snapshot'
    assert new['anchor_origin_clip_id'] == 'clip_a_open'
    restored = apply('undo-preserve')['state']
    assert restored['clips'] == before['clips'] and restored['dialogue'] == old


def test_preserve_after_shortening_keeps_the_old_audio_prefix():
    route = validate('remove-preserve')['projected_state']['dialogue']
    assert route['source_anchor_ms'] == 15000
    assert route['source_spans_ms'] == [[15000, 20000], [25000, 30000]]
    assert route['source_edit_state_id'] == 'fixture-a-cut-1'


def test_source_edit_changes_do_not_retarget_saved_clips_or_audio():
    before = show('source_changed')
    assert before['sources'][0]['source_edit_state_id'] == 'fixture-a-cut-2'
    assert before['clips'][0]['source_edit_state_id'] == 'fixture-a-cut-1'
    assert before['dialogue']['source_edit_state_id'] == 'fixture-a-cut-1'
    for name in ['reorder-after-source-change', 'keep-after-source-change']:
        r = validate(name)
        assert r['projected_state']['dialogue'] == before['dialogue']
        assert {c['clip_id']: c['source_spans_ms'] for c in r['projected_state']['clips']} == {c['clip_id']: c['source_spans_ms'] for c in before['clips']}


def test_reanchor_names_an_exact_snapshot_and_discloses_old_and_new_pins():
    old = validate('reanchor-old-snapshot')
    new = validate('reanchor-new-snapshot')
    assert old['changes'] is False
    assert old['projected_state']['dialogue']['source_spans_ms'] == [[16000, 20000], [25000, 40000]]
    route = new['projected_state']['dialogue']
    assert route['source_anchor_ms'] == 16000  # same original-source point
    assert route['source_edit_state_id'] == 'fixture-a-cut-2'
    assert route['source_spans_ms'] == [[16000, 19000], [30000, 46000]]
    delta = new['dialogue_change']
    assert delta['before']['source_edit_state_id'] == 'fixture-a-cut-1'
    assert delta['after']['source_edit_state_id'] == 'fixture-a-cut-2'
    assert sum(b - a for a, b in route['source_spans_ms']) == 19000
    assert apply('undo-rebind')['state']['dialogue'] == show('source_changed')['dialogue']


def test_reanchor_does_not_default_to_latest_or_snap_an_absent_anchor():
    for name, expected in [('reanchor-missing-snapshot', 'dialogue_snapshot_required'),
                           ('reanchor-absent-point', 'dialogue_anchor_outside_snapshot')]:
        code, data = invoke('validate', '--request', str(HERE / 'requests' / (name + '.json')))
        assert code == 1 and data['response']['error']['code'] == expected
        assert all(v == 0 for v in data['response']['effects'].values())


def test_reselection_after_source_edit_requires_a_decision_even_at_same_start():
    code, data = invoke('validate', '--request', str(HERE / 'requests/reselect-missing.json'))
    assert code == 1 and data['response']['error']['code'] == 'dialogue_anchor_decision_required'
    keep = validate('reselect-keep')['projected_state']
    rebind = validate('reselect-reanchor')['projected_state']
    assert keep['clips'][0]['source_spans_ms'] == [[16000, 19000], [30000, 36000]]
    assert keep['clips'][0]['source_edit_state_id'] == 'fixture-a-cut-2'
    assert keep['dialogue']['source_edit_state_id'] == 'fixture-a-cut-1'
    assert keep['clips'] == rebind['clips']
    assert rebind['dialogue']['source_edit_state_id'] == 'fixture-a-cut-2'
    for name in ['undo-reselect-keep', 'undo-reselect-reanchor']:
        restored = apply(name)['state']
        before = show('source_changed')
        assert restored['clips'] == before['clips']
        assert restored['dialogue'] == before['dialogue']
        assert restored['sources'] == before['sources']  # source edit2 remains current


def test_default_dry_run_is_a_light_plan_without_images_or_saved_state():
    r = response('validate', '--request', str(HERE / 'requests/reorder.json'))
    assert 'projected_state' not in r and 'state' not in r
    assert r['plan']['clip_order'] == ['clip_b', 'clip_a_open', 'clip_c', 'clip_a_close']
    assert 'dialogue' in r['expectations']['invariants']
    assert 'clip_order' in r['expectations']['changes']
    assert r['effects'] == dict(state_writes=0, command_entries=0, render_jobs=0, usage_events=0)
    assert not any(x.get('creates_media', False) for x in r['next_actions'])


def test_save_and_readback_are_separate_from_media_verification():
    r = response('apply', '--request', str(HERE / 'requests/reorder.json'))
    assert 'state' not in r
    assert r['save']['status'] == 'committed'
    assert r['verification']['saved_instructions'] == 'passed'
    assert r['verification']['rendered_media'] == 'not_checked'
    assert r['verification']['evidence']['kind'] == 'canned_independent_read'
    assert r['verification']['evidence']['production_read_back'] is False
    assert r['effects']['render_jobs'] == r['effects']['usage_events'] == 0


def test_saved_but_pending_is_not_reported_as_an_unsaved_operation():
    r = response('apply', '--request', str(HERE / 'requests/reorder.json'), '--verification', 'pending')
    assert r['save']['status'] == 'committed'
    assert r['verification']['saved_instructions'] == 'pending'
    assert r['next_actions'][0]['action'] == 'read_exact_saved_state'
    assert all(x['action'] != 'save' for x in r['next_actions'])
    assert r['effects']['state_writes'] == 1


def test_wrong_saved_dialogue_is_detected_without_reapplying_or_claiming_media():
    code, data = invoke('verify', '--case', 'reorder', '--observed-fixture', 'reordered_wrong_dialogue')
    assert code == 1
    r = data['response']
    assert r['verification']['saved_instructions'] == 'failed'
    assert '/dialogue/source_anchor_ms' in [issue['field'] for issue in r['verification']['issues']]
    assert r['verification']['rendered_media'] == 'not_checked'
    assert all(v == 0 for v in r['effects'].values())
    assert r['next_actions'][0]['action'] == 'read_exact_saved_state'


def test_actual_readback_binds_to_the_receipt_not_latest_state():
    code, data = invoke('verify', '--case', 'reorder', '--observed-fixture', 'joined')
    assert code == 1
    assert '/state_id' in [x['field'] for x in data['response']['verification']['issues']]


def test_picture_preserve_verification_protects_audio_and_its_active_dependency():
    r = response('verify', '--case', 'picture-only-preserve', '--observed-fixture', 'picture_only_preserved')
    assert r['verification']['saved_instructions'] == 'passed'
    intent = r['expectations']
    assert 'dialogue_content' in intent['invariants']
    assert r['verification']['evidence']['observed_state_id'] == show('picture_only_preserved')['state_id']
    assert show('picture_only_preserved')['active_dependency_roles']['fixture-a-media-1'] == ['dialogue']


def test_confirmation_suggestions_are_revision_bound_and_do_not_schedule_jobs():
    r = response('--surface', 'mcp', 'apply', '--request', str(HERE / 'requests/reorder.json'), '--idempotency-key', 'review')
    media = [x for x in r['next_actions'] if x['action'] == 'inspect_rendered_frame']
    assert media and media[0]['clock'] == 'composition_result'
    assert media[0]['state_id'] == r['save']['state_id']
    assert media[0]['requires'] == 'verified_artifact_of_this_state'
    assert media[0]['invocation']['tool'] == 'moviestar_screenshot_render_artifact'
    assert r['effects']['render_jobs'] == 0
    # No unsupported direct artifact-watch tool or source-time watch substitution.
    assert not any('watch_asset' in str(x) for x in r['next_actions'])


def test_light_plan_still_discloses_changed_ranges_and_audio_versions():
    r = response('validate', '--request', str(HERE / 'requests/reselect-reanchor.json'))
    fields = r['plan']['changed_clips'][0]['fields']
    assert fields['source_spans_ms']['after'] == [[16000, 19000], [30000, 36000]]
    route = r['plan']['dialogue']
    assert route['before']['source_edit_state_id'] == 'fixture-a-cut-1'
    assert route['after']['source_edit_state_id'] == 'fixture-a-cut-2'


def test_local_recommendations_do_not_require_an_account_project_id():
    local = response('apply', '--request', str(HERE / 'requests/reorder.json'))
    assert local['next_actions'][0]['requires'] == 'saved_local_output_or_review_report_matches_state'
    remote = response('--surface', 'api', 'apply', '--request', str(HERE / 'requests/reorder.json'), '--idempotency-key', 'review')
    assert remote['next_actions'][0]['requires'] == 'bind_project_id'


def test_failed_readback_does_not_turn_a_committed_save_into_a_failed_write():
    r = response('apply', '--request', str(HERE / 'requests/reorder.json'), '--verification', 'wrong-dialogue')
    assert r['status'] == r['save']['status'] == 'committed'
    assert r['verification']['saved_instructions'] == 'failed'
    assert r['effects']['state_writes'] == 1
    assert not any(x['action'] in ['save', 'rollback', 'render'] for x in r['next_actions'])


def test_pending_mcp_recovery_uses_exact_revision_not_current_pointer():
    r = response('--surface', 'mcp', 'apply', '--request', str(HERE / 'requests/reorder.json'), '--idempotency-key', 'review', '--verification', 'pending')
    call = r['next_actions'][0]['invocation']
    assert call['tool'] == 'moviestar_get_edit'
    assert call['arguments_template']['revision_id'] == r['save']['state_id']


def test_legacy_identity_plans_represent_every_segment_without_claiming_new_footage():
    for name, before_name, after_name in [('adopt-ids', 'legacy', 'adopted'),
                                          ('undo-adopt', 'adopted', 'undo_adopt')]:
        before, after = show(before_name)['clips'], show(after_name)['clips']
        r = response('validate', '--request', str(HERE / 'requests' / (name + '.json')))
        rows = r['plan']['changed_clips']
        assert len(rows) == len(before) == len(after) == 5
        for index, row in enumerate(rows):
            for side, clips in [('before', before), ('after', after)]:
                ref = row[side + '_ref']
                expected = ({'clip_id': clips[index]['clip_id']} if clips[index]['clip_id'] is not None
                            else {'legacy_segment_index': index, 'scope': side})
                assert ref == expected
            assert row['fields'] == {'clip_id': {'before': before[index]['clip_id'],
                                                'after': after[index]['clip_id']}}
            assert {k:v for k,v in before[index].items() if k != 'clip_id'} == {k:v for k,v in after[index].items() if k != 'clip_id'}
        assert all(value == 0 for value in r['effects'].values())


def test_legacy_adoption_and_undo_expectations_preserve_picture_and_audio_content():
    content = {'clip_order', 'clip_sources', 'clip_source_spans', 'clip_source_edits',
               'dialogue_content', 'duration_ms'}
    for name in ['adopt-ids', 'undo-adopt']:
        r = response('validate', '--request', str(HERE / 'requests' / (name + '.json')))
        assert content <= set(r['expectations']['invariants'])
        assert not content & set(r['expectations']['changes'])
        assert set(r['expectations']['changes']) == {'clip_ids', 'dialogue_association'}
