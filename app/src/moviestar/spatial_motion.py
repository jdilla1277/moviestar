"""Deterministic visual motion on the canonical scene-result clock.

Tracks are independent, ease between keys, and hold their endpoint values.
Omitting easing preserves linear interpolation.
Translation is in CSS pixels or percent of the target's untransformed box.
Scale uses the top-left origin; opacity multiplies the resolved base opacity.
Rotation is clockwise, in unwrapped degrees, about its own pixel/percent pivot.
"""

from math import isfinite
import re


class SpatialMotionError(ValueError):
    """A visual motion track cannot be sampled unambiguously."""


_TRANSLATION = re.compile(r'^([+-]?(?:\d+(?:\.\d*)?|\.\d+))(px|%)$')
_LENGTH_PROPERTIES = {'translate_x', 'translate_y', 'rotate_origin_x', 'rotate_origin_y'}
_PROPERTIES = _LENGTH_PROPERTIES | {'scale', 'scale_x', 'scale_y', 'opacity', 'rotate'}
# CSS Easing Level 1 keyword control points. All three have y1=0, y2=1.
_EASING = {'linear': None, 'ease-in': (.42, 1), 'ease-out': (0, .58),
           'ease-in-out': (.42, .58)}


def _eased_fraction(fraction: float, easing: str) -> float:
    if easing == 'linear' or fraction in (0, 1):
        return fraction
    x1, x2 = _EASING[easing]
    # Progress is x, not the Bezier parameter. These named curves are monotone
    # in x, so a fixed bisection gives deterministic bounded evaluation.
    low, high = 0.0, 1.0
    for _ in range(40):
        t = (low + high) / 2
        x = 3 * (1 - t)**2 * t * x1 + 3 * (1 - t) * t**2 * x2 + t**3
        if x < fraction:
            low = t
        else:
            high = t
    t = (low + high) / 2
    return t * t * (3 - 2 * t)


def _number(value: object) -> bool:
    try:
        return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value)
    except OverflowError:
        return False


def _value(value: object, property: str, path: str) -> tuple[float, str]:
    if property in _LENGTH_PROPERTIES:
        if _number(value):
            return float(value), 'px'
        match = _TRANSLATION.fullmatch(value) if isinstance(value, str) else None
        if match and isfinite(float(match[1])):
            return float(match[1]), match[2]
        raise SpatialMotionError(f'{path}: use finite pixels (number or px) or a percentage')
    if not _number(value) or (property in {'scale', 'scale_x', 'scale_y'} and value <= 0) or (property == 'opacity' and not 0 <= value <= 1):
        domain = ('positive scale' if property in {'scale', 'scale_x', 'scale_y'} else
                  'rotation degrees' if property == 'rotate' else 'opacity from 0 to 1')
        raise SpatialMotionError(f'{path}: expected finite {domain}')
    return float(value), ''


def validate_motion(motion: object, path: str) -> None:
    if not isinstance(motion, dict) or set(motion) - _PROPERTIES:
        raise SpatialMotionError(f'{path}: expected translate_x, translate_y, scale, scale_x, scale_y, opacity, rotate, rotate_origin_x, or rotate_origin_y tracks')
    for property, frames in motion.items():
        where = f'{path}.{property}'
        if not isinstance(frames, list) or not frames:
            raise SpatialMotionError(f'{where}: expected one or more keyframes')
        previous, unit = -1, None
        for index, frame in enumerate(frames):
            here = f'{where}[{index}]'
            if (not isinstance(frame, dict) or not {'at', 'value'} <= set(frame)
                    or set(frame) - {'at', 'value', 'easing'}):
                raise SpatialMotionError(f'{here}: expected at (scene seconds), value, and optional easing')
            easing = frame.get('easing', 'linear')
            if not isinstance(easing, str) or easing not in _EASING:
                raise SpatialMotionError(f'{here}.easing: use linear, ease-in, ease-out, or ease-in-out')
            at = frame['at']
            if not _number(at) or at < 0 or at <= previous:
                raise SpatialMotionError(f'{here}.at: use finite non-negative, strictly increasing scene seconds')
            _, current_unit = _value(frame['value'], property, f'{here}.value')
            if unit is not None and current_unit != unit:
                raise SpatialMotionError(f'{where}: every keyframe must use the same unit')
            previous, unit = at, current_unit


def sample_motion(motion: dict, scene_time_s: float, path: str) -> dict:
    validate_motion(motion, path)
    if not _number(scene_time_s) or scene_time_s < 0:
        raise SpatialMotionError(f'{path}: motion needs a finite non-negative scene_time_s')
    result = {'scene_time_s': scene_time_s, 'translate_x': '0px', 'translate_y': '0px',
              'scale': 1, 'opacity': 1}
    if 'rotate' in motion:
        result.update(rotate=0, rotate_origin_x='50%', rotate_origin_y='50%')
    for property, frames in motion.items():
        left = right = frames[0]
        for frame in frames:
            right = frame
            if frame['at'] >= scene_time_s:
                break
            left = frame
        a, unit = _value(left['value'], property, path)
        b, _ = _value(right['value'], property, path)
        fraction = (max(0, min(1, (scene_time_s - left['at']) / (right['at'] - left['at'])))
                    if right['at'] > left['at'] else 0)
        fraction = _eased_fraction(fraction, left.get('easing', 'linear'))
        # Weighted endpoints avoid overflow from subtracting opposite signed values.
        value = a * (1 - fraction) + b * fraction
        result[property] = f'{value:.12g}{unit}' if unit else value
    for axis in ('scale_x', 'scale_y'):
        effective = result['scale'] * result.get(axis, 1)
        if not _number(effective) or effective <= 0:
            raise SpatialMotionError(f'{path}.{axis}: combined scale must be finite and positive')
    return result
