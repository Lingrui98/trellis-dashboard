# Architecture notes (ADR-lite)

## Why a standalone repo

The dashboard was originally four scripts living inside the GEM5 repo at
`.trellis/scripts/`. Reusing them across other trellis-managed projects
required manual `cp -r`, and updates went stale immediately. Lifting the code
into a standalone, `pipx`-installable package gives:

- One `pipx install -e` → command available from any cwd
- Standard `src/` layout → ready for future PyPI publishing without
  restructure
- Zero runtime dependencies preserved (still stdlib-only)

## Why `pipx install -e` (editable)

Editable installs make development feel zero-friction: edit `.py` files in
this repo and the next `trellis-dashboard …` invocation picks them up. No
rebuild step. This pairs naturally with the PR2 hot-reload watcher: editing a
file in the repo causes the running server to restart and the browser to
reload — without ever reinstalling the package.

Production / non-dev use cases can switch to `pipx install .` (non-editable)
once a wheel is published; the API and behavior are identical.

## Why `os.execv` for hot-reload (PR2)

The watcher reexecs the current Python process with the same argv via
`os.execv` rather than spawn a managed subprocess. Reasons:

- KISS: stdlib only, no `watchdog` / `uvicorn`-style supervisor
- Single process: simpler logs, no orphaned children on Ctrl-C
- Editable install means new code is on disk *before* the exec happens; the
  fresh interpreter just imports the latest

Alternatives considered and rejected:

- **`watchdog` / inotify**: requires an extra dep and platform-specific
  install dance; mtime polling at 1 Hz is enough for human edit cadence.
- **uvicorn-style supervisor + worker subprocess**: doubles the process
  count, complicates logging and signal handling; the parent's only job
  would be `while True: spawn(child); wait(child); if changed: continue`,
  which is exactly what `execv` does in-place.
- **importlib.reload**: leaves dead module objects and stale handler
  classes (`_Handler.include_archive` etc.) bound to the old code; full
  process restart is the only fully-correct option.

The argv used at exec time is snapshotted at module import (`_ORIGINAL_ARGV`)
so even if argparse mutates `sys.argv` later, the restart preserves the
original invocation. A 200 ms startup-quiet window skips spurious touches
during Python's own `.pyc` writes.

The browser side polls `/api/build-version` (sha256 of all bundled `.py` +
`web/*.html`); when it changes it calls `location.reload()`. Because the
hash includes the HTML, an HTML-only edit reloads the browser even though
the server itself does not need to restart for it — `_load_index_html()`
re-reads the file on every request.

## Why discovery via cwd (not env var)

The CLI walks up from `Path.cwd()` looking for `.trellis/`. This matches the
existing trellis convention (`task.py`, `progress.py` all do the same) and
means `cd /any/trellis/project && trellis-dashboard serve` Just Works,
including SSH tunnels and tmux panes.

## Layout

```
src/trellis_dashboard/
├── data.py          # state assembler (tasks scan + index)
├── snapshot.py      # markdown renderer (formerly dashboard.py)
├── serve.py         # HTTP server (formerly dashboard_serve.py minus HTML)
├── progress.py      # progress event emitter
├── cli.py           # trellis-dashboard entry point
├── progress_cli.py  # trellis-progress entry point
└── web/index.html   # single-page UI, loaded via importlib.resources
```

The HTML lives as a real file rather than an embedded Python string so PR2's
watcher can detect edits to it (otherwise the bytecode would be cached and we
would need to invalidate `__pycache__` to pick up CSS/JS changes).
