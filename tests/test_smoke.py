"""Smoke tests — PR1 minimum bar.

Goals:
    - Package is importable
    - Submodules import cleanly (no syntax/import errors)
    - importlib.resources finds the bundled HTML
    - Console scripts answer --help (skip if not on PATH so tests pass
      pre-install too)
"""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest


def test_package_importable() -> None:
    import trellis_dashboard

    assert trellis_dashboard.__version__


def test_submodules_importable() -> None:
    # Each side effect would surface a syntax/import bug.
    from trellis_dashboard import cli, data, progress, progress_cli, serve, snapshot

    assert callable(cli.main)
    assert callable(data.main)
    assert callable(progress.main)
    assert callable(progress_cli.main)
    assert callable(serve.main)
    assert callable(snapshot.main)


def test_index_html_resource_available() -> None:
    from trellis_dashboard.serve import _load_index_html

    html = _load_index_html()
    assert "<!doctype html>" in html.lower()
    assert "Trellis Dashboard" in html


def test_cli_help_in_process() -> None:
    """`trellis-dashboard --help` runs without crashing (in-process)."""
    from trellis_dashboard import cli

    rc = cli.main(["--help"])
    assert rc == 0


def test_progress_cli_help_in_process() -> None:
    """`trellis-progress --help` runs without crashing (in-process)."""
    from trellis_dashboard import progress_cli

    with pytest.raises(SystemExit) as exc:
        progress_cli.main(["--help"])
    assert exc.value.code == 0


def _has_cmd(name: str) -> bool:
    return shutil.which(name) is not None


@pytest.mark.skipif(not _has_cmd("trellis-dashboard"), reason="pipx install not run yet")
def test_console_script_dashboard_help() -> None:
    p = subprocess.run(["trellis-dashboard", "--help"], capture_output=True, text=True, timeout=10)
    assert p.returncode == 0
    assert "trellis-dashboard" in p.stdout.lower()


@pytest.mark.skipif(not _has_cmd("trellis-progress"), reason="pipx install not run yet")
def test_console_script_progress_help() -> None:
    p = subprocess.run(["trellis-progress", "--help"], capture_output=True, text=True, timeout=10)
    assert p.returncode == 0
    assert "progress" in p.stdout.lower()


# ---------------------------------------------------------------------------
# PR2: reload module

def test_reload_module_importable() -> None:
    from trellis_dashboard.reload import build_version_hash, watched_files

    assert callable(build_version_hash)
    assert callable(watched_files)


def test_build_version_hash_stable() -> None:
    """Two consecutive calls (cached or recomputed) return the same hash for
    an unchanged source tree."""
    from trellis_dashboard.reload import build_version_hash

    v1, n1 = build_version_hash(force=True)
    v2, n2 = build_version_hash(force=True)
    assert isinstance(v1, str) and len(v1) == 64  # sha256 hex
    assert n1 > 0
    assert (v1, n1) == (v2, n2)


def test_watched_files_includes_html_and_py() -> None:
    from trellis_dashboard.reload import watched_files

    paths = [str(p) for p in watched_files()]
    assert any(p.endswith("serve.py") for p in paths), "expected serve.py in watch list"
    assert any(p.endswith("index.html") for p in paths), "expected index.html in watch list"
    # __pycache__ files must be excluded
    assert not any("__pycache__" in p for p in paths)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
