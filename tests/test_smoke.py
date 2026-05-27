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


# ---------------------------------------------------------------------------
# PR3: service module

def test_service_module_importable() -> None:
    from trellis_dashboard import service

    assert callable(service.install_service)
    assert callable(service.uninstall_service)
    assert callable(service.service_status)


def test_render_systemd_unit_fully_substituted(tmp_path) -> None:
    """All ${...} placeholders must be replaced; the result must contain the
    well-known systemd section markers and our ExecStart line."""
    import re
    from pathlib import Path
    from trellis_dashboard import service

    text = service.render_systemd_unit(
        project=Path("/tmp/proj"),
        port=47921,
        bin_path="/opt/bin/trellis-dashboard",
        logs=tmp_path / "logs",
    )
    assert "[Unit]" in text
    assert "[Service]" in text
    assert "[Install]" in text
    assert "/opt/bin/trellis-dashboard serve --port 47921" in text
    assert "WorkingDirectory=/tmp/proj" in text
    # No unsubstituted placeholders remain (matches ${NAME} but not $$).
    assert not re.search(r"\$\{[A-Z_]+\}", text), text


def test_render_zsh_snippet_has_sentinels() -> None:
    from pathlib import Path
    from trellis_dashboard import service

    text = service.render_zsh_snippet(
        project=Path("/tmp/proj"),
        port=47921,
        bin_path="/opt/bin/trellis-dashboard",
    )
    assert service.SENTINEL_BEGIN in text
    assert service.SENTINEL_END in text
    assert "trellis-dashboard-47921" in text
    assert "/opt/bin/trellis-dashboard serve --port 47921" in text


def test_zsh_snippet_idempotent(tmp_path) -> None:
    """Writing the snippet twice must produce a single sentinel block."""
    from pathlib import Path
    from trellis_dashboard import service

    rc = tmp_path / "zshrc"
    rc.write_text("# user prelude\nexport FOO=bar\n", encoding="utf-8")

    snippet = service.render_zsh_snippet(
        project=Path("/tmp/proj"),
        port=47921,
        bin_path="/opt/bin/trellis-dashboard",
    )
    assert service.write_zsh_snippet(rc, snippet) is True
    text1 = rc.read_text(encoding="utf-8")
    # Second write: content unchanged ⇒ returns False, no duplication.
    assert service.write_zsh_snippet(rc, snippet) is False
    text2 = rc.read_text(encoding="utf-8")
    assert text1 == text2
    assert text2.count(service.SENTINEL_BEGIN) == 1
    assert text2.count(service.SENTINEL_END) == 1
    # User prelude preserved.
    assert "export FOO=bar" in text2

    # Editing the snippet (e.g. different port) must REPLACE the existing
    # block, not append.
    snippet2 = service.render_zsh_snippet(
        project=Path("/tmp/proj"),
        port=48000,
        bin_path="/opt/bin/trellis-dashboard",
    )
    assert service.write_zsh_snippet(rc, snippet2) is True
    text3 = rc.read_text(encoding="utf-8")
    assert text3.count(service.SENTINEL_BEGIN) == 1
    assert "48000" in text3
    assert "47921" not in text3


def test_zsh_snippet_remove(tmp_path) -> None:
    from pathlib import Path
    from trellis_dashboard import service

    rc = tmp_path / "zshrc"
    rc.write_text("# prelude\n", encoding="utf-8")
    snippet = service.render_zsh_snippet(
        project=Path("/tmp/proj"),
        port=47921,
        bin_path="/opt/bin/trellis-dashboard",
    )
    service.write_zsh_snippet(rc, snippet)
    assert service.has_zsh_snippet(rc)
    assert service.remove_zsh_snippet(rc) is True
    assert not service.has_zsh_snippet(rc)
    # Removing again is a no-op.
    assert service.remove_zsh_snippet(rc) is False
    assert "# prelude" in rc.read_text(encoding="utf-8")


def test_systemd_unit_optional_verify(tmp_path) -> None:
    """If systemd-analyze is available, the rendered unit must verify."""
    from pathlib import Path
    from trellis_dashboard import service

    if shutil.which("systemd-analyze") is None:
        pytest.skip("systemd-analyze not available")
    unit_text = service.render_systemd_unit(
        project=Path("/tmp/proj"),
        port=47921,
        bin_path=shutil.which("sh") or "/bin/sh",
        logs=tmp_path,
    )
    f = tmp_path / "trellis-dashboard.service"
    f.write_text(unit_text, encoding="utf-8")
    # `--user` lets us check a user-unit without root.
    p = subprocess.run(
        ["systemd-analyze", "--user", "verify", str(f)],
        capture_output=True, text=True, timeout=10,
    )
    # systemd-analyze prints warnings to stderr but only errors set rc != 0.
    assert p.returncode == 0, f"systemd-analyze: {p.stderr}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
