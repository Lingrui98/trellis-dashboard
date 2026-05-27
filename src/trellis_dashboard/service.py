"""service — install/uninstall/status for trellis-dashboard auto-start.

Two backends, picked automatically:

* **systemd user unit** (preferred): writes
  ``~/.config/systemd/user/trellis-dashboard.service``, enables linger,
  and ``systemctl --user enable --now`` it so the dashboard survives SSH
  logout. Restart policy = always.

* **zsh + tmux launcher** (fallback): appends an idempotent snippet to
  ``~/.zshrc`` between sentinel markers. Each new interactive zsh starts
  the dashboard inside a detached tmux session if it isn't already up.

Templates live in ``install/systemd/*.in`` and ``install/zsh/*.in`` at
the repo root; they are shipped inside the wheel via
``importlib.resources``.

All shell-outs go through :func:`_run` which captures output and never
raises — call sites inspect ``returncode``.
"""

from __future__ import annotations

import importlib.resources as ires
import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Iterable

SERVICE_NAME = "trellis-dashboard.service"
SENTINEL_BEGIN = "# >>> trellis-dashboard launcher >>>"
SENTINEL_END = "# <<< trellis-dashboard launcher <<<"


# ---------------------------------------------------------------------------
# Path helpers (overridable for tests)


def systemd_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / SERVICE_NAME


def zshrc_path() -> Path:
    return Path.home() / ".zshrc"


def log_dir() -> Path:
    return Path.home() / ".local" / "state" / "trellis-dashboard"


# ---------------------------------------------------------------------------
# Subprocess wrapper


@dataclass
class RunResult:
    cmd: list[str]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def _run(cmd: list[str], *, timeout: int = 30) -> RunResult:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return RunResult(cmd=cmd, returncode=127, stdout="", stderr=str(e))
    return RunResult(cmd=cmd, returncode=p.returncode, stdout=p.stdout, stderr=p.stderr)


# ---------------------------------------------------------------------------
# Template loading


def _load_template(rel_subpkg: str, filename: str) -> str:
    """Load a packaged template; fall back to repo-root install/ for editable
    installs where the templates live outside the package tree."""
    # First, try repo-root install/ — this works for `pipx install -e` because
    # the editable install keeps the source tree intact.
    repo_root = Path(__file__).resolve().parent.parent.parent
    fs_path = repo_root / "install" / rel_subpkg / filename
    if fs_path.is_file():
        return fs_path.read_text(encoding="utf-8")

    # Fallback: packaged resources (when shipped inside a wheel that bundles
    # the templates under trellis_dashboard.install.*).
    try:
        pkg = f"trellis_dashboard.install.{rel_subpkg.replace('/', '.')}"
        return ires.files(pkg).joinpath(filename).read_text(encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError) as e:
        raise FileNotFoundError(
            f"template not found: install/{rel_subpkg}/{filename} "
            f"(checked {fs_path} and package resources): {e}"
        ) from e


def render_systemd_unit(*, project: Path, port: int, bin_path: str, logs: Path) -> str:
    tpl = Template(_load_template("systemd", "trellis-dashboard.service.in"))
    return tpl.substitute(
        TRELLIS_PROJECT=str(project),
        TRELLIS_PORT=str(port),
        TRELLIS_DASHBOARD_BIN=bin_path,
        LOG_DIR=str(logs),
    )


def render_zsh_snippet(*, project: Path, port: int, bin_path: str) -> str:
    tpl = Template(_load_template("zsh", "launcher.sh.in"))
    return tpl.substitute(
        TRELLIS_PROJECT=str(project),
        TRELLIS_PORT=str(port),
        TRELLIS_DASHBOARD_BIN=bin_path,
    )


# ---------------------------------------------------------------------------
# systemd availability + actions


