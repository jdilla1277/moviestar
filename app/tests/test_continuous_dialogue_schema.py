"""Portable saved dialogue must pass the schema shipped in the package."""
import copy
from importlib.resources import files
import json

from jsonschema import Draft202012Validator
import pytest

from moviestar.logical_clips import prepare_clips
from moviestar.spec import REVISION_FIELDS, append_revision, pop_revision, validate_spec
from tests.test_continuous_dialogue import fixture, refs


@pytest.fixture(scope='module')
def schema_validator():
    schema = json.loads(files('moviestar.schema').joinpath('spec-0.2.json').read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_saved_reanchor_preserve_and_pre_field_undo_pass_distributed_schema(schema_validator):
    project, before, candidate, _pin = fixture()
    before.pop('composition_dialogue')
    saved = append_revision(before, candidate, 'concat')
    assert 'composition_dialogue' in saved['revisions'][-1]['changed']
    assert 'composition_dialogue' in saved['revisions'][-1]['absent_fields']
    preserved = append_revision(saved, prepare_clips(saved, project,
        refs(['broll', 'detail'], dialogue={'decision': 'preserve'})), 'concat')
    restored, _ = pop_revision(preserved)
    original, _ = pop_revision(restored)
    assert restored == saved
    assert original == before and 'composition_dialogue' not in original
    for document in [before, saved, preserved, restored, original]:
        validate_spec(document)
        schema_validator.validate(document)


@pytest.mark.parametrize('location', ['current', 'journal'])
@pytest.mark.parametrize('mutation', ['version', 'unknown', 'snapshot', 'binding', 'span'])
def test_distributed_schema_constrains_current_and_journal_dialogue(schema_validator, location, mutation):
    project, before, candidate, _pin = fixture()
    saved = append_revision(before, candidate, 'concat')
    document = append_revision(saved, prepare_clips(saved, project,
        refs(['broll', 'detail'], dialogue={'decision': 'preserve'})), 'concat')
    schema_validator.validate(document)
    route = document['composition_dialogue'] if location == 'current' else document['revisions'][-1]['changed']['composition_dialogue']
    if mutation == 'version':
        route['version'] = 2
    elif mutation == 'unknown':
        route['gain_db'] = -6
    elif mutation == 'snapshot':
        del route['source_snapshot']['operations']
    elif mutation == 'binding':
        route['anchor_clip_id'] = 'opening' if location == 'current' else None
    else:
        route['retained_source_spans_ms'] = [[0, 1, 2]]
    assert not schema_validator.is_valid(document)


@pytest.mark.parametrize('value', ['composition_dialogue', ['unknown'], ['composition_dialogue'] * 2])
def test_distributed_schema_constrains_absent_field_metadata(schema_validator, value):
    _project, before, candidate, _pin = fixture()
    before.pop('composition_dialogue')
    document = append_revision(before, candidate, 'concat')
    schema_validator.validate(document)
    document['revisions'][-1]['absent_fields'] = copy.deepcopy(value)
    assert not schema_validator.is_valid(document)


def test_distributed_journal_field_names_match_engine(schema_validator):
    journal = schema_validator.schema['properties']['revisions']['items']['properties']
    assert set(journal['changed']['propertyNames']['enum']) == set(REVISION_FIELDS)
