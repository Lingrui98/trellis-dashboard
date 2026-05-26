"""progress — emit sub-step progress events for a trellis task.

Writes JSON Lines to .trellis/tasks/<dir>/progress.jsonl. Consumed by the
dashboard (data.py / snapshot.py / serve.py) to render fine-grained
current-state for each (sub)task.

Resolution order for the target task:
    1. Positional argument: full path, task dir name, slug, or task id
    2. --current flag    → reads .trellis/.current-task
    3. TASK_JSON_PATH env (set by task.py lifecycle hooks)

Designed to be safe in hook context: failures print to stderr but exit 0
when --tolerant is set.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def _find_repo_root(start: Path) -> Path:
    cur = start.resolve()
    for p in [cur, *cur.parents]:
        if (p / ".trellis").is_dir():
            return p
    raise FileNotFoundError(".trellis/ not found from " + str(start))


def _within_tasks_root(candidate: Path, tasks_root: Path) -> bool:
    """True iff `candidate` (resolved) is inside `.trellis/tasks/`.

    Defence-in-depth: the dashboard is a trusted local tool but we still
    don't want `progress emit ../../../tmp/foo` writing a stray
    `progress.jsonl` next to an arbitrary task.json somewhere on disk.
    """
    try:
        candidate.resolve().relative_to(tasks_root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _resolve_task_dir(
    arg: str | None,
    use_current: bool,
    repo_root: Path,
) -> Path | None:
    tasks_root = repo_root / ".trellis" / "tasks"

    def _accept(c: Path) -> Path | None:
        if c and c.is_dir() and (c / "task.json").is_file() and _within_tasks_root(c, tasks_root):
            return c.resolve()
        return None

    # 1. explicit argument
    if arg:
        p = Path(arg)
        candidates = [
            p,
            p.resolve() if p.exists() else p,
            tasks_root / arg,
            repo_root / arg,
        ]
        # If user passed a task.json path, walk up one.
        for c in list(candidates):
            if c.name == "task.json":
                candidates.append(c.parent)
        # Fuzzy: match by id / slug suffix against existing task dirs.
        for child in tasks_root.iterdir() if tasks_root.is_dir() else []:
            if not child.is_dir() or child.name == "archive":
                continue
            if child.name == arg or child.name.endswith("-" + arg):
                candidates.append(child)
        for c in candidates:
            r = _accept(c)
            if r is not None:
                return r

    # 2. --current
    if use_current:
        ct = repo_root / ".trellis" / ".current-task"
        if ct.is_file():
            raw = ct.read_text(encoding="utf-8").strip()
            if raw:
                p = Path(raw)
                if not p.is_absolute():
                    p = repo_root / p
                r = _accept(p)
                if r is not None:
                    return r

    # 3. TASK_JSON_PATH env (set by task.py hooks)
    env_path = os.environ.get("TASK_JSON_PATH")
    if env_path:
        p = Path(env_path)
        if p.name == "task.json":
            p = p.parent
        r = _accept(p)
        if r is not None:
            return r

    return None


def cmd_emit(args: argparse.Namespace, repo_root: Path) -> int:
    task_dir = _resolve_task_dir(args.task, args.current, repo_root)
    if not task_dir:
        print("progress emit: could not resolve task dir", file=sys.stderr)
        return 0 if args.tolerant else 2

    event = {
        "ts": datetime.now(tz=timezone.utc).isoformat(),
        "phase": args.phase,
        "step": args.step,
    }
    if args.pct is not None:
        try:
            pct = float(args.pct)
        except ValueError:
            pct = None
        if pct is not None:
            event["pct"] = max(0.0, min(100.0, pct))
    if args.note:
        event["note"] = args.note
    if args.status:
        event["status"] = args.status
    if args.source:
        event["source"] = args.source

    out = task_dir / "progress.jsonl"
    try:
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"progress emit: write failed: {e}", file=sys.stderr)
        return 0 if args.tolerant else 1

    if args.verbose:
        print(f"[progress] {task_dir.name}: {event}")
    return 0


def cmd_done(args: argparse.Namespace, repo_root: Path) -> int:
    args.phase = args.phase or "done"
    args.step = args.step or "task completed"
    args.pct = 100.0
    args.status = "done"
    args.note = None
    args.source = args.source or "manual"
    args.verbose = args.verbose
    args.tolerant = args.tolerant
    return cmd_emit(args, repo_root)


def cmd_reset(args: argparse.Namespace, repo_root: Path) -> int:
    task_dir = _resolve_task_dir(args.task, args.current, repo_root)
    if not task_dir:
        print("progress reset: could not resolve task dir", file=sys.stderr)
        return 2
    out = task_dir / "progress.jsonl"
    if out.is_file():
        out.unlink()
        print(f"removed {out}")
    else:
        print(f"no progress.jsonl at {out}")
    return 0


def cmd_tail(args: argparse.Namespace, repo_root: Path) -> int:
    task_dir = _resolve_task_dir(args.task, args.current, repo_root)
    if not task_dir:
        print("progress tail: could not resolve task dir", file=sys.stderr)
        return 2
    out = task_dir / "progress.jsonl"
    if not out.is_file():
        return 0
    lines = out.read_text(encoding="utf-8").splitlines()
    for line in lines[-args.n :]:
        print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="trellis-progress",
        description="Emit sub-step progress events for a trellis task.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def _common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("task", nargs="?", help="task dir / slug / id (or omit and use --current / TASK_JSON_PATH)")
        sp.add_argument("--current", action="store_true", help="use current task from .trellis/.current-task")
        sp.add_argument("--tolerant", action="store_true", help="exit 0 even on failure (hook-safe)")
        sp.add_argument("-v", "--verbose", action="store_true")

    e = sub.add_parser("emit", help="append one progress event")
    _common(e)
    e.add_argument("--phase", default="", help='phase tag, e.g. "1.3" or "implement"')
    e.add_argument("--step", required=True, help="short human-readable current step")
    e.add_argument("--pct", default=None, help="0..100 (optional)")
    e.add_argument("--note", default=None)
    e.add_argument("--status", default=None, choices=[None, "in_progress", "blocked", "done", "error"])
    e.add_argument("--source", default="manual", help="manual|hook|ci|skill (defaults to manual)")
    e.set_defaults(func=cmd_emit)

    d = sub.add_parser("done", help="emit a terminal done event (pct=100)")
    _common(d)
    d.add_argument("--phase", default=None)
    d.add_argument("--step", default=None)
    d.add_argument("--source", default=None)
    d.set_defaults(func=cmd_done)

    r = sub.add_parser("reset", help="delete progress.jsonl for a task")
    _common(r)
    r.set_defaults(func=cmd_reset)

    t = sub.add_parser("tail", help="print last N progress events")
    _common(t)
    t.add_argument("-n", type=int, default=5)
    t.set_defaults(func=cmd_tail)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_root = _find_repo_root(Path.cwd())
    return args.func(args, repo_root)


if __name__ == "__main__":
    sys.exit(main())