def systemd_available() -> bool:
    """True iff `systemctl --user` works in this environment."""
    if shutil.which("systemctl") is None:
        return False
    r = _run(["systemctl", "--user", "--version"])
    if not r.ok:
        return False
    # list-units returning non-zero typically means no user manager bus —
    # common inside containers and some CI runners.
    r2 = _run(["systemctl", "--user", "list-units", "--no-pager", "--plain"])
    return r2.ok


def _resolve_dashboard_bin() -> str:
    """Return the absolute path to the trellis-dashboard console script,
    or raise FileNotFoundError with an install hint."""
    p = shutil.which("trellis-dashboard")
    if p is None:
        raise FileNotFoundError(
            "trellis-dashboard not found on PATH. "
            "Install it first with `pipx install -e <repo>` (or `pipx install <repo>`)."
        )
    return p


# ---------------------------------------------------------------------------
# zshrc snippet handling (idempotent, sentinel-based)


def _split_at_sentinels(content: str) -> tuple[str, str | None, str]:
    """Return (before, block_or_None, after) so callers can replace cleanly.

    ``block`` includes the sentinel lines themselves when present.
    """
    if SENTINEL_BEGIN not in content or SENTINEL_END not in content:
        return content, None, ""
    pre, _, rest = content.partition(SENTINEL_BEGIN)
    block_body, _, post = rest.partition(SENTINEL_END)
    block = SENTINEL_BEGIN + block_body + SENTINEL_END
    return pre, block, post


def write_zsh_snippet(zshrc: Path, snippet: str) -> bool:
    """Write/replace the trellis-dashboard block in ``zshrc``.

    Returns True if the file changed.
    """
    snippet = snippet.rstrip() + "\n"
    if not snippet.lstrip().startswith(SENTINEL_BEGIN):
        # The template already starts with the begin marker; this guard
        # protects against accidental template edits.
        raise ValueError("snippet missing begin sentinel — refusing to write")
    if SENTINEL_END not in snippet:
        raise ValueError("snippet missing end sentinel — refusing to write")

    existing = zshrc.read_text(encoding="utf-8") if zshrc.is_file() else ""
    pre, block, post = _split_at_sentinels(existing)

    if block is not None:
        new = pre.rstrip() + "\n\n" + snippet + post.lstrip("\n")
    else:
        sep = "" if existing.endswith("\n") or existing == "" else "\n"
        new = existing + sep + ("\n" if existing else "") + snippet

    if new == existing:
        return False
    zshrc.parent.mkdir(parents=True, exist_ok=True)
    zshrc.write_text(new, encoding="utf-8")
    return True


def remove_zsh_snippet(zshrc: Path) -> bool:
    """Remove the trellis-dashboard block from ``zshrc``. Returns True if a
    change was made."""
    if not zshrc.is_file():
        return False
    existing = zshrc.read_text(encoding="utf-8")
    pre, block, post = _split_at_sentinels(existing)
    if block is None:
        return False
    new = pre.rstrip() + "\n" + post.lstrip("\n")
    if new == existing:
        return False
    zshrc.write_text(new, encoding="utf-8")
    return True


def has_zsh_snippet(zshrc: Path) -> bool:
    if not zshrc.is_file():
        return False
    text = zshrc.read_text(encoding="utf-8")
    return SENTINEL_BEGIN in text and SENTINEL_END in text


# ---------------------------------------------------------------------------
# Install / Uninstall / Status


