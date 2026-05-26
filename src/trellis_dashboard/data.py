"""data — single data layer for the trellis dashboard.

Scans .trellis/tasks/** (and optionally archive/), reads each task.json plus
the tail of progress.jsonl, and returns a JSON-serializable state dict.

Both the markdown snapshot generator and the live HTTP server consume this.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Paths

def _find_repo_root(start: Path) -> Path:
    cur = start.resolve()
    for p in [cur, *cur.parents]:
        if (p / ".trellis").is_dir():
            return p
    raise FileNotFoundError(".trellis/ not found from " + str(start))


def repo_paths(repo_root: Path) -> dict[str, Path]:
    trellis = repo_root / ".trellis"
    return {
        "repo": repo_root,
        "trellis": trellis,
        "tasks": trellis / "tasks",
        "archive": trellis / "tasks" / "archive",
        "workspace": trellis / "workspace",
        "current_task_file": trellis / ".current-task",
        "developer_file": trellis / ".developer",
        "workflow_md": trellis / "workflow.md",
    }


# ---------------------------------------------------------------------------
# Task loading

@dataclass
class TaskNode:
    id: str
    dir: str
    title: str
    status: str
    current_phase: int
    next_action: list[dict[str, Any]]
    branch: str | None
    base_branch: str | None
    dev_type: str | None
    priority: str | None
    assignee: str | None
    creator: str | None
    created_at: str | None
    completed_at: str | None
    commit: str | None
    pr_url: str | None
    parent: str | None
    children: list[str] = field(default_factory=list)
    subtasks: list[str] = field(default_factory=list)
    related_files: list[str] = field(default_factory=list)
    notes: str | None = None
    is_archived: bool = False
    archive_bucket: str | None = None  # e.g. "2026-04"
    has_prd: bool = False
    prd_summary: str = ""
    progress_last: dict[str, Any] | None = None
    progress_count: int = 0
    last_activity_ts: str | None = None  # ISO; max of progress / task mtime

    def to_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        return d


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _read_prd_summary(prd_path: Path, max_chars: int = 240) -> str:
    if not prd_path.is_file():
        return ""
    try:
        lines = prd_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return ""
    # Skip the leading H1 and pick the first non-empty content paragraph.
    out: list[str] = []
    in_intro = False
    for line in lines:
        s = line.strip()
        if not s:
            if out:
                break
            continue
        if s.startswith("#"):
            in_intro = True
            continue
        if not in_intro:
            in_intro = True
        out.append(s)
        if sum(len(x) for x in out) >= max_chars:
            break
    text = " ".join(out)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _read_progress_tail(progress_path: Path) -> tuple[dict[str, Any] | None, int]:
    """Return (last_event, total_count). Tolerant of partial/empty lines."""
    if not progress_path.is_file():
        return None, 0
    last: dict[str, Any] | None = None
    count = 0
    try:
        with progress_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                count += 1
                last = obj
    except Exception:
        return None, 0
    return last, count


def _load_task_dir(
    task_dir: Path,
    tasks_root: Path,
    archive_root: Path,
) -> TaskNode | None:
    tj = task_dir / "task.json"
    data = _read_json_safe(tj)
    if not data:
        return None

    try:
        rel = task_dir.resolve().relative_to(tasks_root.resolve())
        rel_str = str(rel).replace(os.sep, "/")
    except ValueError:
        rel_str = str(task_dir)

    is_archived = False
    archive_bucket: str | None = None
    try:
        rel_arch = task_dir.resolve().relative_to(archive_root.resolve())
        is_archived = True
        parts = str(rel_arch).split(os.sep)
        if parts and parts[0]:
            archive_bucket = parts[0]
    except ValueError:
        pass

    progress_last, progress_count = _read_progress_tail(task_dir / "progress.jsonl")

    # last_activity: max(progress.ts, task.json mtime, prd mtime)
    last_ts: float = 0.0
    for candidate in (tj, task_dir / "prd.md", task_dir / "progress.jsonl"):
        if candidate.is_file():
            try:
                last_ts = max(last_ts, candidate.stat().st_mtime)
            except OSError:
                pass
    last_activity_ts = (
        datetime.fromtimestamp(last_ts, tz=timezone.utc).isoformat()
        if last_ts > 0
        else None
    )
    if progress_last and isinstance(progress_last.get("ts"), str):
        last_activity_ts = max(last_activity_ts or "", progress_last["ts"])

    task_id = data.get("id") or data.get("name") or task_dir.name

    # Tolerate garbage values in scalar fields (e.g. current_phase="oops")
    # rather than aborting the whole scan.
    try:
        current_phase = int(data.get("current_phase") or 0)
    except (TypeError, ValueError):
        current_phase = 0
    raw_next = data.get("next_action") or []
    next_action = list(raw_next) if isinstance(raw_next, list) else []

    return TaskNode(
        id=task_id,
        dir=rel_str,
        title=data.get("title") or task_id,
        status=data.get("status") or "unknown",
        current_phase=current_phase,
        next_action=next_action,
        branch=data.get("branch"),
        base_branch=data.get("base_branch"),
        dev_type=data.get("dev_type"),
        priority=data.get("priority"),
        assignee=data.get("assignee"),
        creator=data.get("creator"),
        created_at=data.get("createdAt"),
        completed_at=data.get("completedAt"),
        commit=data.get("commit"),
        pr_url=data.get("pr_url"),
        parent=data.get("parent") if isinstance(data.get("parent"), str) else None,
        subtasks=list(data.get("subtasks")) if isinstance(data.get("subtasks"), list) else [],
        children=list(data.get("children")) if isinstance(data.get("children"), list) else [],
        related_files=list(data.get("relatedFiles")) if isinstance(data.get("relatedFiles"), list) else [],
        notes=data.get("notes"),
        is_archived=is_archived,
        archive_bucket=archive_bucket,
        has_prd=(task_dir / "prd.md").is_file(),
        prd_summary=_read_prd_summary(task_dir / "prd.md"),
        progress_last=progress_last,
        progress_count=progress_count,
        last_activity_ts=last_activity_ts,
    )


def _iter_task_dirs(root: Path, include_archive: bool) -> Iterable[Path]:
    if not root.is_dir():
        return
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        name = child.name
        if name == "archive":
            if not include_archive:
                continue
            for bucket in sorted(child.iterdir()):
                if not bucket.is_dir():
                    continue
                for arch_task in sorted(bucket.iterdir()):
                    if arch_task.is_dir() and (arch_task / "task.json").is_file():
                        yield arch_task
            continue
        if (child / "task.json").is_file():
            yield child


# ---------------------------------------------------------------------------
# State assembly

def build_state(
    repo_root: Path | None = None,
    include_archive: bool = False,
) -> dict[str, Any]:
    repo_root = repo_root or _find_repo_root(Path.cwd())
    paths = repo_paths(repo_root)

    tasks: dict[str, TaskNode] = {}
    for d in _iter_task_dirs(paths["tasks"], include_archive=include_archive):
        node = _load_task_dir(d, paths["tasks"], paths["archive"])
        if node:
            tasks[node.id] = node

    # Resolve children edges from parent fields. Parent values are stored as
    # task directory names (e.g. "04-02-openspec-add-btb-entry-prefetch") but
    # our index is keyed by task id (e.g. "openspec-add-btb-entry-prefetch").
    # Build a dir→id lookup so we can map parents to ids and rewrite the
    # parent field to the canonical id for downstream consumers.
    dir_to_id: dict[str, str] = {}
    for tid, node in tasks.items():
        dir_to_id[node.dir] = tid
        dir_to_id[node.dir.split("/")[-1]] = tid  # bare leaf name
        dir_to_id[tid] = tid                       # id as parent value

    derived_children: dict[str, list[str]] = {}
    for node in tasks.values():
        if not node.parent:
            continue
        parent_id = dir_to_id.get(node.parent)
        if parent_id is None:
            continue
        if parent_id != node.parent:
            node.parent = parent_id  # normalize to id
        derived_children.setdefault(parent_id, []).append(node.id)

    def _ref_to_str(ref: Any) -> str | None:
        # Some legacy task.json files store subtasks/children as dicts
        # ({"name": ..., "status": ...}); normalize to a string id-like value.
        if isinstance(ref, str):
            return ref
        if isinstance(ref, dict):
            for key in ("id", "dir", "name", "slug", "task"):
                v = ref.get(key)
                if isinstance(v, str) and v:
                    return v
        return None

    # Normalize each task's children list to canonical ids, dedupe, and merge
    # in any derived edges that were missing.
    for tid, node in tasks.items():
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in list(node.children) + derived_children.get(tid, []):
            ref = _ref_to_str(raw)
            if ref is None:
                continue
            canon = dir_to_id.get(ref, ref)
            if canon in tasks and canon not in seen:
                normalized.append(canon)
                seen.add(canon)
        node.children = normalized
        # Same for subtasks (descriptive list, may overlap with children).
        sub_norm: list[str] = []
        sub_seen: set[str] = set()
        for raw in node.subtasks:
            ref = _ref_to_str(raw)
            if ref is None:
                continue
            canon = dir_to_id.get(ref, ref)
            if canon and canon not in sub_seen:
                sub_norm.append(canon)
                sub_seen.add(canon)
        node.subtasks = sub_norm

    # Identify roots: active tasks without a (resolvable) parent.
    roots: list[str] = []
    for node in tasks.values():
        if node.is_archived:
            continue
        if not node.parent or node.parent not in tasks:
            roots.append(node.id)
    roots.sort(key=lambda i: tasks[i].id)

    # Current task pointer
    current_task_id: str | None = None
    ct_file = paths["current_task_file"]
    if ct_file.is_file():
        try:
            ct_path = Path(ct_file.read_text(encoding="utf-8").strip())
            ct_name = ct_path.name
            if ct_name in tasks:
                current_task_id = ct_name
            else:
                for tid in tasks:
                    if tid == ct_name or tasks[tid].dir.endswith(ct_name):
                        current_task_id = tid
                        break
        except Exception:
            pass

    # Developer (.trellis/.developer is `key=value` per line; we want `name`).
    dev_file = paths["developer_file"]
    developer: str | None = None
    if dev_file.is_file():
        try:
            for raw in dev_file.read_text(encoding="utf-8").splitlines():
                k, sep, v = raw.partition("=")
                if sep and k.strip() == "name":
                    developer = v.strip()
                    break
        except Exception:
            developer = None

    # KPIs over active tasks only
    active_tasks = [t for t in tasks.values() if not t.is_archived]
    status_breakdown: dict[str, int] = {}
    for t in active_tasks:
        status_breakdown[t.status] = status_breakdown.get(t.status, 0) + 1

    # Recent activity (24h)
    now = datetime.now(tz=timezone.utc)
    recently_active = 0
    for t in active_tasks:
        if not t.last_activity_ts:
            continue
        try:
            ts = datetime.fromisoformat(t.last_activity_ts.replace("Z", "+00:00"))
            if (now - ts).total_seconds() <= 86400:
                recently_active += 1
        except ValueError:
            continue

    return {
        "generated_at": now.isoformat(),
        "repo_root": str(repo_root),
        "developer": developer,
        "current_task": current_task_id,
        "kpis": {
            "active_total": len(active_tasks),
            "by_status": status_breakdown,
            "recently_active_24h": recently_active,
            "archived_total": sum(1 for t in tasks.values() if t.is_archived),
        },
        "roots": roots,
        "tasks": {tid: t.to_dict() for tid, t in tasks.items()},
    }


# ---------------------------------------------------------------------------
# Per-task detail loader (consumed by /api/task/<id>)

def _read_text_safe(path: Path, max_bytes: int = 256 * 1024) -> str | None:
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()[:max_bytes]
        return data.decode("utf-8", errors="replace")
    except OSError:
        return None


def _read_jsonl_safe(path: Path, max_lines: int = 500) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
                if len(out) >= max_lines:
                    break
    except OSError:
        return out
    return out


def _list_dir_files(dir_path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not dir_path.is_dir():
        return out
    try:
        for entry in sorted(dir_path.iterdir(), key=lambda p: (p.is_file(), p.name)):
            try:
                stat = entry.stat()
            except OSError:
                continue
            out.append({
                "name": entry.name,
                "is_dir": entry.is_dir(),
                "size": stat.st_size if entry.is_file() else None,
                "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            })
    except OSError:
        return out
    return out


def _resolve_task_by_ref(state: dict[str, Any], ref: str) -> str | None:
    """Resolve a task reference (id, dir name, or slug) to canonical task id."""
    if ref in state["tasks"]:
        return ref
    for tid, t in state["tasks"].items():
        if t["dir"] == ref or t["dir"].endswith("/" + ref):
            return tid
        if t["dir"].split("/")[-1] == ref:
            return tid
    return None


def load_task_detail(
    repo_root: Path,
    task_ref: str,
    include_archive: bool = True,
) -> dict[str, Any] | None:
    """Return a detail bundle for a task: metadata + PRD + progress + files."""
    state = build_state(repo_root=repo_root, include_archive=include_archive)
    tid = _resolve_task_by_ref(state, task_ref)
    if not tid:
        return None
    node = state["tasks"][tid]
    paths = repo_paths(repo_root)
    task_dir = paths["tasks"] / node["dir"]
    if not task_dir.is_dir():
        return None

    return {
        "task": node,
        "task_json_raw": _read_json_safe(task_dir / "task.json") or {},
        "prd_md": _read_text_safe(task_dir / "prd.md"),
        "info_md": _read_text_safe(task_dir / "info.md"),
        "implement_jsonl": _read_jsonl_safe(task_dir / "implement.jsonl"),
        "check_jsonl": _read_jsonl_safe(task_dir / "check.jsonl"),
        "progress_events": _read_jsonl_safe(task_dir / "progress.jsonl"),
        "files": _list_dir_files(task_dir),
        "tasks_index": {
            tid_: {
                "id": tid_,
                "dir": t["dir"],
                "title": t["title"],
                "status": t["status"],
            }
            for tid_, t in state["tasks"].items()
        },
    }


# ---------------------------------------------------------------------------
# CLI (debugging aid)

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dump trellis dashboard state as JSON.")
    parser.add_argument("--archive", action="store_true", help="include archived tasks")
    parser.add_argument("--indent", type=int, default=2)
    args = parser.parse_args(argv)

    state = build_state(include_archive=args.archive)
    json.dump(state, sys.stdout, indent=args.indent, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
