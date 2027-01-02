"""Reuse independently verified silent clips across local scene exports."""

from dataclasses import dataclass, field
from pathlib import Path

from moviestar import spatial_clip_keys
from moviestar.spatial_clip_store import Clip, ClipStore, cache_budget
from moviestar.spatial_video import _frame_count


class SpatialInputsChanged(ValueError):
    """Reused clips can no longer be trusted for the assembled movie."""


@dataclass
class ExportCache:
    store: ClipStore
    inputs: spatial_clip_keys.ExportInputs
    clips: list[Clip]
    scenes: list[str]
    misses: list[int] = field(default_factory=list)
    preset: bool = False

    def pin(self):
        return self.store.pin(clip.key for clip in self.clips)

    def stage(self, index: int) -> bool:
        if self.store.stage(self.clips[index]):
            return True
        self.misses.append(index)
        return False

    def check_retry_inputs(self):
        """A failed preset join may retry only against the original inputs."""
        environment = spatial_clip_keys.renderer_fingerprint(self.store.project, preset=True)
        if environment != self.inputs.environment or not self.inputs.files_unchanged():
            raise SpatialInputsChanged("Scene inputs changed or could not be verified during export.")

    def finish(self) -> dict:
        # Wait until the entire movie has been assembled and checked. All
        # planned hits are now independent copies, so eviction is safe.
        reused = len(self.clips) - len(self.misses)
        # Only newly encoded clips depend on the renderer during assembly.
        # Always check authored paths, even when every clip was a hit.
        environment = self.inputs.environment
        if self.misses:
            environment = spatial_clip_keys.renderer_fingerprint(
                self.store.project, **({"preset": True} if self.preset else {}),
            )
        if not self.inputs.files_unchanged() or (
            environment is not None and environment != self.inputs.environment
        ):
            if reused:
                raise SpatialInputsChanged("Scene inputs changed during export.")
            return _bypassed("unverified_environment", self.scenes)
        receipt = dict(status="enabled", reason=None, reused=reused, rendered=len(self.misses),
                       rendered_scene_ids=list(dict.fromkeys(self.scenes[i] for i in self.misses)))
        if environment is None:
            # A probe timeout prevents publication but is not evidence of a change.
            if not reused:
                return _bypassed("unverified_environment", self.scenes)
            return dict(receipt, write_skipped_reason="unverified_environment")
        published = 0
        for index in self.misses:
            if self.store.publish(self.clips[index]):
                published += 1
        if published:
            from moviestar.scene_expiry import register
            register(self.store.project)
        if not reused and not published:
            return _bypassed("store_unavailable", self.scenes)
        return receipt


def _bypassed(reason, scenes):
    return dict(status="bypassed", reason=reason, reused=0, rendered=len(scenes),
                rendered_scene_ids=list(dict.fromkeys(scene for scene in scenes if scene)))


def plan_cache(artifacts, *, project_root: Path, timeline, from_s, to_s, preview,
               review, render_size, needs_finish, dry_run):
    """Return a session and the initial receipt. Dry plans never inspect the store."""
    plans = artifacts["render_plans"]
    scenes = [plan["scene"].get("id") for plan in plans]
    budget = cache_budget()
    request = dict(local_cache_requested=True, budget_bytes=budget, command="export",
                   from_s=from_s, to_s=to_s, preview=preview, review=review,
                   render_size=render_size, needs_finish=needs_finish)
    reason = None
    if not budget:
        reason = "disabled"
    elif not artifacts.get("preset_copy") and not any(plan.get("spatial_render") for plan in plans):
        reason = "non_spatial_composition"
    elif not spatial_clip_keys.eligible_for_reuse(
        **request, stream_copy_scenes=artifacts["stream_copy_scenes"],
        video_encoder=artifacts["video_encoder"],
    ):
        if preview or review or render_size or from_s or to_s is not None:
            reason = "unsupported_mode"
        elif artifacts["video_encoder"] != "x264":
            reason = "unsupported_encoder"
        else:
            reason = "unsupported_plan"
    if dry_run:
        return None, dict(status="would_bypass" if reason else "would_enable", reason=reason)
    if reason:
        return None, _bypassed(reason, scenes)

    inputs = spatial_clip_keys.ExportInputs()
    preset = artifacts.get("preset_copy", False)
    try:
        if preset:
            from moviestar import preset_clip_keys
            inputs.environment = spatial_clip_keys.renderer_fingerprint(project_root / "moviestar", preset=True)
            keys = preset_clip_keys.clip_keys(artifacts, inputs) if inputs.environment else None
        else:
            keys = spatial_clip_keys.plan_export_keys(
                artifacts=artifacts, project_root=project_root, timeline=timeline,
                inputs=inputs, dry_run=False, **request,
            )
    except (OSError, ValueError, RuntimeError, ImportError):
        keys = None
    if not keys:
        return None, _bypassed("unverified_environment", scenes)
    clips = [Clip(key, path, *plan["canvas_tuple"], plan["output_fps"], _frame_count(plan),
                  b_frames=artifacts.get("preset_b_frames", False))
             for key, path, plan in zip(keys, artifacts["scene_clip_paths"], plans, strict=True)]
    store = ClipStore(project_root / "moviestar", budget=budget)
    return ExportCache(store, inputs, clips, scenes, preset=preset), None
