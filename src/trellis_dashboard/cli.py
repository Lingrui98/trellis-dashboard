"""cli — top-level entry point for the `trellis-dashboard` console script.

Subcommands dispatch to the underlying module's `main(argv)` after stripping
the subcommand name. Each leaf module owns its own argparse so users can also
invoke them directly as `python -m trellis_dashboard.serve` etc.
"""

from __future__ import annotations

import argparse
import sys
from typing import Callable

from . import __version__


def _cmd_serve(argv: list[str]) -> int:
    from . import serve
    return serve.main(argv)


def _cmd_md(argv: list[str]) -> int:
    from . import snapshot
    return snapshot.main(argv)


def _resolve_project(value: str | None):
    """Resolve --project, defaulting to the trellis root above cwd."""
    from pathlib import Path

    from .data import _find_repo_root

    if value:
        return Path(value).expanduser().resolve()
    return _find_repo_root(Path.cwd())


def _cmd_install_service(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="trellis-dashboard install-service",
        description=(
            "Install a systemd user unit (preferred) or a zsh+tmux launcher "
            "snippet (fallback) so the dashboard auto-starts and survives "
            "SSH logout."
        ),
    )
    p.add_argument("--project", default=None,
                   help="trellis repo root (default: discovered from cwd)")
    p.add_argument("--port", type=int, default=47821,
                   help="port for the dashboard HTTP server (default: 47821)")
    p.add_argument("--force", action="store_true",
                   help="overwrite an existing install instead of refusing")
    args = p.parse_args(argv)

    from . import service
    try:
        project = _resolve_project(args.project)
    except FileNotFoundError as e:
        sys.stderr.write(f"install-service: {e}\n")
        return 1
    return service.install_service(project, args.port, args.force)


def _cmd_uninstall_service(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="trellis-dashboard uninstall-service",
        description="Remove systemd unit and/or zsh launcher snippet.",
    )
    p.add_argument("--port", type=int, default=47821,
                   help="port the service was bound to (for tmux session name)")
    args = p.parse_args(argv)

    from . import service
    return service.uninstall_service(args.port)


def _cmd_status(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="trellis-dashboard status",
        description="Show systemd unit / zsh snippet / port / process status.",
    )
    p.add_argument("--port", type=int, default=47821,
                   help="port to probe (default: 47821)")
    args = p.parse_args(argv)

    from . import service
    return service.service_status(args.port)


_DISPATCH: dict[str, Callable[[list[str]], int]] = {
    "serve": _cmd_serve,
    "md": _cmd_md,
    "install-service": _cmd_install_service,
    "uninstall-service": _cmd_uninstall_service,
    "status": _cmd_status,
}


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="trellis-dashboard",
        description=(
            "Read-only dashboard for trellis task repos. "
            "Run from inside any directory below a `.trellis/` root."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Subcommands:\n"
            "  serve              start the live HTTP dashboard (default port 47821)\n"
            "  md                 render a markdown snapshot (file or --stdout)\n"
            "  install-service    (PR3) install systemd user unit / zsh launcher\n"
            "  uninstall-service  (PR3) remove the installed service\n"
            "  status             (PR3) show service / process / port status\n"
            "\n"
            "Run `trellis-dashboard <subcommand> --help` for per-command flags."
        ),
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"trellis-dashboard {__version__}",
    )
    # The actual subcommand is consumed positionally; everything after it is
    # forwarded raw to the leaf module's argparse. This keeps `--help` working
    # both at the top level and at the leaf level.
    p.add_argument(
        "subcommand",
        nargs="?",
        choices=sorted(_DISPATCH),
        help="subcommand to run",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # Top-level help / version handling — anything else goes to the
    # subcommand dispatcher.
    if not argv or argv[0] in ("-h", "--help"):
        _build_parser().print_help()
        return 0
    if argv[0] in ("--version", "-V"):
        print(f"trellis-dashboard {__version__}")
        return 0

    sub = argv[0]
    rest = argv[1:]
    if sub not in _DISPATCH:
        sys.stderr.write(f"trellis-dashboard: unknown subcommand: {sub!r}\n\n")
        _build_parser().print_help(sys.stderr)
        return 2

    return _DISPATCH[sub](rest)


if __name__ == "__main__":
    sys.exit(main())
