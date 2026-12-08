"""Persisted, scene-owned visual trees and reusable component definitions.

This module resolves structure and bindings only. The established composition
still owns scene order and timing; pixel layout and rendering follow later.
Incomplete references remain readable drafts and appear as diagnostics during
expansion. Malformed structure and ambiguous identities fail validation.
"""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from math import isfinite
from moviestar.frame_grid import frame_ceiling
from moviestar.timecodes import TIMING_EPSILON_S
from typing import TYPE_CHECKING

from moviestar.json_identity import canonical_json
from moviestar.spatial_format import canonical_property

if TYPE_CHECKING:
    from moviestar.resolved import ResolvedProject


class SpatialModelError(ValueError):
    """A spatial document cannot be read unambiguously."""


def _motion(value: object, path: str) -> None:
    from moviestar.spatial_motion import SpatialMotionError, validate_motion

    try:
        validate_motion(value, path)
    except SpatialMotionError as exc:
        _fail(path, str(exc))


def _format_rules(owner: dict, path: str) -> None:
    from moviestar.spatial_format import SpatialFormatError, validate_format_rules

    try:
        validate_format_rules(owner.get('format_rules', []), f'{path}.format_rules')
    except SpatialFormatError as exc:
        raise SpatialModelError(str(exc)) from exc


def spatial_state_id(spec: dict) -> str:
    """Fingerprint editable content, independent of history and numeric spelling."""
    state = {key: value for key, value in spec.items() if key != "revisions"}
    try:
        encoded = canonical_json(state).encode("utf-8")
    except ValueError as exc:
        raise SpatialModelError(str(exc)) from exc
    return f"sha256:{sha256(encoded).hexdigest()}"


_INPUT_TYPES = {"video", "image", "text", "number", "color", "boolean", "caption"}
_ELEMENT_TYPES = _INPUT_TYPES | {"caption", "shape"}


def _fail(path: str, message: str) -> None:
    raise SpatialModelError(f"{path}: {message}")


