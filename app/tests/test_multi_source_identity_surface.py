"""Collect the isolated design checks in normal CI without shipping the mock."""
from pathlib import Path
import runpy

_surface = Path(__file__).resolve().parents[2] / 'experiments/multi_source_identity_surface/test_surface.py'
globals().update({name: value for name, value in runpy.run_path(str(_surface)).items()
                  if name.startswith('test_')})
