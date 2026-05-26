"""snapshot — render the trellis dashboard as markdown.

Subcommands:
    md   — write a markdown snapshot to .trellis/workspace/<dev>/DASHBOARD.md
    print — same as md but to stdout (no file write)

The live HTTP server lives in serve.py.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .data import build_state, repo_paths, _find_repo_root


# ---------------------------------------------------------------------------
# Rendering helpers

_BAR_FILLED = "▰"
_BAR_EMPTY = "▱"
_STATUS_GLYPH = {
    "planning": "○",
    "in_progress": "◐",
    "blocked": "✖",
    "done": "●",
    "completed": "●",
}


def _phase_bar(current: int, total: int, width: int = 5) -> str:
    if total <= 0:
        total = 1
    filled = max(0, min(width, round(current / total * width)))
    return _BAR_FILLED * filled + _BAR_EMPTY * (width - filled)


def _next_actions_str(next_action: list[dict[str, Any]]) -> str:
    if not next_action:
        return "(no actions left)"
    return " → ".join(a.get("action", "?") for a in next_action)


def _humanize_age(ts_iso: str | None, now: datetime | None = None) -> str:
    if not ts_iso:
        return "—"
    now = now or datetime.now(tz=timezone.utc)
    try:
        ts = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
    except ValueError:
        return "—"
    delta = (now - ts).total_seconds()
    if delta < 60:
        return f"{int(delta)}s ago"
    if delta < 3600:
        return f"{int(delta / 60)}m ago"
    if delta < 86400:
        return f"{int(delta / 3600)}h ago"
    return f"{int(delta / 86400)}d ago"


def _format_progress_line(node: dict[str, Any], now: datetime) -> str | None:
    p = node.get("progress_last")
    if not p:
        return None
    parts: list[str] = []
    if p.get("phase"):
        parts.append(f"phase {p['phase']}")
    if p.get("step"):
        parts.append(str(p["step"]))
    if "pct" in p:
        try:
            parts.append(f"{int(p['pct'])}%")
        except (TypeError, ValueError):
            pass
    age = _humanize_age(p.get("ts"), now)
    inner = " · ".join(parts) if parts else "(no detail)"
    return f"📍 {inner}  ({age})"


def _task_summary_line(node: dict[str, Any], state: dict[str, Any], now: datetime, indent: str = "") -> list[str]:
    is_current = state.get("current_task") == node["id"]
    star = "★ " if is_current else ""
    glyph = _STATUS_GLYPH.get(node["status"], "·")
    current_phase = int(node.get("current_phase") or 0)
    total = current_phase + len(node.get("next_action") or [])
    bar = _phase_bar(current_phase, total)
    pieces = [
        f"{indent}- {star}**{node['dir']}** {glyph} `{node['status']}`",
    ]
    meta_bits: list[str] = []
    if node.get("priority"):
        meta_bits.append(node["priority"])
    if node.get("assignee"):
        meta_bits.append(f"@{node['assignee']}")
    if node.get("branch"):
        meta_bits.append(f"`{node['branch']}`")
    elif node.get("base_branch"):
        meta_bits.append(f"base=`{node['base_branch']}`")
    meta = " · ".join(meta_bits)
    pieces.append(f"{indent}  {bar} `{current_phase}/{total}` → {_next_actions_str(node.get('next_action') or [])}  {meta}")
    prog = _format_progress_line(node, now)
    if prog:
        pieces.append(f"{indent}  {prog}")
    return pieces


def render_markdown(state: dict[str, Any]) -> str:
    now = datetime.now(tz=timezone.utc)
    tasks = state["tasks"]
    out: list[str] = []

    dev = state.get("developer") or "(unknown)"
    out.append(f"# Trellis Dashboard — {dev}")
    out.append("")
    cur = state.get("current_task")
    cur_txt = f"**{tasks[cur]['dir']}**" if cur and cur in tasks else "(none)"
    out.append(f"_generated {state['generated_at']} · {state['kpis']['active_total']} active · current: {cur_txt}_")
    out.append("")

    # KPIs
    out.append("## KPIs")
    out.append("")
    for status, count in sorted(state["kpis"]["by_status"].items(), key=lambda x: (-x[1], x[0])):
        out.append(f"- **{status}**: {count}")
    out.append(f"- recently active (24h): {state['kpis']['recently_active_24h']}")
    if state["kpis"]["archived_total"]:
        out.append(f"- archived: {state['kpis']['archived_total']}")
    out.append("")

    # By status
    out.append("## Kanban (by status)")
    out.append("")
    by_status: dict[str, list[str]] = {}
    for tid, t in tasks.items():
        if t.get("is_archived"):
            continue
        by_status.setdefault(t["status"], []).append(tid)
    status_order = ["in_progress", "blocked", "planning", "completed", "done"]
    seen_order = [s for s in status_order if s in by_status] + [
        s for s in by_status if s not in status_order
    ]
    for status in seen_order:
        ids = sorted(by_status[status], key=lambda i: tasks[i]["dir"])
        out.append(f"### {status} ({len(ids)})")
        out.append("")
        for tid in ids:
            out.extend(_task_summary_line(tasks[tid], state, now))
        out.append("")

    # Tree
    out.append("## Tree (by parent → children)")
    out.append("")

    def walk(tid: str, depth: int) -> None:
        node = tasks[tid]
        out.extend(_task_summary_line(node, state, now, indent="  " * depth))
        for child in node.get("children", []):
            if child in tasks:
                walk(child, depth + 1)

    for rid in state["roots"]:
        walk(rid, 0)
    out.append("")

    # Activity timeline
    events: list[tuple[str, str, dict[str, Any]]] = []
    for tid, t in tasks.items():
        if t.get("progress_last"):
            events.append((t["progress_last"].get("ts") or "", tid, t["progress_last"]))
    events.sort(key=lambda x: x[0], reverse=True)
    if events:
        out.append("## Recent activity")
        out.append("")
        for ts, tid, ev in events[:15]:
            t = tasks[tid]
            bits = []
            if ev.get("phase"):
                bits.append(f"phase {ev['phase']}")
            if ev.get("step"):
                bits.append(str(ev["step"]))
            if "pct" in ev:
                try:
                    bits.append(f"{int(ev['pct'])}%")
                except (TypeError, ValueError):
                    pass
            line = " · ".join(bits) if bits else "(no detail)"
            out.append(f"- `{_humanize_age(ts, now):>7}` **{t['dir']}** — {line}")
        out.append("")

    out.append("---")
    out.append("")
    out.append("_data: `trellis-dashboard md --stdout` · live view: `trellis-dashboard serve`_")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# CLI

def cmd_md(args: argparse.Namespace) -> int:
    repo_root = _find_repo_root(Path.cwd())
    state = build_state(repo_root=repo_root, include_archive=args.archive)
    md = render_markdown(state)

    if args.stdout:
        sys.stdout.write(md)
        return 0

    dev = state.get("developer") or "default"
    out_dir = repo_paths(repo_root)["workspace"] / dev
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "DASHBOARD.md"
    out_path.write_text(md, encoding="utf-8")
    print(f"wrote {out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trellis-dashboard md", description="Render the trellis dashboard as markdown.")
    sub = p.add_subparsers(dest="cmd")

    m = sub.add_parser("md", help="write markdown snapshot")
    m.add_argument("--archive", action="store_true", help="include archived tasks")
    m.add_argument("--stdout", action="store_true", help="print to stdout instead of writing file")
    m.set_defaults(func=cmd_md)

    pr = sub.add_parser("print", help="print markdown to stdout (alias for `md --stdout`)")
    pr.add_argument("--archive", action="store_true")
    pr.set_defaults(func=lambda a: cmd_md(argparse.Namespace(stdout=True, archive=a.archive)))

    # When invoked as `trellis-dashboard md [args]`, cli.py strips the leading
    # "md" subcommand before calling us. Support the bare form by treating no
    # subcommand as `md` with defaults from argparse on the remaining argv.
    return p


def _parse_md_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse argv for the top-level `trellis-dashboard md` invocation.

    cli.py forwards the post-"md" argv here so users can run
        trellis-dashboard md --stdout --archive
    and we just want a flat namespace, not the nested subcommand shape.
    """
    p = argparse.ArgumentParser(prog="trellis-dashboard md", description="Render the trellis dashboard as markdown.")
    p.add_argument("--archive", action="store_true", help="include archived tasks")
    p.add_argument("--stdout", action="store_true", help="print to stdout instead of writing file")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_md_args(argv)
    return cmd_md(args)


if __name__ == "__main__":
    sys.exit(main())
