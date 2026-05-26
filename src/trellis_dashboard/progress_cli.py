"""progress_cli — entry point for the `trellis-progress` console script.

Delegates to progress.main(argv) which already implements the full argparse
for emit / done / reset / tail. This thin wrapper exists so pyproject's
[project.scripts] can point at a stable callable.
"""

from __future__ import annotations

import sys

from . import progress


def main(argv: list[str] | None = None) -> int:
    return progress.main(argv)


if __name__ == "__main__":
    sys.exit(main())