def install_service(project: Path, port: int, force: bool = False) -> int:
    project = project.resolve()
    if not (project / ".trellis").is_dir():
        sys.stderr.write(
            f"install-service: {project} does not contain a .trellis/ directory; "
            "pass --project to a trellis repo root.\n"
        )
        return 1

    try:
        bin_path = _resolve_dashboard_bin()
    except FileNotFoundError as e:
        sys.stderr.write(f"install-service: {e}\n")
        return 1

    use_systemd = systemd_available()

    # Refuse if an install already exists and user did not pass --force.
    if not force:
        if use_systemd and systemd_unit_path().is_file():
            sys.stderr.write(
                f"install-service: unit already exists at {systemd_unit_path()}.\n"
                "Pass --force to overwrite, or run `uninstall-service` first.\n"
            )
            return 1
        if not use_systemd and has_zsh_snippet(zshrc_path()):
            sys.stderr.write(
                f"install-service: zsh snippet already present in {zshrc_path()}.\n"
                "Pass --force to overwrite, or run `uninstall-service` first.\n"
            )
            return 1

    if use_systemd:
        return _install_systemd(project=project, port=port, bin_path=bin_path)
    return _install_zsh_fallback(project=project, port=port, bin_path=bin_path)


def _install_systemd(*, project: Path, port: int, bin_path: str) -> int:
    logs = log_dir()
    logs.mkdir(parents=True, exist_ok=True)

    # Best-effort: enable linger so the unit keeps running after logout.
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    if user:
        r = _run(["loginctl", "enable-linger", user])
        if not r.ok:
            sys.stderr.write(
                f"warning: loginctl enable-linger {user} failed (rc={r.returncode}); "
                "service will only run while you are logged in.\n"
                f"  stderr: {r.stderr.strip()}\n"
            )

    unit_text = render_systemd_unit(
        project=project, port=port, bin_path=bin_path, logs=logs
    )
    unit_path = systemd_unit_path()
    unit_path.parent.mkdir(parents=True, exist_ok=True)
    unit_path.write_text(unit_text, encoding="utf-8")
    print(f"wrote systemd unit: {unit_path}")

    for cmd in (
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", SERVICE_NAME],
    ):
        r = _run(cmd)
        if not r.ok:
            sys.stderr.write(
                f"install-service: `{' '.join(cmd)}` failed (rc={r.returncode}):\n"
                f"  stdout: {r.stdout.strip()}\n  stderr: {r.stderr.strip()}\n"
            )
            return r.returncode or 1

    # Show short status (first ~12 lines) so user sees ExecStart/Active.
    st = _run(["systemctl", "--user", "status", SERVICE_NAME, "--no-pager"])
    for line in st.stdout.splitlines()[:12]:
        print(line)

    print()
    print(f"trellis-dashboard is now running on http://127.0.0.1:{port}")
    print(f"  logs:   {logs}/trellis-dashboard.log")
    print(f"  status: systemctl --user status {SERVICE_NAME}")
    print(f"  stop:   systemctl --user stop {SERVICE_NAME}")
    return 0


def _install_zsh_fallback(*, project: Path, port: int, bin_path: str) -> int:
    snippet = render_zsh_snippet(project=project, port=port, bin_path=bin_path)
    rc_path = zshrc_path()
    changed = write_zsh_snippet(rc_path, snippet)
    if changed:
        print(f"installed zsh launcher snippet into {rc_path}")
    else:
        print(f"zsh launcher snippet in {rc_path} unchanged")
    print(
        "systemd unavailable — installed zsh launcher snippet; "
        "reload your shell with `exec zsh` to activate."
    )
    print(
        f"the snippet starts a detached tmux session "
        f"`trellis-dashboard-{port}` running the dashboard on port {port}."
    )
    return 0


