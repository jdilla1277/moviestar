"""Cold and warm paths for private, disposable video-only intermediates."""

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from click.testing import CliRunner
import pytest

from moviestar.cli import cli
from moviestar import spatial_clip_store as cache
from moviestar.spatial_clip_store import Clip, ClipStore

A, B, C = (letter * 64 for letter in "abc")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "moviestar"
    directory.mkdir()
    (directory / "project.json").write_text("{}")
    return directory


@pytest.fixture
def clip(tmp_path):
    source = tmp_path / "source.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=size=96x64:rate=30", "-frames:v", "4", "-c:v", "libx264",
                    "-bf", "0", "-pix_fmt", "yuv420p", str(source)], check=True)
    return Clip(A, source, 96, 64, 30, 4)


def test_verified_independent_copy_across_processes(workspace, clip, tmp_path):
    store = ClipStore(workspace)
    assert store.publish(clip)
    target = tmp_path / "out.mp4"
    entry = store.root / A
    payload = (entry / "manifest.json").read_text()
    assert str(tmp_path) not in payload and "source.mp4" not in payload
    assert (entry / "video.bin").stat().st_mode & 0o077 == 0
    script = """
from pathlib import Path
from moviestar.spatial_clip_store import Clip, ClipStore
store = ClipStore(Path("moviestar"))
assert store.stage(Clip("a" * 64, Path("out.mp4"), 96, 64, 30, 4))
"""
    subprocess.run([sys.executable, "-c", script], cwd=tmp_path, check=True)
    assert target.read_bytes() == clip.path.read_bytes()
    target.write_bytes(b"changed")
    assert not store.stage(replace(clip, path=target))
    assert target.read_bytes() == b"changed"
    assert (entry / "video.bin").read_bytes() == clip.path.read_bytes()


def test_zero_budget_and_unsafe_keys_do_no_io(workspace, clip, monkeypatch):
    monkeypatch.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
    store = ClipStore(workspace)
    assert not store.publish(clip)
    assert not store.stage(replace(clip, path=Path("unused.mp4")))
    assert not (workspace / ".cache").exists()
    monkeypatch.delenv("MOVIESTAR_SCENE_CACHE_BYTES")
    for key in ["../other", "a" * 63, "z" * 64, A + "/x"]:
        assert not ClipStore(workspace).publish(replace(clip, key=key))
    assert not (workspace / ".cache").exists()


def test_bad_media_or_wrong_profile_never_published(workspace, clip, tmp_path):
    store = ClipStore(workspace)
    for changes in (dict(width=98), dict(height=60), dict(frames=3), dict(fps=25)):
        assert not store.publish(replace(clip, **changes))
    audio = tmp_path / "audio.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(clip.path),
                    "-f", "lavfi", "-i", "anullsrc", "-c:v", "copy", "-shortest", str(audio)],
                   check=True)
    assert not store.publish(replace(clip, path=audio))
    clip.path.write_bytes(b"invalid")
    assert not store.publish(clip)
    assert not (store.root / A).exists()


@pytest.mark.parametrize("damage", ["digest", "key", "manifest", "timestamps", "expected"])
def test_corrupt_hit_falls_back_without_partial_output(workspace, clip, tmp_path, damage):
    store = ClipStore(workspace)
    assert store.publish(clip)
    entry = store.root / A
    manifest = entry / "manifest.json"
    target = replace(clip, path=tmp_path / "staged.mp4")
    if damage == "digest":
        with (entry / "video.bin").open("r+b") as output:
            output.write(b"x")
    elif damage == "manifest":
        manifest.write_text("{")
    elif damage == "expected":
        target = replace(target, frames=5)
    else:
        data = json.loads(manifest.read_text())
        data["key" if damage == "key" else "fps"] = B if damage == "key" else 15
        manifest.write_text(json.dumps(data))
    assert not store.stage(target)
    assert not target.path.exists()
    assert store.publish(clip)
    assert store.stage(replace(clip, path=target.path))


