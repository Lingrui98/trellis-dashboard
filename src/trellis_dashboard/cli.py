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


def _cmd_install_service(argv: list[str]) -> int:
    sys.stderr.write(
        "trellis-dashboard install-service: not implemented yet (PR3).\n"
        "Until then, run `trellis-dashboard serve` manually or under tmux/screen.\n"
    )
    return 0


def _cmd_uninstall_service(argv: list[str]) -> int:
    sys.stderr.write(
        "trellis-dashboard uninstall-service: not implemented yet (PR3).\n"
    )
    return 0


def _cmd_status(argv: list[str]) -> int:
    sys.stderr.write("trellis-dashboard status: not implemented yet (PR3).\n")
    return 0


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