def uninstall_service(port: int) -> int:
    removed_anything = False

    # systemd side -------------------------------------------------------
    unit_path = systemd_unit_path()
    if unit_path.is_file():
        if systemd_available():
            r = _run(["systemctl", "--user", "disable", "--now", SERVICE_NAME])
            if not r.ok:
                # Tolerate "not loaded" etc. — still try to remove the file.
                sys.stderr.write(
                    f"warning: `systemctl --user disable --now {SERVICE_NAME}` "
                    f"rc={r.returncode}: {r.stderr.strip()}\n"
                )
        unit_path.unlink()
        removed_anything = True
        print(f"removed systemd unit: {unit_path}")
        if systemd_available():
            _run(["systemctl", "--user", "daemon-reload"])

    # zsh side -----------------------------------------------------------
    if remove_zsh_snippet(zshrc_path()):
        removed_anything = True
        print(f"removed zsh launcher snippet from {zshrc_path()}")

    # tmux side (best effort) -------------------------------------------
    session = f"trellis-dashboard-{port}"
    if shutil.which("tmux") is not None:
        r = _run(["tmux", "has-session", "-t", session])
        if r.ok:
            kill = _run(["tmux", "kill-session", "-t", session])
            if kill.ok:
                removed_anything = True
                print(f"killed tmux session: {session}")

    if not removed_anything:
        print("uninstall-service: nothing to remove (no unit, no snippet, no tmux session).")
    return 0


def _port_listening(port: int) -> bool:
    """Best-effort port liveness check via socket connect."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        try:
            return s.connect_ex(("127.0.0.1", port)) == 0
        except OSError:
            return False


def service_status(port: int) -> int:
    # --- systemd ---
    unit_path = systemd_unit_path()
    if unit_path.is_file():
        print(f"systemd unit: {unit_path}")
        if systemd_available():
            active = _run(["systemctl", "--user", "is-active", SERVICE_NAME])
            enabled = _run(["systemctl", "--user", "is-enabled", SERVICE_NAME])
            print(f"  is-active : {active.stdout.strip() or active.stderr.strip()}")
            print(f"  is-enabled: {enabled.stdout.strip() or enabled.stderr.strip()}")
            st = _run(["systemctl", "--user", "status", SERVICE_NAME, "--no-pager"])
            for line in st.stdout.splitlines()[:5]:
                print(f"  {line}")
        else:
            print("  (systemctl --user not available in this session)")
    else:
        print("systemd unit: not installed")

    # --- zsh snippet ---
    print(f"zsh snippet : {'present' if has_zsh_snippet(zshrc_path()) else 'absent'} ({zshrc_path()})")

    # --- port ---
    if shutil.which("ss") is not None:
        r = _run(["ss", "-tlnp"])
        hits = [ln for ln in r.stdout.splitlines() if f":{port}" in ln]
        if hits:
            print(f"port {port}: listening")
            for ln in hits[:3]:
                print(f"  {ln.strip()}")
        else:
            # ss may hide other users' processes — fall back to socket probe.
            print(f"port {port}: {'listening' if _port_listening(port) else 'not listening'}")
    else:
        print(f"port {port}: {'listening' if _port_listening(port) else 'not listening'}")

    # --- processes ---
    if shutil.which("pgrep") is not None:
        r = _run(["pgrep", "-af", "trellis-dashboard"])
        if r.ok and r.stdout.strip():
            print("processes:")
            for line in r.stdout.splitlines():
                print(f"  {line}")
        else:
            print("processes: none matching `trellis-dashboard`")
    return 0


# ---------------------------------------------------------------------------
# Minimal stand-alone CLI (the public surface is `trellis-dashboard …`).


def main(argv: list[str] | None = None) -> int:
    import argparse

    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="trellis-dashboard-service")
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("install", help="install systemd unit (or zsh fallback)")
    pi.add_argument("--project", type=Path, default=Path.cwd())
    pi.add_argument("--port", type=int, default=47821)
    pi.add_argument("--force", action="store_true")

    pu = sub.add_parser("uninstall", help="remove unit/snippet")
    pu.add_argument("--port", type=int, default=47821)

    ps = sub.add_parser("status", help="show service / port / process status")
    ps.add_argument("--port", type=int, default=47821)

    args = p.parse_args(argv)
    if args.cmd == "install":
        return install_service(args.project, args.port, args.force)
    if args.cmd == "uninstall":
        return uninstall_service(args.port)
    if args.cmd == "status":
        return service_status(args.port)
    return 2


if __name__ == "__main__":
    sys.exit(main())