def test_budget_eviction_and_pins(workspace, clip, tmp_path):
    store = ClipStore(workspace)
    assert store.publish(clip)
    cost = sum(p.stat().st_size for p in (store.root / A).iterdir())
    tiny = ClipStore(workspace, budget=cost - 1)
    assert not tiny.publish(replace(clip, key=B))
    assert (store.root / A).exists()
    store = ClipStore(workspace, budget=cost * 2)
    assert store.publish(replace(clip, key=B))
    os.utime(store.root / A, (1, 1))
    os.utime(store.root / B, (2, 2))
    with store.pin([A, A, B]):
        assert not store.publish(replace(clip, key=C))
    with store.pin([A]):
        assert store.publish(replace(clip, key=C))
    assert {p.name for p in store.root.iterdir()} == {A, C}
    assert store.stage(replace(clip, path=tmp_path / "hit.mp4"))
    os.utime(store.root / C, (1, 1))
    assert store.publish(replace(clip, key=B))
    assert {p.name for p in store.root.iterdir()} == {A, B}


def invoke(*args, ok=True):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == (0 if ok else 1), result.output
    return json.loads(result.stdout)


def test_cleanup_preview_force_and_busy(workspace, clip):
    store = ClipStore(workspace)
    assert invoke("clean", "--scene-cache", "--dry-run")["status"] == "nothing_to_clean"
    assert not (workspace / ".cache").exists()
    assert store.publish(clip)
    sibling = workspace / ".cache" / "other"
    sibling.write_text("keep")
    preview = invoke("clean", "--scene-cache", "--dry-run")
    assert preview["status"] == "would_clean" and preview["files_count"] == 2
    assert preview["bytes_count"] == sum(p.stat().st_size for p in (store.root / A).iterdir())
    with store.pin([A]):
        invoke("clean", "--scene-cache", "--force", ok=False)
    for flags in ([], ["--clips", "--force"], ["--force", "--dry-run"]):
        invoke("clean", "--scene-cache", *flags, ok=False)
    assert (store.root / A).exists()
    assert invoke("clean", "--scene-cache", "--force")["status"] == "cleaned"
    assert not store.root.exists()
    assert invoke("clean", "--scene-cache", "--force")["status"] == "nothing_to_clean"
    assert sibling.read_text() == "keep"
    assert clip.path.exists() and (workspace / "project.json").exists()


@pytest.mark.parametrize("location", [".cache", ".cache/scene-video", ".cache/scene-video/v1"])
def test_symlinked_store_refused(workspace, tmp_path, clip, location):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / location
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside, target_is_directory=True)
    assert not ClipStore(workspace).publish(clip)
    invoke("clean", "--scene-cache", "--force", ok=False)
    assert not list(outside.iterdir())


def test_unmanaged_files_and_symlinks_survive_cleanup(workspace, clip):
    store = ClipStore(workspace)
    assert store.publish(clip)
    keep = store.root / "notes"
    keep.write_text("keep")
    invoke("clean", "--scene-cache", "--force", ok=False)
    assert keep.read_text() == "keep" and (store.root / A).exists()
    keep.unlink()
    video = store.root / A / "video.bin"
    video.unlink()
    video.symlink_to(clip.path)
    assert not store.stage(replace(clip, path=Path("bad.mp4")))
    invoke("clean", "--scene-cache", "--force", ok=False)
    assert video.is_symlink() and clip.path.exists()


def test_protected_output_real_and_dry_run(workspace, tmp_path):
    folder = workspace / ".cache"
    folder.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    for dest in (folder, alias):
        for flags in ([], ["--dry-run"]):
            result = invoke("export", "--out", str(dest / "output.mp4"), *flags, ok=False)
            assert ".cache" in result["error"]
    assert not list(folder.iterdir())


def test_failed_copy_and_abandoned_write_are_disposable(workspace, clip, monkeypatch):
    store = ClipStore(workspace)
    assert store.publish(clip)
    with monkeypatch.context() as patch:
        def full(source, output):
            output.write(b"partial")
            raise OSError("disk full")
        patch.setattr(cache, "_copy", full)
        assert not store.publish(replace(clip, key=B))
        assert not store.stage(replace(clip, path=Path("retry.mp4")))
    assert not Path("retry.mp4").exists()
    assert list(store.root.iterdir()) == [store.root / A]
    leftover = store.root / (".partial-" + "1" * 32)
    leftover.mkdir()
    (leftover / "video.bin").write_bytes(b"partial")
    assert store.publish(replace(clip, key=B))
    assert not leftover.exists()
    assert store.stage(replace(clip, path=Path("retry.mp4")))