def _identifier(value: object, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail(path, "must be a non-empty string")
    return value


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _binding(value: object, kind: str, path: str, *, forward: bool = False) -> None:
    if forward and isinstance(value, dict) and set(value) == {"forward"}:
        _identifier(value["forward"], f"{path}.forward")
        return
    if isinstance(value, dict) and value.get("empty") is True and len(value) == 1:
        return
    if kind == "caption":
        if (not isinstance(value, dict) or set(value) != {"track"}
                or not isinstance(value["track"], str) or not value["track"].strip()):
            _fail(path, "caption binding needs a non-empty track")
        return
    if kind in {"video", "image"}:
        if not isinstance(value, dict) or not isinstance(value.get("asset_id"), str) or not value["asset_id"]:
            _fail(path, f"{kind} binding needs a non-empty asset_id")
        allowed = {"asset_id", "source"} if kind == "video" else {"asset_id"}
        if set(value) - allowed:
            _fail(path, f"unexpected {kind} binding field")
        if "source" in value:
            source = value["source"]
            if not isinstance(source, dict) or set(source) != {"start", "end"}:
                _fail(f"{path}.source", "needs numeric start and end")
            start, end = source["start"], source["end"]
            if not _finite_number(start) or not _finite_number(end) or start < 0 or end <= start:
                _fail(f"{path}.source", "needs finite 0 <= start < end")
        return
    key = {"text": "text", "number": "number", "color": "color", "boolean": "boolean"}.get(kind)
    if key is None:
        _fail(path, f"unsupported binding type {kind!r}")
    if not isinstance(value, dict) or set(value) != {key}:
        _fail(path, f"{kind} binding needs {key!r}")
    item = value[key]
    expected = {"text": str, "number": (int, float), "color": str, "boolean": bool}[kind]
    if not isinstance(item, expected) or (kind == "number" and not _finite_number(item)):
        _fail(path, f"{kind} binding has wrong value type")


def _inputs(definition: dict, path: str) -> dict[str, dict]:
    if not isinstance(definition, dict):
        _fail(path, "must be an object")
    inputs = definition.get("inputs", [])
    if not isinstance(inputs, list):
        _fail(f"{path}.inputs", "must be an array")
    result = {}
    for index, item in enumerate(inputs):
        here = f"{path}.inputs[{index}]"
        if not isinstance(item, dict):
            _fail(here, "must be an object")
        name = _identifier(item.get("name"), f"{here}.name")
        kind = item.get("type")
        if not isinstance(kind, str) or kind not in _INPUT_TYPES:
            _fail(f"{here}.type", f"must be one of {', '.join(sorted(_INPUT_TYPES))}")
        if name in result:
            _fail(f"{here}.name", f"duplicate input {name!r}")
        if "required" in item and not isinstance(item["required"], bool):
            _fail(f"{here}.required", "must be boolean")
        if "default" in item:
            default = item["default"]
            if not isinstance(default, dict):
                default = {kind: default}
            _binding(default, kind, f"{here}.default")
        result[name] = item
    return result


def _customization_inputs(definitions: dict, definition_id: str,
                          path: list[str], earlier: list[dict]) -> dict[str, dict]:
    """Find the input declarations at a structural insertion point."""
    definition = definitions.get(definition_id)
    if not isinstance(definition, dict):
        return {}
    inputs = _inputs(definition, f"spatial.definitions.{definition_id}")
    children = definition.get("children", [])
    prefix: list[str] = []
    for identity in path:
        node = None
        if isinstance(children, list):
            node = next((item for item in children if isinstance(item, dict)
                         and item.get("id", item.get("instance_id")) == identity), None)
        if node is None:
            node = next((edit["node"] for edit in earlier if edit["op"] == "child_add"
                         and edit["path"] == prefix and
                         edit["node"].get("id", edit["node"].get("instance_id")) == identity), None)
        if node is None:
            return inputs
        prefix.append(identity)
        if "instance_id" in node:
            definition_id = node["definition_id"]
            definition = definitions.get(definition_id)
            if not isinstance(definition, dict):
                return {}
            inputs = _inputs(definition, f"spatial.definitions.{definition_id}")
            children = definition.get("children", [])
        else:
            children = node.get("children", [])
    return inputs


def _customizations(value: object, path: str, definitions: dict, definition_id: str) -> None:
    if not isinstance(value, list):
        _fail(path, "must be an array")
    for index, edit in enumerate(value):
        here = f"{path}[{index}]"
        if not isinstance(edit, dict):
            _fail(here, "must be an object")
        op = edit.get("op")
        if not isinstance(op, str) or op not in {"property_set", "child_add", "child_remove", "child_move"}:
            _fail(f"{here}.op", "unknown customization operation")
        target = edit.get("path")
        if not isinstance(target, list) or (not target and op != "child_add"):
            _fail(f"{here}.path", "must be an array of stable IDs")
        for part in target:
            _identifier(part, f"{here}.path")
        allowed = {"op", "path"}
        if op == "property_set":
            prop = edit.get("property")
            if not isinstance(prop, str) or not prop.startswith(("style.", "layout.", "motion.", "media_motion.")) or len(prop.split(".")) != 2:
                _fail(f"{here}.property", "must be style.KEY, layout.KEY, motion.KEY, or media_motion.KEY")
            if prop.startswith(('motion.', 'media_motion.')):
                _motion({prop.split('.')[1]: edit.get('value')}, here)
            allowed |= {"property", "value"}
            if "value" not in edit:
                _fail(f"{here}.value", "is required")
        if op == "child_add":
            allowed |= {"node", "after_id"}
            inputs = _customization_inputs(definitions, definition_id, target, value[:index])
            _children([edit.get("node")], f"{here}.node", definitions, inputs)
        if op == "child_move":
            allowed.add("after_id")
        if op in {"child_add", "child_move"}:
            if "after_id" in edit and edit["after_id"] is not None:
                _identifier(edit["after_id"], f"{here}.after_id")
        if set(edit) - allowed:
            _fail(here, "unexpected customization field")


def _children(children: object, path: str, definitions: dict, inputs: dict[str, dict]) -> None:
    if not isinstance(children, list):
        _fail(path, "must be an array")
    seen = set()
    for index, node in enumerate(children):
        here = f"{path}[{index}]"
        if not isinstance(node, dict):
            _fail(here, "must be an object")
        is_instance = "instance_id" in node
        if is_instance == ("id" in node):
            _fail(here, "needs exactly one of id or instance_id")
        field = "instance_id" if is_instance else "id"
        identity = _identifier(node[field], f"{here}.{field}")
        if identity in seen:
            _fail(f"{here}.{field}", f"duplicate sibling identity {identity!r}")
        seen.add(identity)
        references = node.get('reference_ids', [])
        if (not isinstance(references, list)
                or any(not isinstance(value, str) or not value.strip() for value in references)
                or len(set(references)) != len(references) or identity in references):
            _fail(f'{here}.reference_ids', 'expected unique prior child IDs distinct from the current ID')
        if "layout" in node and not isinstance(node["layout"], dict):
            _fail(f"{here}.layout", "must be an object")
        if "style" in node and not isinstance(node["style"], dict):
            _fail(f"{here}.style", "must be an object")
        _format_rules(node, here)
        if 'media_motion' in node:
            if is_instance or node.get('type') not in {'video', 'image'}:
                _fail(f'{here}.media_motion', 'place media motion on a video or image element')
            _motion(node['media_motion'], f'{here}.media_motion')
        if 'motion' in node:
            _motion(node['motion'], f'{here}.motion')
        if is_instance:
            target = _identifier(node.get("definition_id"), f"{here}.definition_id")
            bindings = node.get("bindings", {})
            if not isinstance(bindings, dict):
                _fail(f"{here}.bindings", "must be an object")
            if target in definitions and not isinstance(definitions[target], dict):
                _fail(f"spatial.definitions.{target}", "must be an object")
            target_inputs = _inputs(definitions[target], f"spatial.definitions.{target}") if target in definitions else {}
            if "customizations" in node:
                _customizations(node["customizations"], f"{here}.customizations", definitions, target)
            for name, value in bindings.items():
                _identifier(name, f"{here}.bindings key")
                if target in definitions and name not in target_inputs:
                    _fail(f"{here}.bindings.{name}", f"unknown input on {target!r}")
                if name in target_inputs:
                    _binding(value, target_inputs[name]["type"], f"{here}.bindings.{name}", forward=bool(inputs))
                    if isinstance(value, dict) and "forward" in value:
                        forwarded = value["forward"]
                        if forwarded not in inputs:
                            _fail(f"{here}.bindings.{name}", f"unknown enclosing input {forwarded!r}")
                        if inputs[forwarded]["type"] != target_inputs[name]["type"]:
                            _fail(f"{here}.bindings.{name}", "forwarded input type differs")
        else:
            kind = node.get("type")
            if not isinstance(kind, str) or kind not in _ELEMENT_TYPES:
                _fail(f"{here}.type", f"unknown element type {kind!r}")
            content = node.get("content")
            if isinstance(content, dict) and set(content) == {"input"}:
                name = _identifier(content["input"], f"{here}.content.input")
                if name not in inputs:
                    _fail(f"{here}.content.input", f"unknown input {name!r}")
                if inputs[name]["type"] != kind:
                    _fail(f"{here}.content.input", "element and input types differ")
            elif content is not None and kind in _INPUT_TYPES:
                _binding(content, kind, f"{here}.content")
            elif content is not None and kind not in _INPUT_TYPES and not isinstance(content, dict):
                _fail(f"{here}.content", "must be an object")
            if "children" in node:
                _children(node["children"], f"{here}.children", definitions, inputs)


def _scene_inputs(scene: dict, path: str) -> dict:
    """Scene-owned leaf inputs override content without detaching shared design."""
    declarations = _inputs(scene, path)
    targets = set()
    for name, entry in declarations.items():
        target = entry.get('target')
        if (entry['type'] not in {'video', 'image', 'caption', 'text'}
                or set(entry) - {'name', 'type', 'required', 'default', 'target'}
                or not isinstance(target, list) or not target
                or any(not isinstance(part, str) or not part.strip() for part in target)):
            _fail(f'{path}.inputs.{name}', 'expected typed content input with a stable leaf target')
        if tuple(target) in targets:
            _fail(f'{path}.inputs.{name}.target', 'duplicate content target')
        targets.add(tuple(target))
        if 'default' in entry and entry['type'] != 'text':
            _fail(f'{path}.inputs.{name}.default', 'only explicit text defaults may be retained')
    bindings = scene.get('bindings', {})
    if not isinstance(bindings, dict) or bindings.keys() - declarations.keys():
        _fail(f'{path}.bindings', 'expected an object of declared scene inputs')
    for name, value in bindings.items():
        _binding(value, declarations[name]['type'], f'{path}.bindings.{name}')
    return declarations


def validate_spatial_model(spec: dict) -> None:
    """Check structure while allowing unresolved references and draft bindings."""
    spatial = spec.get("spatial")
    if spatial is None:
        return
    if not isinstance(spatial, dict):
        _fail("spatial", "must be an object")
    definitions = spatial.get("definitions", {})
    scenes = spatial.get("scenes", {})
    if not isinstance(definitions, dict) or not isinstance(scenes, dict):
        _fail("spatial", "definitions and scenes must be objects")
    assets = spatial.get("assets", {})
    if not isinstance(assets, dict):
        _fail("spatial.assets", "must be an object")
    for asset_id, asset in assets.items():
        _identifier(asset_id, f"spatial.assets.{asset_id}")
        if not isinstance(asset, dict) or asset.get("type") != "image":
            _fail(f"spatial.assets.{asset_id}.type", "must be image")
        _identifier(asset.get("path"), f"spatial.assets.{asset_id}.path")
    if set(spatial) - {"definitions", "scenes", "assets", "layouts"}:
        _fail("spatial", "unknown field")
    for definition_id, definition in definitions.items():
        path = f"spatial.definitions.{definition_id}"
        _identifier(definition_id, path)
        if not isinstance(definition, dict):
            _fail(path, "must be an object")
        if 'media_motion' in definition:
            _fail(f'{path}.media_motion', 'place media motion on a video or image child')
        if 'motion' in definition:
            _fail(f'{path}.motion', 'place motion on a rendered child or component instance')
        if 'format_rules' in definition:
            _fail(f'{path}.format_rules', 'place internal rules on a rendered child, or outer rules on an instance')
        _identifier(definition.get("name"), f"{path}.name")
        inputs = _inputs(definition, path)
        _children(definition.get("children"), f"{path}.children", definitions, inputs)
    timeline_ids = {scene.get("id") for scene in (spec.get("composition") or []) if isinstance(scene, dict) and "layout" in scene}
    for scene_id, scene in scenes.items():
        path = f"spatial.scenes.{scene_id}"
        _identifier(scene_id, path)
        if scene_id not in timeline_ids:
            _fail(path, "unknown timeline scene id")
        if not isinstance(scene, dict) or not isinstance(scene.get("layout"), dict):
            _fail(f"{path}.layout", "must be an object")
        if 'media_motion' in scene['layout']:
            _fail(f'{path}.layout.media_motion', 'place media motion on a video or image child')
        if 'motion' in scene['layout']:
            _fail(f'{path}.layout.motion', 'place motion on a rendered child or component instance')
        _format_rules(scene['layout'], f'{path}.layout')
        from moviestar.spatial_regions import SpatialRegionError, validate_reserved_regions
        try:
            validate_reserved_regions(scene['layout'].get('reserved_regions', []),
                                      f'{path}.layout.reserved_regions')
        except SpatialRegionError as exc:
            raise SpatialModelError(str(exc)) from exc
        _scene_inputs(scene, path)
        _children(scene["layout"].get("children"), f"{path}.layout.children", definitions, {})
    from moviestar.spatial_saved_layouts import validate_saved_layouts
    validate_saved_layouts(spec)


def expand_spatial_scene(spec: dict, scene_id: str, *, include_binding_provenance: bool = False,
                         _identity_trace=None) -> dict:
    """Resolve a scene tree using current shared definitions and local bindings.

    The result carries stable occurrence paths and addressable diagnostics. A
    cycle or missing definition stops only that branch, never recursion itself.
    Optional binding provenance records each leaf's input requirement, including
    forwarded declarations, independently of deduplicated missing-input errors.
    An internal identity observer reuses this replay when cloning saved layouts.
    """
    validate_spatial_model(spec)
    spatial = spec.get("spatial") or {}
    scenes = spatial.get("scenes", {})
    if scene_id not in scenes:
        raise SpatialModelError(f"spatial.scenes.{scene_id}: no visual tree")
    definitions = spatial.get("definitions", {})
    sources = {item["id"] for item in spec["sources"]}
    images = set(spatial.get("assets", {}))
    scene = scenes[scene_id]
    owns_content_contract = 'inputs' in scene
    scene_inputs = {tuple(entry['target']): entry for entry in scene.get('inputs', [])}
    used_scene_inputs = set()
    # Count original input consumers, including forwarded dependencies. A leaf
    # override satisfies its old dependency only when every consumer is replaced;
    # partial overrides must still diagnose the remaining unbound consumers.
    pending_required = []
    diagnostics = []
    tracked_edits: list[dict] = []
    applied_edits: set[object] = set()
    reference_targets = {}

    def conflict(path: list[str], reason: str) -> None:
        diagnostics.append({"code": "customization_conflict", "path": path, "reason": reason})

    def reference_path(path):
        result = []
        for identity in path:
            result.append(reference_targets.get(tuple(result), {}).get(identity, identity))
        return result

    def remember_references(parent, nodes):
        # References address the children present at this exact replay step.
        # Rebuild only this sibling scope; descendant scopes are visited later.
        targets = {}
        identities = {node.get('id', node.get('instance_id')) for node in nodes}
        for node in nodes:
            identity = node.get('id', node.get('instance_id'))
            for previous in node.get('reference_ids', []):
                if previous in identities or (previous in targets and targets[previous] != identity):
                    conflict([*parent, previous], 'prior child identity is ambiguous; use distinct reference_ids')
                else:
                    targets[previous] = identity
        reference_targets[tuple(parent)] = targets

    def apply_child_edits(nodes: list, parent: list[str], edits: list[dict]) -> list:
        result = deepcopy(nodes)
        remember_references(parent, result)
        for edit in edits:
            op, target = edit['op'], reference_path(edit['path'])
            if op == 'property_set' or (op == 'child_add' and target != parent):
                continue
            if op != 'child_add' and target[:-1] != parent:
                continue
            applied_edits.add(edit['_token'])
            identities = [item.get('id', item.get('instance_id')) for item in result]
            if op == 'child_add':
                identity = edit['node'].get('id', edit['node'].get('instance_id'))
                if identity in identities:
                    conflict([*parent, identity], 'local child duplicates a sibling')
                    continue
                item = deepcopy(edit['node'])
            else:
                identity = target[-1]
                if identity not in identities:
                    conflict(target, 'customized child no longer exists')
                    continue
                index = identities.index(identity)
                item = result.pop(index)
                identities.pop(index)
                if op == 'child_remove':
                    if _identity_trace is not None:
                        _identity_trace('structural', edit, parent, item, None)
                    remember_references(parent, result)
                    continue
            after_id = edit.get('after_id')
            if after_id is not None:
                after_id = reference_path([*parent, after_id])[-1]
            if _identity_trace is not None:
                anchor = next((child for child in result
                               if child.get('id', child.get('instance_id')) == after_id), None)
                _identity_trace('structural', edit, parent, item, anchor)
            if after_id is None:
                result.insert(0, item)
            elif after_id in identities:
                result.insert(identities.index(after_id) + 1, item)
            else:
                conflict([*parent, identity], f'anchor {after_id!r} no longer exists')
                if op == 'child_move':
                    result.insert(index, item)
            remember_references(parent, result)
        return result

    def resolve_value(value: object, inputs: dict, path: list[str], kind: str,
                      required: set[str], reported: set[str]) -> object:
        if isinstance(value, dict) and "input" in value:
            name = value["input"]
            value = inputs.get(name)
            if name in required and (value is None or (isinstance(value, dict) and value.get("empty") is True)):
                if name not in reported:
                    diagnostics.append({"code": "missing_binding", "path": path, "input": name})
                reported.add(name)
                return None
        if isinstance(value, dict) and value.get("empty") is True:
            return None
        if isinstance(value, dict) and "asset_id" in value and kind == "video" and value["asset_id"] not in sources:
            diagnostics.append({"code": "unknown_asset", "path": path, "asset_id": value["asset_id"]})
        if isinstance(value, dict) and "asset_id" in value and kind == "image" and value["asset_id"] not in images:
            diagnostics.append({"code": "unknown_asset", "path": path, "asset_id": value["asset_id"]})
        return deepcopy(value)

    def expand_nodes(nodes: list, path: list[str], inputs: dict,
                     required: set[str], reported: set[str],
                     ancestry: tuple[str, ...], edits: list[dict],
                     input_requirements: dict[str, bool], dependencies: dict) -> list[dict]:
        expanded = []
        for original in apply_child_edits(nodes, path, edits):
            node = deepcopy(original)
            identity = node.get("id", node.get("instance_id"))
            address = [*path, identity]
            if _identity_trace is not None:
                _identity_trace('node', address, node)
            base_rules = {group: deepcopy(node.get(group, {})) for group in ('layout', 'style')}
            local_overrides: dict[str, dict] = {}
            for edit in edits:
                if edit["op"] == "property_set" and reference_path(edit["path"]) == address:
                    applied_edits.add(edit["_token"])
                    if _identity_trace is not None:
                        _identity_trace('property', edit, address)
                    group, key = edit["property"].split(".")
                    node.setdefault(group, {})[key] = deepcopy(edit["value"])
                    overrides = local_overrides.setdefault(group, {})
                    for earlier in list(overrides):
                        if canonical_property(earlier) == canonical_property(key):
                            del overrides[earlier]
                    overrides[key] = deepcopy(edit['value'])
            common = {"occurrence_path": address, "layout": deepcopy(node.get("layout", {})),
                      "style": deepcopy(node.get("style", {}))}
            if node.get('reference_ids'):
                common['reference_ids'] = deepcopy(node['reference_ids'])
            if 'motion' in node:
                _motion(node['motion'], '/'.join(address) + '.motion')
                common['motion'] = deepcopy(node['motion'])
            if 'media_motion' in node:
                if node.get('type') not in {'video', 'image'}:
                    _fail('/'.join(address)+'.media_motion', 'place media motion on a video or image element')
                _motion(node['media_motion'], '/'.join(address)+'.media_motion')
                common['media_motion'] = deepcopy(node['media_motion'])
            if 'format_rules' in node:
                common['format_rules'] = deepcopy(node['format_rules'])
            if local_overrides:
                common['base_rules'] = base_rules
                common['local_overrides'] = local_overrides
            if "id" in node:
                kind = node["type"]
                declaration = scene_inputs.get(tuple(address[1:]))
                authored_content = node.get('content')
                original_input = authored_content.get('input') if isinstance(authored_content, dict) else None
                for dependency in dependencies.get(original_input, []):
                    dependency['uses'] += 1
                    dependency['overrides'] += int(declaration is not None)
                if declaration is not None:
                    used_scene_inputs.add(tuple(address[1:]))
                    if declaration['type'] != kind:
                        diagnostics.append({'code': 'content_binding_conflict', 'path': address,
                                            'reason': 'scene input target changed content type'})
                    value = scene.get('bindings', {}).get(declaration['name'], declaration.get('default'))
                    if value is not None and not isinstance(value, dict):
                        value = {kind: value}
                    if declaration.get('required') and (value is None or value == {'empty': True}):
                        diagnostics.append({'code': 'missing_binding', 'path': address, 'input': declaration['name']})
                    content = resolve_value(value, {}, address, kind, set(), set())
                else:
                    content = resolve_value(authored_content, inputs, address, kind, required, reported)
                if kind == "caption" and ("content" in node or declaration is not None) and content is None:
                    content = {"empty": True}
                item = {**common, "type": kind, "content": content}
                if declaration is not None:
                    item['content_binding'] = {'scene_id': scene_id, 'input': declaration['name'],
                                               'required': declaration.get('required', False)}
                if (include_binding_provenance and isinstance(authored_content, dict)
                        and 'input' in authored_content):
                    name = authored_content['input']
                    item['content_provenance'] = {'input': name, 'required': input_requirements.get(name, False)}
                if include_binding_provenance and declaration is not None:
                    item['content_provenance'] = {'input': declaration['name'], 'required': declaration.get('required', False)}
                if "children" in node or any(edit["op"] == "child_add" and reference_path(edit["path"]) == address
                                             for edit in edits):
                    item["children"] = expand_nodes(node.get("children", []), address, inputs,
                                                    required, reported, ancestry, edits, input_requirements, dependencies)
                expanded.append(item)
                continue
            definition_id = node["definition_id"]
            item = {**common, "definition_id": definition_id, "children": []}
            expanded.append(item)
            if definition_id not in definitions:
                diagnostics.append({"code": "unknown_definition", "path": address, "definition_id": definition_id})
                continue
            if definition_id in ancestry:
                diagnostics.append({"code": "component_cycle", "path": address, "definition_id": definition_id})
                continue
            definition = definitions[definition_id]
            local_edits = [{**edit, "path": [*address, *edit["path"]], "_token": object()}
                           for edit in node.get("customizations", [])]
            tracked_edits.extend(local_edits)
            if _identity_trace is not None:
                _identity_trace('instance', address, node, local_edits)
            bindings = {}
            binding_requirements = {}
            child_dependencies = {}
            declarations = _inputs(definition, f"spatial.definitions.{definition_id}")
            for name, declaration in declarations.items():
                supplied = node.get("bindings", {}).get(name)
                dependency = {'uses': 0, 'overrides': 0,
                              'content': declaration['type'] in {'video', 'image', 'text', 'caption'}}
                child_dependencies[name] = [dependency]
                if isinstance(supplied, dict) and 'forward' in supplied:
                    child_dependencies[name].extend(dependencies.get(supplied['forward'], []))
                if include_binding_provenance:
                    forwarded_required = (input_requirements.get(supplied['forward'], False)
                                          if isinstance(supplied, dict) and 'forward' in supplied else False)
                    binding_requirements[name] = bool(declaration.get('required') or forwarded_required)
                if isinstance(supplied, dict) and "forward" in supplied:
                    supplied = inputs.get(supplied["forward"])
                if supplied is None and "default" in declaration:
                    supplied = declaration["default"]
                    if not isinstance(supplied, dict):
                        supplied = {declaration["type"]: supplied}
                bindings[name] = supplied
            mandatory = {name for name, entry in declarations.items() if entry.get("required")}
            reported_here: set[str] = set()
            item["children"] = expand_nodes(definition["children"], address, bindings,
                                            mandatory, reported_here,
                                            (*ancestry, definition_id), [*local_edits, *edits], binding_requirements, child_dependencies)
            for name in mandatory:
                value = bindings[name]
                if (value is None or (isinstance(value, dict) and value.get("empty") is True)) and name not in reported_here:
                    if owns_content_contract:
                        pending_required.append((address, name, child_dependencies[name][0]))
                    else:
                        diagnostics.append({'code': 'missing_binding', 'path': address, 'input': name})
        return expanded

    layout = scenes[scene_id]["layout"]
    children = expand_nodes(layout["children"], [scene_id], {}, set(), set(), (), [], {}, {})
    for address, name, dependency in pending_required:
        # A copied leaf contract has no assignment for a content input whose
        # consumers were all removed. Keep non-content requirements, and any
        # surviving unoverridden consumers (including forwarded dependencies).
        if not dependency['content'] or dependency['uses'] != dependency['overrides']:
            diagnostics.append({'code': 'missing_binding', 'path': address, 'input': name})
    for target in sorted(scene_inputs.keys() - used_scene_inputs):
        diagnostics.append({'code': 'content_binding_conflict', 'path': [scene_id, *target],
                            'reason': 'scene input target no longer exists'})
    from moviestar.spatial_regions import region_reference_diagnostics
    diagnostics.extend(region_reference_diagnostics(layout.get('reserved_regions', []), scene_id, children))
    for edit in tracked_edits:
        if edit["_token"] not in applied_edits:
            conflict(edit["path"], "customized target no longer exists")
    return {"scene_id": scene_id, **{k: deepcopy(v) for k, v in layout.items() if k != "children"},
            "children": children,
            "diagnostics": diagnostics}


def edit_spatial_model(spec: dict, request: dict) -> tuple[dict, dict]:
    """Apply one validated model edit to a copy, returning it and its impact."""
    from moviestar.spatial_edit import edit_spatial_model as edit
    return edit(spec, request)


def spatial_frame_sample_time(timeline: ResolvedProject, result_time_s: float) -> float:
    """Address the requested point, or the last output sample at exact end."""
    if not _finite_number(result_time_s) or not 0 <= result_time_s <= timeline.duration_s:
        _fail("result time", f"must be within 0-{timeline.duration_s} seconds")
    if timeline.shape != "scenes":
        _fail("spatial frame", "requires a scene composition timeline")
    if result_time_s == timeline.duration_s:
        frame_count = frame_ceiling(timeline.duration_s, timeline.output_fps)
        return max(0, frame_count - 1) / timeline.output_fps
    return result_time_s


def compile_spatial_frame(
    spec: dict,
    timeline: ResolvedProject,
    result_time_s: float,
    *,
    source_durations: dict[str, float] | None = None,
    project: dict | None = None,
    canvas: dict | None = None,
) -> dict:
    """Resolve visual content at one point on the canonical result timeline.

    The caller may reuse ``timeline`` and ``source_durations`` across frames.
    This resolves content and media clocks; measured boxes and pixels are the
    next compiler stage. A short media range becomes transparent after its end.
    """
    lookup_time = spatial_frame_sample_time(timeline, result_time_s)
    from moviestar.spatial_transition import compile_transition_frame
    transition = compile_transition_frame(spec, timeline, result_time_s, lookup_time, source_durations or {},
                                           project=project, canvas=canvas)
    if transition is not None:
        return transition
    # The exact project end addresses its last output-grid frame. Subtracting
    # one frame duration from a non-aligned end can land in the previous scene.
    span = timeline.span_at(lookup_time)
    if span.scene_id is None:
        _fail("spatial frame", "resolved scene has no stable id")
    return _compile_scene_frame(spec, timeline, span, lookup_time, result_time_s, source_durations or {})


def compile_spatial_scene_frame(spec: dict, timeline: ResolvedProject, scene_index: int,
                                scene_time_s: float, *, source_durations: dict[str, float]) -> dict:
    """Compile an owned scene layer, including source handles for a transition.

    The caller composes these layers through the existing transition renderer.
    Single-frame transition preview composes these same owned scene layers.
    Visual motion and captions hold the owning scene's endpoint during handles;
    footage follows that scene's edge playback speed and checks asset bounds.
    """
    if not _finite_number(scene_time_s):
        _fail('scene time', 'must be finite')
    spans = [span for span in timeline.spans if span.scene_index == scene_index]
    if not spans:
        _fail('scene index', 'has no resolved spans')
    lookup_time = round(spans[0].scene_start_s + scene_time_s, 12)
    span = next((span for span in spans if span.start_s <= lookup_time < span.end_s),
                spans[0] if scene_time_s < 0 else spans[-1])
    return _compile_scene_frame(spec, timeline, span, lookup_time, lookup_time,
                                source_durations, transition_handles=True)


def _compile_scene_frame(spec, timeline, span, lookup_time, result_time_s, source_durations,
                         *, transition_handles=False):
    scene_duration = round(span.scene_end_s - span.scene_start_s, 12)
    local = lookup_time - span.scene_start_s
    if abs(local) <= TIMING_EPSILON_S:
        # A global frame sample and its serialized owning scene can differ by
        # picoseconds. Do not turn the first source frame into a negative-time
        # transition handle or hide content at the scene's exact beginning.
        lookup_time, local = span.scene_start_s, 0.0
    scene_time = round(max(0, min(scene_duration, local)), 12)
    from moviestar.spec import parse_timecode_string

    authored_scene = spec["composition"][span.scene_index]
    if authored_scene['slots']:
        first_slot = authored_scene["slots"][0]
        slot = span.slot(first_slot["slot"])
        if slot is None:
            _fail("spatial frame", "resolved scene has no pacing reference slot")
        source_start = parse_timecode_string(first_slot["source_from"], "slot.source_from")
        source_end = parse_timecode_string(first_slot["source_to"], "slot.source_to")
        scene_source_duration = round(source_end - source_start, 12)
        scene_source_time = round(
            slot.source_from_s - source_start
            + (0 if slot.held else (lookup_time - span.start_s) * slot.speed), 12
        )
    else:
        # No carrier footage: content and motion share ordinary scene time.
        scene_source_duration = scene_duration
        scene_source_time = round(local, 12)
    expanded = expand_spatial_scene(spec, span.scene_id)
    diagnostics = expanded["diagnostics"]
    durations = source_durations or {}
    known_sources = {source["id"] for source in spec["sources"]}

    def place_media(nodes: list[dict]) -> None:
        for node in nodes:
            if node.get("type") == "video":
                content = node.get("content")
                node["media"] = None
                if isinstance(content, dict) and "asset_id" in content:
                    asset_id = content["asset_id"]
                    if asset_id not in known_sources:
                        place_media(node.get("children", []))
                        continue
                    source = content.get("source")
                    if source is None and asset_id in durations:
                        source = {"start": 0, "end": durations[asset_id]}
                    if source is None:
                        diagnostics.append({"code": "unknown_source_duration",
                                            "path": node["occurrence_path"], "asset_id": asset_id})
                    elif asset_id in durations and source["end"] > durations[asset_id]:
                        diagnostics.append({"code": "source_range_out_of_bounds",
                                            "path": node["occurrence_path"], "asset_id": asset_id,
                                            "source_end_s": source["end"],
                                            "asset_duration_s": durations[asset_id]})
                    else:
                        duration = round(source["end"] - source["start"], 12)
                        visible = 0 <= scene_source_time < duration
                        outside = local < 0 or local >= scene_duration
                        if transition_handles and outside and (local < 0 or duration >= scene_source_duration):
                            requested = round(source['start'] + scene_source_time, 12)
                            available = durations.get(asset_id)
                            if requested < 0 or available is None or requested >= available:
                                diagnostics.append({'code': 'insufficient_spatial_transition_handle',
                                    'severity': 'error', 'path': node['occurrence_path'],
                                    'source_time_s': requested, 'asset_duration_s': available})
                            visible = True
                        node["media"] = {
                            "asset_id": asset_id,
                            "source_time_s": round(source["start"] + scene_source_time, 12) if visible else None,
                            "source_range": deepcopy(source),
                            "visible": visible,
                        }
                        if duration < scene_source_duration:
                            diagnostics.append({"code": "media_ends_before_scene",
                                                "severity": "warning", "path": node["occurrence_path"],
                                                "media_duration_s": duration,
                                                "scene_duration_s": scene_duration})
            place_media(node.get("children", []))

    place_media(expanded["children"])
    caption_time = (max(span.scene_start_s, min(lookup_time, span.scene_end_s - .000001))
                    if transition_handles else lookup_time)
    _place_captions(spec, expanded["children"], caption_time, diagnostics, timeline)
    return {
        **expanded,
        "result_time_s": round(result_time_s, 12),
        "sample_time_s": round(lookup_time, 12),
        "scene_time_s": scene_time,
        "scene_duration_s": scene_duration,
        "scene_source_time_s": scene_source_time,
        "scene_source_duration_s": scene_source_duration,
        "canvas": deepcopy(timeline.canvas),
        "pacing_segment_id": span.pacing_segment_id,
    }


def _place_captions(spec: dict, nodes: list[dict], at_s: float, diagnostics: list[dict], timeline) -> None:
    """Select existing result-time cues; caption elements introduce no new clock."""
    from moviestar.spec import parse_timecode_string

    tracks = {recipe["track"] for recipe in spec.get("captions", [])}
    cues_by_track: dict[str, list[dict]] = {}
    records = {}
    manual_tracks = set()
    caption_tracks = set()
    records_to_place = spec.get("overlays", [])
    if any(record.get('kind') == 'manual' or "scene" in record for record in records_to_place):
        from moviestar.resolved import resolve_overlays
        records_to_place = resolve_overlays(timeline, records_to_place).records
    for record in records_to_place:
        if record.get("kind") not in {"caption", "manual"}:
            continue
        track = record["track"]
        (manual_tracks if record['kind']=='manual' else caption_tracks).add(track)
        records[record["id"]] = record
        tracks.add(track)
        start = parse_timecode_string(record["from"], "caption.from")
        end = parse_timecode_string(record["to"], "caption.to")
        if start <= at_s < end:
            cues_by_track.setdefault(track, []).append({
                "id": record["id"], "text": record["text"], "from_s": start, "to_s": end,
            })

    def visit(children: list[dict]) -> None:
        for node in children:
            if node.get("type") == "caption":
                content = node.get("content") or {}
                track = None if content.get("empty") else content.get("track", "captions")
                cues = sorted(cues_by_track.get(track, []), key=lambda cue: (cue["from_s"], cue["id"]))
                from moviestar.spatial_caption import highlight_state
                cues = deepcopy(cues)
                for cue in cues:
                    record = records[cue['id']]
                    requested = (record.get('highlight') or {}).get('mode') == 'spoken-word'
                    if requested or record.get('tokens'):
                        cue['highlight_mode'] = 'spoken-word' if requested else 'none'
                        try:
                            cue.update(highlight_state(record, at_s, force=True))
                        except ValueError as exc:
                            cue['word_error'] = str(exc)
                            diagnostics.append({'code': 'invalid_caption_tokens', 'severity': 'warning',
                                'path': node['occurrence_path'], 'overlay_id': cue['id'], 'message': str(exc)})
                node["caption"] = {"track": track, "visible": bool(cues),
                                   "text": "\n".join(cue["text"] for cue in cues),
                                   "cues": deepcopy(cues)}
                if track in manual_tracks and track not in caption_tracks:
                    node['caption']['hide_when_empty'] = True
                if track is not None and track not in tracks:
                    diagnostics.append({"code": "unknown_caption_track", "path": node["occurrence_path"],
                                        "track": track})
            visit(node.get("children", []))

    visit(nodes)


def _scene_dialogue_ranges(spec: dict, timeline: ResolvedProject) -> dict[str, dict]:
    """Return each placed scene's routed dialogue source and source-time bounds."""
    from moviestar.spec import parse_timecode_string

    spans_by_scene: dict[str, list] = {}
    for span in timeline.spans:
        if span.scene_id:
            spans_by_scene.setdefault(span.scene_id, []).append(span)

    result: dict[str, dict] = {}
    composition = spec.get("composition") or []
    for scene_id, scene_spans in spans_by_scene.items():
        first_span = scene_spans[0]
        source_id = first_span.audio.source_id
        if source_id is None:
            continue
        slices = [sl for span in scene_spans for sl in span.audio.slices]
        if slices:
            start_s, end_s = float(slices[0][0]), float(slices[-1][1])
        elif first_span.audio.anchor_s is not None:
            start_s = end_s = float(first_span.audio.anchor_s)
        else:
            authored = (
                composition[first_span.scene_index]
                if 0 <= first_span.scene_index < len(composition)
                else {}
            )
            slot = next(
                (item for item in authored.get("slots", []) if item.get("source") == source_id),
                None,
            )
            if slot is None:
                continue
            start_s = parse_timecode_string(slot["source_from"], "slot.source_from")
            end_s = parse_timecode_string(slot["source_to"], "slot.source_to")
        result[scene_id] = {
            "scene_name": first_span.scene_name,
            "source_id": source_id,
            "start_s": round(start_s, 12),
            "end_s": round(end_s, 12),
        }
    return result


def _alignment_tolerance_s(project: dict, asset_id: str, timeline: ResolvedProject) -> float:
    """One frame on the coarser of source/output cadence, plus 1ms timecode rounding."""
    rates: list[float] = []
    if _finite_number(timeline.output_fps) and timeline.output_fps > 0:
        rates.append(float(timeline.output_fps))
    for source in project.get("sources", []):
        if source.get("id") != asset_id:
            continue
        fps = source.get("fps")
        if _finite_number(fps) and float(fps) > 0:
            rates.append(float(fps))
    fps = min(rates) if rates else 30.0
    return (1.0 / fps) + 1e-3


def _resolve_video_binding_target(
    spec: dict, scene_id: str, node: dict
) -> tuple[str, list[str] | None, str | None]:
    """Identify the authoring surface owning a spatial video element's content."""
    content_binding = node.get("content_binding")
    if isinstance(content_binding, dict) and isinstance(content_binding.get("input"), str):
        return "scene.bind", None, content_binding["input"]

    spatial = spec.get("spatial") or {}
    scene = (spatial.get("scenes") or {}).get(scene_id) or {}
    definitions = spatial.get("definitions") or {}
    path = list(node.get("occurrence_path") or [])
    if len(path) < 2:
        return "apply", None, None

    children = (scene.get("layout") or {}).get("children") or []
    instance_node = None
    instance_depth = None
    for depth, identity in enumerate(path[1:], start=1):
        match = next(
            (
                item
                for item in children
                if isinstance(item, dict)
                and item.get("id", item.get("instance_id")) == identity
            ),
            None,
        )
        if match is None:
            return "apply", None, None
        if "instance_id" in match:
            instance_node = match
            instance_depth = depth
            break
        children = match.get("children") or []

    if instance_node is None or instance_depth is None:
        return "apply", None, None

    instance_path = path[: instance_depth + 1]
    remaining = path[instance_depth + 1 :]
    if not remaining:
        return "apply", None, None

    definition = definitions.get(instance_node.get("definition_id"))
    if not isinstance(definition, dict):
        return "apply", None, None

    origin: dict[str, str | None] = {
        entry["name"]: entry["name"]
        for entry in definition.get("inputs", [])
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    customizations = instance_node.get("customizations") or []
    cur_children = definition.get("children") or []
    rel_prefix: list[str] = []
    leaf = None

    for step_index, identity in enumerate(remaining):
        candidates = list(cur_children) + [
            edit["node"]
            for edit in customizations
            if isinstance(edit, dict)
            and edit.get("op") == "child_add"
            and edit.get("path") == rel_prefix
            and isinstance(edit.get("node"), dict)
        ]
        match = next(
            (
                item
                for item in candidates
                if isinstance(item, dict)
                and item.get("id", item.get("instance_id")) == identity
            ),
            None,
        )
        if match is None:
            return "apply", None, None
        rel_prefix.append(identity)
        if step_index == len(remaining) - 1:
            leaf = match
            break
        if "instance_id" in match:
            nested_def = definitions.get(match.get("definition_id"))
            if not isinstance(nested_def, dict):
                return "apply", None, None
            bindings = match.get("bindings") or {}
            next_origin: dict[str, str | None] = {}
            for entry in nested_def.get("inputs", []):
                if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                    continue
                name = entry["name"]
                supplied = bindings.get(name)
                if isinstance(supplied, dict) and isinstance(supplied.get("forward"), str):
                    next_origin[name] = origin.get(supplied["forward"])
                else:
                    next_origin[name] = None
            origin = next_origin
            cur_children = nested_def.get("children") or []
        else:
            cur_children = match.get("children") or []

    if isinstance(leaf, dict):
        authored_content = leaf.get("content")
        if isinstance(authored_content, dict) and isinstance(authored_content.get("input"), str):
            root_input = origin.get(authored_content["input"])
            if root_input is not None:
                return "input.bind", instance_path, root_input
    return "apply", None, None


def spatial_video_sync_warnings(
    project: dict,
    old_spec: dict,
    new_spec: dict,
    *,
    old_timeline: ResolvedProject | None = None,
    new_timeline: ResolvedProject | None = None,
) -> list[dict]:
    """Warn when a scene start trim leaves a previously aligned spatial video out of sync.

    Preserves independently timed cutaways (different asset, or same asset already
    offset by more than one frame before the edit) and emits nothing for end-only
    trims or reorders that keep dialogue and picture starts aligned.
    """
    from moviestar.resolved import ResolvedProjectError, resolve_project
    from moviestar.spec import SpecValidationError
    from moviestar.timecodes import format_timecode

    old_spatial_scenes = (old_spec.get("spatial") or {}).get("scenes") or {}
    new_spatial_scenes = (new_spec.get("spatial") or {}).get("scenes") or {}
    if not old_spatial_scenes or not new_spatial_scenes:
        return []

    try:
        if old_timeline is None:
            old_timeline = resolve_project(project, old_spec)
        if new_timeline is None:
            new_timeline = resolve_project(project, new_spec)
    except (ResolvedProjectError, SpecValidationError):
        return []

    if old_timeline.shape != "scenes" or new_timeline.shape != "scenes":
        return []

    old_dialogue = _scene_dialogue_ranges(old_spec, old_timeline)
    new_dialogue = _scene_dialogue_ranges(new_spec, new_timeline)
    source_durations = {
        source["id"]: float(source["duration"]["seconds"])
        for source in project.get("sources", [])
        if isinstance(source, dict)
        and isinstance(source.get("id"), str)
        and isinstance(source.get("duration"), dict)
        and _finite_number(source["duration"].get("seconds"))
    }

    def iter_video_nodes(nodes: list[dict]):
        for node in nodes:
            if node.get("type") == "video":
                yield node
            yield from iter_video_nodes(node.get("children") or [])

    warnings: list[dict] = []
    for scene_id, new_info in new_dialogue.items():
        if scene_id not in new_spatial_scenes or scene_id not in old_spatial_scenes:
            continue
        old_info = old_dialogue.get(scene_id)
        if old_info is None or old_info["source_id"] != new_info["source_id"]:
            continue
        if abs(new_info["start_s"] - old_info["start_s"]) <= TIMING_EPSILON_S:
            continue
        try:
            expanded = expand_spatial_scene(new_spec, scene_id)
        except SpatialModelError:
            continue

        asset_id = new_info["source_id"]
        tolerance_s = _alignment_tolerance_s(project, asset_id, new_timeline)
        scene_name = new_info["scene_name"]
        scene_label = (
            f"{scene_name!r}"
            if scene_name == scene_id
            else f"{scene_name!r} (id {scene_id!r})"
        )

        for node in iter_video_nodes(expanded["children"]):
            content = node.get("content")
            if not isinstance(content, dict) or content.get("asset_id") != asset_id:
                continue
            source = content.get("source")
            if source is None:
                duration = source_durations.get(asset_id)
                if duration is None:
                    continue
                pic_start_s, pic_end_s = 0.0, round(duration, 12)
            else:
                pic_start_s = round(float(source["start"]), 12)
                pic_end_s = round(float(source["end"]), 12)

            old_diff = abs(pic_start_s - old_info["start_s"])
            new_diff = abs(pic_start_s - new_info["start_s"])
            if old_diff > tolerance_s or new_diff <= tolerance_s:
                continue

            occurrence_path = list(node["occurrence_path"])
            element_id = occurrence_path[-1]
            path_str = "/".join(occurrence_path)
            offset_s = round(pic_start_s - new_info["start_s"], 6)
            direction = "behind" if offset_s < 0 else "ahead of"
            pic_from = format_timecode(pic_start_s)["text"]
            pic_to = format_timecode(pic_end_s)["text"]
            dlg_from = format_timecode(new_info["start_s"])["text"]
            dlg_to = format_timecode(new_info["end_s"])["text"]
            suggested_end_s = (
                new_info["end_s"]
                if new_info["end_s"] > new_info["start_s"]
                else round(new_info["start_s"] + 0.001, 12)
            )
            suggested_value = {
                "asset_id": asset_id,
                "source": {"start": new_info["start_s"], "end": suggested_end_s},
            }

            binding_kind, instance_path, input_name = _resolve_video_binding_target(
                new_spec, scene_id, node
            )
            if binding_kind == "scene.bind" and input_name is not None:
                realign = {
                    "method": "composition model edit",
                    "request": {
                        "op": "scene.bind",
                        "target": {"scene_id": scene_id},
                        "input": input_name,
                        "value": suggested_value,
                    },
                }
                hint = (
                    f"Realign video element {element_id!r} by running "
                    f"'moviestar composition model edit' with op 'scene.bind' for "
                    f"scene {scene_id!r}, input {input_name!r}, and source "
                    f"{dlg_from}-{dlg_to} (inspect with "
                    f"'moviestar composition model inspect {scene_id}')."
                )
            elif binding_kind == "input.bind" and instance_path is not None and input_name is not None:
                realign = {
                    "method": "composition model edit",
                    "request": {
                        "op": "input.bind",
                        "target": {"occurrence_path": instance_path},
                        "input": input_name,
                        "value": suggested_value,
                    },
                }
                hint = (
                    f"Realign video element {element_id!r} by running "
                    f"'moviestar composition model edit' with op 'input.bind' on "
                    f"target {'/'.join(instance_path)!r}, input {input_name!r}, "
                    f"and source {dlg_from}-{dlg_to} (inspect with "
                    f"'moviestar composition model inspect {scene_id}')."
                )
            else:
                realign = {
                    "method": "composition model apply",
                    "occurrence_path": occurrence_path,
                    "content": suggested_value,
                }
                hint = (
                    f"Realign video element {element_id!r} ({path_str}) by updating "
                    f"its content.source to {dlg_from}-{dlg_to} and applying with "
                    f"'moviestar composition model apply' (inspect with "
                    f"'moviestar composition model inspect {scene_id}')."
                )

            warnings.append(
                {
                    "code": "spatial_video_source_out_of_sync",
                    "severity": "warning",
                    "scene_id": scene_id,
                    "scene": scene_name,
                    "element_id": element_id,
                    "occurrence_path": occurrence_path,
                    "asset_id": asset_id,
                    "picture_source": {
                        "start_s": pic_start_s,
                        "end_s": pic_end_s,
                        "from": pic_from,
                        "to": pic_to,
                    },
                    "dialogue_source": {
                        "start_s": new_info["start_s"],
                        "end_s": new_info["end_s"],
                        "from": dlg_from,
                        "to": dlg_to,
                    },
                    "previous_dialogue_source_start_s": old_info["start_s"],
                    "offset_s": offset_s,
                    "realign": realign,
                    "message": (
                        f"Scene {scene_label} video element {element_id!r} ({path_str}) "
                        f"stays on source {pic_from}-{pic_to} ({pic_start_s:.3f}s) "
                        f"while dialogue from {asset_id!r} now starts at {dlg_from} "
                        f"({new_info['start_s']:.3f}s) — picture is "
                        f"{abs(offset_s):.3f}s {direction} dialogue."
                    ),
                    "hint": hint,
                }
            )
    return warnings
