"""reload — developer-mode hot-reload for `trellis-dashboard serve --watch`.

Watches the package's own source files (`*.py` under `trellis_dashboard/` and
`web/index.html`) and `os.execv`-restarts the current process when any of them
changes. Also exposes a build-version hash so the browser can detect a
restart (or an HTML-only edit) and call `location.reload()` automatically.

Design choices (rationale in `docs/architecture.md`):
    * stdlib only — no `watchdog`, no `inotify`, no `asyncio`
    * mtime poll (1s tick + 1s debounce) is plenty for human edit speeds
    * `os.execv` keeps things to one process, no orphans on Ctrl-C
    * editable install (pipx -e) means new code is on disk *before* execv;
      the fresh interpreter just imports the latest

Public API:
    install_watcher() — start the daemon thread (called from serve.py)
    build_version_hash() — sha256 over all watched files, used by /api/build-version
    watched_files() — list of Paths currently being watched
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from importlib.resources import files
from pathlib import Path

# ---------------------------------------------------------------------------
# Watcher tuning

# Time between mtime scans. The debounce window must be >= this so that we
# don't miss a quick burst of writes (e.g. vim's swap-file dance).
_POLL_INTERVAL_S = 1.0

# After detecting a change, wait this long with no further changes before
# triggering exec. Filters out vim's "4913" temp-file probe (the editor
# creates/removes a sentinel file when checking write permissions; without
# debounce that's a spurious touch).
_DEBOUNCE_S = 1.0

# Ignore changes happening within this many seconds of process start.
# Python's import machinery may rewrite .pyc files just after startup; the
# `.py` source mtimes shouldn't change, but be defensive.
_STARTUP_QUIET_S = 0.2

# Captured at module load. argparse / others may mutate sys.argv later, so we
# snapshot here for the eventual execv.
_ORIGINAL_ARGV: list[str] = list(sys.argv)


# ---------------------------------------------------------------------------
# Discovering watched files

def _package_root() -> Path:
    """Filesystem path of the installed trellis_dashboard package.

    Works for editable (pipx -e) installs because importlib.resources resolves
    to the real source directory. Returns a Path even if the package is
    zipped (in which case watching is a no-op — but pipx editable is the
    documented mode).
    """
    # files() returns a Traversable; for a filesystem-backed package this
    # behaves like a Path. Convert to Path defensively.
    root = files("trellis_dashboard")
    try:
        return Path(str(root))
    except TypeError:  # pragma: no cover — only zipped installs hit this
        return Path(".")


def watched_files() -> list[Path]:
    """Return all .py + web/*.html files we monitor for changes.

    Stable sort (by string path) so the build-version hash is deterministic
    across calls.
    """
    root = _package_root()
    if not root.exists() or not root.is_dir():
        return []
    out: list[Path] = []
    # All .py under the package (recursive); skip __pycache__.
    for p in root.rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        out.append(p)
    # Bundled HTML/CSS/JS under web/.
    web = root / "web"
    if web.is_dir():
        for p in web.iterdir():
            if p.is_file() and p.suffix in (".html", ".css", ".js"):
                out.append(p)
    out.sort(key=lambda p: str(p))
    return out


# ---------------------------------------------------------------------------
# Build version hash (exposed via /api/build-version)

_build_version_cache: tuple[str, int] | None = None


def build_version_hash(force: bool = False) -> tuple[str, int]:
    """Compute sha256 over (relative path + bytes) of all watched files.

    Cached in module state — call with force=True to recompute (used after a
    detected change, though in practice execv replaces the process so the
    cache always reflects the freshly-loaded build).

    Returns (hex_digest, file_count).
    """
    global _build_version_cache
    if _build_version_cache is not None and not force:
        return _build_version_cache

    h = hashlib.sha256()
    files_list = watched_files()
    for p in files_list:
        try:
            data = p.read_bytes()
        except OSError:
            continue
        # Include path so renames change the hash even if content is shared.
        h.update(str(p).encode("utf-8"))
        h.update(b"\0")
        h.update(data)
        h.update(b"\0")
    _build_version_cache = (h.hexdigest(), len(files_list))
    return _build_version_cache


# ---------------------------------------------------------------------------
# Watcher thread

def _snapshot_mtimes(paths: list[Path]) -> dict[str, float]:
    """mtime (epoch seconds) for each watched path, missing files dropped."""
    out: dict[str, float] = {}
    for p in paths:
        try:
            out[str(p)] = p.stat().st_mtime
        except OSError:
            continue
    return out


def _do_execv() -> None:
    """Replace the current process with a fresh interpreter, same argv."""
    sys.stdout.flush()
    sys.stderr.flush()
    sys.stderr.write("[reload] source change detected — restarting…\n")
    sys.stderr.flush()
    # NB: use the originally-recorded argv. argparse may have mutated
    # sys.argv (it doesn't usually, but be defensive).
    os.execv(sys.executable, [sys.executable] + _ORIGINAL_ARGV)


def _watcher_loop() -> None:
    """Background thread: poll mtimes, exec on debounced change."""
    started_at = time.monotonic()
    last = _snapshot_mtimes(watched_files())
    pending_since: float | None = None

    while True:
        time.sleep(_POLL_INTERVAL_S)
        now_mono = time.monotonic()

        # Re-discover files every tick: handles new modules dropped into the
        # package between edits.
        current = _snapshot_mtimes(watched_files())

        changed = False
        if set(current.keys()) != set(last.keys()):
            changed = True
        else:
            for path, mt in current.items():
                if last.get(path) != mt:
                    changed = True
                    break

        if changed:
            # Suppress changes during the startup-quiet window.
            if now_mono - started_at < _STARTUP_QUIET_S:
                last = current
                continue
            pending_since = now_mono
            last = current
            continue

        # No change this tick. If we have a pending change that has been
        # quiet for >= debounce window, trigger exec.
        if pending_since is not None and (now_mono - pending_since) >= _DEBOUNCE_S:
            _do_execv()
            # unreachable — execv replaces the process
            return


def install_watcher() -> None:
    """Start the watcher daemon thread. Idempotent."""
    if getattr(install_watcher, "_started", False):
        return
    t = threading.Thread(target=_watcher_loop, name="trellis-reload", daemon=True)
    t.start()
    install_watcher._started = True  # type: ignore[attr-defined]
    files_list = watched_files()
    sys.stderr.write(
        f"[reload] watching {len(files_list)} files "
        f"(poll {_POLL_INTERVAL_S:.0f}s, debounce {_DEBOUNCE_S:.0f}s)\n"
    )
    sys.stderr.flush()