def test_busy_writer_and_concurrent_cleanup(workspace, clip, monkeypatch):
    store = ClipStore(workspace)
    assert store.publish(clip)
    with cache._lock(store.root.parent, exclusive=True):
        assert not store.publish(replace(clip, key=B))
        assert not store.stage(replace(clip, path=Path("busy.mp4")))
    copy = cache._copy

    def during_publish(source, output):
        with pytest.raises(BlockingIOError):
            store.clean(force=True)
        assert (store.root / A).exists()
        assert not (store.root / B).exists()
        return copy(source, output)

    monkeypatch.setattr(cache, "_copy", during_publish)
    assert store.publish(replace(clip, key=B))


def test_hash_checked_before_parsing_cached_media(workspace, clip, monkeypatch):
    store = ClipStore(workspace)
    assert store.publish(clip)
    (store.root / A / "video.bin").write_bytes(b"corrupt")
    monkeypatch.setattr(cache, "_manifest", lambda *args: pytest.fail("parsed damaged video"))
    assert not store.stage(replace(clip, path=Path("retry.mp4")))


def test_private_cache_git_and_sharing(workspace, tmp_path, clip):
    store = ClipStore(workspace)
    assert store.publish(clip)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for path in (store.root / A).iterdir():
        subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=tmp_path, check=True)
        assert path.stat().st_mode & 0o077 == 0
    alias = tmp_path / "alias.mp4"
    alias.symlink_to(store.root / A / "video.bin")
    invoke("share", str(alias), "--dry-run", ok=False)


def test_cache_target_refused_in_watch(workspace):
    for flags in ([], ["--dry-run"]):
        result = invoke("watch", "--from", "0", "--to", "1", "--out",
                        "moviestar/.cache/movie.mp4", *flags, ok=False)
        assert ".cache" in result["error"]


@pytest.mark.parametrize("fps,frames", [(30, 1), (30000 / 1001, 31)])
def test_production_intermediates_round_trip(workspace, tmp_path, fps, frames):
    from moviestar.ffmpeg import build_render_layout_video_command

    mp4 = tmp_path / "scene.mp4"
    command = build_render_layout_video_command(
        [], str(mp4), (96, 64), frames / fps, output_fps=fps,
        frame_stream=True, stream_copy_compatible=True,
    )
    subprocess.run(command, input=bytes([45]) * 96 * 64 * 3 * frames, capture_output=True, check=True)
    store = ClipStore(workspace)
    source = Clip(A, mp4, 96, 64, fps, frames)
    staged = replace(source, path=tmp_path / "staged.mp4")
    assert store.publish(source)
    assert store.stage(staged)
    assert staged.path.read_bytes() == mp4.read_bytes()


def test_cache_symlink_cannot_block_unrelated_outputs(workspace, tmp_path):
    (workspace / ".cache").symlink_to(tmp_path)
    cache.protect_output(workspace, tmp_path / "finished.mp4")


def test_uploads_refuse_cache_alias_before_connecting(workspace, tmp_path, clip):
    store = ClipStore(workspace)
    assert store.publish(clip)
    alias = tmp_path / "finished.mp4"
    alias.symlink_to(store.root / A / "video.bin")
    assert invoke("upload", str(alias), "--dry-run", ok=False)["status"] == "invalid_file"
    assert invoke("cloud", "assets", "create", str(alias), ok=False)["status"] == "unsupported_format"
    result = invoke("shares", "replace", "123e4567-e89b-42d3-a456-426614174001", str(alias),
                    "--dry-run", ok=False)
    assert result["status"] == "invalid_file"


def test_corrupt_pinned_hit_can_be_repaired_during_export(workspace, clip):
    store = ClipStore(workspace)
    assert store.publish(clip)
    (store.root / A / "video.bin").write_bytes(b"damaged")
    with store.pin([A, A]):
        assert not store.stage(replace(clip, path=Path("miss.mp4")))
        assert store.publish(clip)
        assert store.stage(replace(clip, path=Path("repaired.mp4")))
    assert Path("repaired.mp4").read_bytes() == clip.path.read_bytes()


