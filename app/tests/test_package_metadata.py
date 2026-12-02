"""Contracts for Moviestar's first Apache-2.0 package release."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tomllib

from packaging.version import Version


APP_ROOT = Path(__file__).resolve().parents[1]
APACHE_2_LICENSE_SHA256 = (
    "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
)


def _pyproject() -> dict:
    return tomllib.loads((APP_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_current_package_stays_on_the_apache_release_line():
    pyproject = _pyproject()

    assert Version(pyproject["project"]["version"]) >= Version("0.7.0")
    assert pyproject["project"]["license"] == "Apache-2.0"


def test_package_metadata_routes_users_to_public_project_surfaces():
    pyproject = _pyproject()

    assert pyproject["project"]["urls"] == {
        "Homepage": "https://trymoviestar.com",
        "Documentation": "https://github.com/jdilla1277/moviestar/tree/main/docs",
        "Repository": "https://github.com/jdilla1277/moviestar",
        "Issues": "https://github.com/jdilla1277/moviestar/issues",
    }


def test_build_metadata_declares_all_distributed_license_files():
    pyproject = _pyproject()

    assert pyproject["build-system"]["requires"] == ["setuptools>=77.0.3"]
    assert pyproject["project"]["license-files"] == [
        "LICENSE",
        "src/moviestar/fonts/OFL-LICENSE.txt",
        "src/moviestar/fonts/DMSerifDisplay-OFL.txt",
    ]


def test_package_license_is_the_canonical_apache_2_text():
    license_bytes = (APP_ROOT / "LICENSE").read_bytes()

    assert hashlib.sha256(license_bytes).hexdigest() == APACHE_2_LICENSE_SHA256


def test_sdist_excludes_repository_tests():
    manifest = (APP_ROOT / "MANIFEST.in").read_text(encoding="utf-8")

    assert manifest == "prune tests\n"


def test_dependencies_require_tested_renderer_pyav_and_cap_below_19_for_whisper():
    # Test the Python 3.10-compatible floor as well as the newer reformatter.
    # faster-whisper 1.2.1 (latest) calls av.open(metadata_errors=...),
    # which PyAV 19.0.0 removed; every transcription fails on a fresh
    # install. Lift the cap once a faster-whisper release supports av 19.
    dependencies = _pyproject()["project"]["optional-dependencies"]["spatial"]

    from packaging.requirements import Requirement
    requirement = next(Requirement(item) for item in dependencies if Requirement(item).name == 'av')
    assert '15.1.0' not in requirement.specifier
    assert '16.1.0' in requirement.specifier
    assert '18.1.0' in requirement.specifier
    assert '19.0.0' not in requirement.specifier


def test_numpy_is_an_explicit_dependency_of_local_spatial_rendering():
    from packaging.requirements import Requirement

    names = {Requirement(value).name for value in _pyproject()['project']['optional-dependencies']['spatial']}
    assert 'numpy' in names


def test_speech_recognition_remains_optional_with_shared_renderer_dependencies():
    from packaging.requirements import Requirement
    project = _pyproject()["project"]
    names = {Requirement(item).name for item in project["dependencies"]}
    assert names.isdisjoint({"av", "numpy", "faster-whisper"})
    for extra in ("transcribe", "diarize"):
        assert "faster-whisper>=1.0" in project["optional-dependencies"][extra]
