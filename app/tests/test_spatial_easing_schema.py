"""The distributed easing grammar must agree with the runtime validator."""
from importlib.resources import files
import json

import pytest

from moviestar.spatial_motion import SpatialMotionError, validate_motion


@pytest.fixture(scope='module')
def schema():
    return json.loads(files('moviestar').joinpath('schema/spec-0.2.json').read_text())


def resolve(schema, node):
    while '$ref' in node:
        reference = node['$ref']
        assert reference.startswith('#/')
        node = schema
        for part in reference[2:].split('/'):
            node = node[part]
    return node


@pytest.mark.parametrize('owner,kind', [('spatial_element', 'motion'),
    ('spatial_element', 'media_motion'), ('spatial_instance', 'motion')])
@pytest.mark.parametrize('property', ['translate_x', 'translate_y', 'scale', 'opacity',
    'rotate', 'rotate_origin_x', 'rotate_origin_y', 'scale_x', 'scale_y'])
def test_bundled_keyframe_easing_grammar_matches_runtime(schema, owner, kind, property):
    motion = resolve(schema, schema['$defs'][owner]['properties'][kind])
    track = resolve(schema, motion['properties'][property])
    key = resolve(schema, track['items'])
    assert key['additionalProperties'] is False
    assert set(key['required']) == {'at', 'value'}  # Easing stays optional.
    assert 'easing' in key['properties']  # Strict schema consumers must allow it.
    easing = resolve(schema, key['properties']['easing'])
    assert easing['type'] == 'string'
    assert easing['default'] == 'linear'
    supported = ['linear', 'ease-in', 'ease-out', 'ease-in-out']
    assert easing['enum'] == supported
    # Compare the declared field type/enum with actual runtime acceptance.
    for value in [*supported, 'ease', 'bounce', 'cubic-bezier(0,0,1,1)', None, True, 1, [], {}]:
        frame = {'at': 0, 'value': 1, 'easing': value}
        schema_accepts = isinstance(value, str) and value in easing['enum']
        try:
            validate_motion({property: [frame]}, kind)
            runtime_accepts = True
        except SpatialMotionError:
            runtime_accepts = False
        assert schema_accepts == runtime_accepts, (owner, kind, property, value)
    validate_motion({property: [{'at': 0, 'value': 1}]}, kind)


def test_schema_explains_easing_clock_and_outgoing_interval(schema):
    description = schema['$defs']['spatial_motion']['description']
    assert 'scene-relative result' in description
    assert 'linear' in description and 'default' in description
    assert 'Independent linear keyframe' not in description
    easing = schema['$defs']['spatial_easing']
    assert 'next key' in easing['description']