def test_last_staged_occurrence_releases_only_its_pin(workspace, clip):
    store = ClipStore(workspace)
    assert store.publish(clip)
    assert store.publish(replace(clip, key=B))
    store.budget = store.clean(force=False)[2]
    with store.pin([A, B, A]):
        assert store.stage(replace(clip, path=Path("one.mp4")))
        assert not store.publish(replace(clip, key=C))
        assert store.stage(replace(clip, path=Path("two.mp4")))
        assert store.publish(replace(clip, key=C))
        assert {p.name for p in store.root.iterdir()} == {B, C}


def test_preview_ignores_inflight_bytes_and_reaps_failed_writes(workspace, clip, monkeypatch):
    store = ClipStore(workspace)
    assert store.publish(clip)
    original = store.clean(force=False)

    def interrupted(source, output):
        output.write(b"partial")
        output.flush()
        assert store.clean(force=False) == original
        with pytest.raises(BlockingIOError):
            store.clean(force=True)
        raise OSError("interrupted")

    monkeypatch.setattr(cache, "_copy", interrupted)
    assert not store.publish(replace(clip, key=B))
    assert store.clean(force=False) == original
    assert list(store.root.iterdir()) == [store.root / A]


def test_busy_and_unsafe_cleanup_have_hints(workspace, clip):
    store = ClipStore(workspace)
    assert store.publish(clip)
    with store.pin([A]):
        assert invoke("clean", "--scene-cache", "--force", ok=False)["hint"]
    (store.root / "unmanaged").touch()
    assert invoke("clean", "--scene-cache", "--force", ok=False)["hint"]


@pytest.mark.parametrize("args", [
    "export --dry-run --out", "watch --from 0 --to 1 --out", "clip --from 0 --to 1 --out",
    "screenshot --at 0 --out", "screenshot --at 0 --at 1 --out-dir", "storyboard --out",
    "audio inspect --from 0 --to 1 --out", "audio dump --out", "layouts preview single --out",
    "scenes motion target --at 0 --out", "scenes motion dump --out", "overlays dump --out",
    "composition model layout --at 0 --out", "composition model preview --at 0 --out",
    "composition model preview --at 0 --out ok.png --layout-out",
])
def test_workspace_writers_reject_aliased_cache_before_writes(workspace, tmp_path, args):
    folder = workspace / ".cache"
    folder.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    result = invoke(*args.split(), str(alias / "nested" / "bad.mp4"), ok=False)
    assert ".cache" in result["error"] and result["hint"]
    assert not list(folder.iterdir())


def test_batch_checks_all_output_paths_before_creating_parents(workspace, clip):
    (workspace / "project.json").write_text(json.dumps({"sources": [
        {"id": "cam", "path": str(clip.path), "duration": {"seconds": 1}, "fps": 30}
    ]}))
    Path("recipe.json").write_text(json.dumps({"clips": [
        {"from": "0", "to": "0.1", "out": "valid/first.mp4"},
        {"from": "0", "to": "0.1", "out": "moviestar/.cache/nested/next.mp4"},
    ]}))
    result = invoke("batch", "recipe.json", ok=False)
    assert ".cache" in result["error"] and result["hint"]
    assert not Path("valid").exists() and not (workspace / ".cache").exists()


def test_cached_media_cannot_become_workspace_input(workspace, clip, tmp_path):
    from moviestar.project import create_workspace

    store = ClipStore(workspace)
    assert store.publish(clip)
    alias = tmp_path / "alias.mp4"
    alias.symlink_to(store.root / A / "video.bin")
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError, match="cache"):
        create_workspace([str(alias)], None, cwd=other, transcribe=False, frames=False)
    assert not list(other.iterdir())
    result = invoke("load", str(alias), "--force", "--no-transcribe", ok=False)
    assert "cache" in result["error"] and result["hint"]
    assert (workspace / "project.json").read_text() == "{}" and alias.exists()


def test_direct_spatial_renderer_rejects_private_destination(workspace, capsys):
    from moviestar.spatial_video import spatial_video_command

    with pytest.raises(SystemExit):
        spatial_video_command(project={}, spec={}, command="export", dry_run=True,
                              output=str(workspace / ".cache" / "bad.mp4"))
    result = json.loads(capsys.readouterr().out)
    assert ".cache" in result["error"] and result["hint"]


