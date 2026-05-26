# trellis-dashboard

Read-only HTTP dashboard + progress emitter for [trellis](https://github.com/) task
repos. Stdlib-only Python package designed for `pipx` installation.

> Status: **alpha** (PR1 — initial extraction from the GEM5 in-tree scripts).
> Hot-reload (`serve --watch`) and `install-service` are stubbed for PR2/PR3.

## Install

```bash
pipx install -e ~/projects/trellis-dashboard
```

This puts `trellis-dashboard` and `trellis-progress` on `PATH`.

## Use

From inside any trellis-managed repo (any directory beneath one that contains
a `.trellis/` folder):

```bash
# Serve the live dashboard on http://127.0.0.1:47821/
trellis-dashboard serve

# Write a markdown snapshot under .trellis/workspace/<dev>/DASHBOARD.md
trellis-dashboard md

# Print the markdown snapshot to stdout
trellis-dashboard md --stdout

# Emit a progress event for the current task
trellis-progress emit --current --phase implement --step "wrote loader"

# Tail recent progress events
trellis-progress tail --current -n 10
```

`trellis-dashboard` auto-discovers the repo root by walking up from `cwd`
looking for a `.trellis/` directory — exactly like the original in-tree
scripts.

## Commands

### `trellis-dashboard`

- `serve [--host H] [--port N] [--archive]` — start the local HTTP server
- `md [--stdout] [--archive]` — render the markdown snapshot
- `install-service` — *(stub, PR3)* install systemd user unit or zsh launcher

### `trellis-progress`

- `emit <task> --phase X --step Y [--pct N] [--note ...] [--status ...]`
- `done <task>` — terminal event (`pct=100`, `status=done`)
- `reset <task>` — delete `progress.jsonl`
- `tail <task> [-n N]` — print last N events

In all subcommands the `<task>` argument may be a task dir, slug, or id;
omit it and pass `--current` to use the task pointed to by
`.trellis/.current-task`; the `TASK_JSON_PATH` env var (set by
`task.py` lifecycle hooks) is also honored.

## License

MIT
