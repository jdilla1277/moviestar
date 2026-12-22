"""Attribution must not double-count child work or hide render failures."""
from pathlib import Path
import runpy
import sys

import pytest

Stages=runpy.run_path(str(Path(__file__).parents[2]/'experiments/spatial_stream_performance/stages.py'))['Stages']


def test_memory_benchmark_requires_zero_swap(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    script = Path(__file__).parents[2] / "experiments/spatial_stream_performance/measure.py"
    require_no_swap = runpy.run_path(str(script))["require_no_swap"]
    meminfo = tmp_path / "meminfo"
    require_no_swap({"memory.swap.max": "0"}, meminfo)
    meminfo.write_text("MemTotal: 123 kB\nSwapTotal:      0 kB\n")
    require_no_swap({"memory.swap.max": "max", "memory.swap.current": "0"}, meminfo)
    for limits in [{"memory.swap.max": "4096"}, {"memory.swap.max": "invalid"},
                   {"memory.swap.max": "max", "memory.swap.current": "1"}]:
        with pytest.raises(AssertionError):
            require_no_swap(limits, meminfo)
    for row in ["SwapTotal: 1024 kB", "SwapFree: 0 kB", "SwapTotal: ?"]:
        meminfo.write_text(row)
        with pytest.raises(AssertionError):
            require_no_swap({"memory.swap.max": "max"}, meminfo)


def test_nested_wall_attribution_and_failure_identity(monkeypatch):
    clock=iter([0,1,3,5,6,9])
    monkeypatch.setitem(Stages.wrap.__globals__,'perf_counter',lambda:next(clock))
    profile=Stages()
    child=profile.wrap('child',lambda:42)
    parent=profile.wrap('parent',lambda:child())
    assert parent()==42
    failure=ValueError('original render failure')
    def broken():raise failure
    with pytest.raises(ValueError) as raised:profile.wrap('broken',broken)()
    assert raised.value is failure and not profile.stack
    rows=profile.report()['stages']
    assert rows['child']=={'calls':1,'inclusive_s':2,'exclusive_s':2}
    assert rows['parent']=={'calls':1,'inclusive_s':5,'exclusive_s':3}
    assert rows['broken']=={'calls':1,'inclusive_s':3,'exclusive_s':3}