def test_default_watch_target_inside_cache_is_rejected(workspace, monkeypatch):
    folder = workspace / ".cache"
    folder.mkdir()
    monkeypatch.chdir(folder)
    result = invoke("watch", "--from", "0", "--to", "1", "--dry-run", ok=False)
    assert ".cache" in result["error"] and result["hint"]


def test_failed_write_defers_removal_until_after_preview(workspace, clip, monkeypatch):
    from contextlib import ExitStack

    store = ClipStore(workspace)
    assert store.publish(clip)
    with ExitStack() as preview:
        def interrupted(source, output):
            preview.enter_context(cache._lock(store.root.parent, exclusive=False))
            raise OSError("interrupted")

        monkeypatch.setattr(cache, "_copy", interrupted)
        assert not store.publish(replace(clip, key=B))
        assert len(list(store.root.glob(".partial-*"))) == 1
    assert store.clean(force=False)[1] == 3
    assert store.clean(force=True)[1] == 3
    assert not store.root.exists()


def test_cache_error_command_is_independent_of_launcher(workspace):
    result = CliRunner().invoke(cli, ["audio", "dump", "--out", "moviestar/.cache/mix.json"],
                                prog_name="python -m moviestar.cli")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["command"] == "audio dump"


def test_cross_project_expiration_respects_hits_and_pins(workspace, clip, tmp_path):
    from moviestar import scene_expiry

    other = tmp_path / "another" / "moviestar"
    other.mkdir(parents=True)
    store = ClipStore(workspace)
    for key in (A, B, C):
        assert store.publish(replace(clip, key=key))
    # Simulate an old cache, including an unused version of an active scene.
    for key in (A, B, C):
        os.utime(store.root / key, (100, 100))
    assert store.stage(replace(clip, key=B, path=tmp_path / "hit.mp4"))
    movie = workspace / "finished.mp4"
    movie.write_bytes(b"keep")
    scene_expiry.maintain(workspace, now=100 + 14 * 86400 - 1)
    assert (store.root / A).exists()
    with store.pin([C]):
        scene_expiry.maintain(other, now=100 + 14 * 86400)
        assert not (store.root / A).exists()
        assert (store.root / C).exists()
    scene_expiry.maintain(other, now=100 + 14 * 86400 + 1)
    assert not (store.root / C).exists()
    assert (store.root / B / "video.bin").read_bytes() == clip.path.read_bytes()
    assert movie.read_bytes() == b"keep"


def test_expiry_refuses_replaced_store_and_unsafe_entries(workspace, clip, tmp_path):
    from moviestar import scene_expiry

    store = ClipStore(workspace)
    assert store.publish(clip)
    assert store.publish(replace(clip, key=B))
    extra = store.root / A / "mine.mp4"
    extra.write_bytes(b"keep")
    video = store.root / B / "video.bin"
    video.unlink()
    video.symlink_to(clip.path)
    scene_expiry.maintain(workspace, now=1e10)
    assert extra.exists() and video.is_symlink() and clip.path.exists()
    assert store.publish(replace(clip, key=C)) is False  # unsafe siblings
    extra.unlink()
    video.unlink()
    assert store.publish(replace(clip, key=C))
    scene_expiry.maintain(workspace)
    old = store.root.with_name("moved")
    store.root.rename(old)
    store.root.symlink_to(old)
    scene_expiry.maintain(tmp_path / "other", now=1e10)
    assert (old / C / "video.bin").exists()
    store.root.unlink()
    shutil.copytree(old, store.root)
    scene_expiry.maintain(tmp_path / "other", now=1e10)
    assert (store.root / C / "video.bin").exists()


def test_expiry_rejects_unrecognized_manifest(workspace, clip, tmp_path, monkeypatch):
    from moviestar import scene_expiry

    monkeypatch.setenv("MOVIESTAR_CACHE_HOME", str(tmp_path / "private"))
    store = ClipStore(workspace)
    assert store.publish(clip)
    entry = store.root / A
    (entry / "manifest.json").write_text('{"key":"not-my-clip"}')
    os.utime(entry, (10, 10))
    scene_expiry.maintain(workspace, now=1e9)
    assert (entry / "video.bin").exists()
