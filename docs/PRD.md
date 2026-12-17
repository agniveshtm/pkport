# PRD — pkport

> Reconstructed from the README, commit history, and shipped behaviour when the docs
> folder was bootstrapped on 2026-11-28. Scope statements describe what the tool does
> today; anything aspirational is marked as such.

## Overview

`pkport` is a terminal tool for answering one question and acting on it: *which process
is holding this port, and how do I kill it?*

The usual answer is a two-step slog — `netstat -ano` / `lsof -i` to find a PID, then
`taskkill` / `kill` with the right flags and elevation. `pkport` collapses that into a
single command: it scans listening TCP ports, resolves the owning process, and kills it
either from an interactive picker or from a one-line CLI call.

It ships as a Python package (`uv` / `pipx` / `pip`) and as a standalone Windows
`.exe`, and runs on Linux, macOS, and Windows.

## Goals

- **Discover fast.** One scan yields every listening TCP port (UDP on request) with its PID,
  process name, owner, and CPU usage.
- **Resolve correctly.** A port maps to the actual owning process, including the case
  where several PIDs share one port.
- **Make killing one keystroke.** Pick a row in the TUI, confirm, and the port is free —
  without leaving the terminal or remembering flags.
- **Be scriptable.** `-l` and `-k <PORT> -y` work with no TTY, for CI jobs and shell
  pipelines.
- **Refuse to do damage.** Never terminate kernel/system-level processes, and confirm
  before every kill unless explicitly told not to.
- **Degrade honestly.** Blocked reads (permissions, elevated processes) show `?` instead
  of dropping data or crashing.
- **Install anywhere.** No Python required for the `.exe`; one command for the package.

## Non-Goals

- **Not a process manager.** No supervision, restarting, monitoring, or resource limits.
  It kills a thing and exits.
- **No UDP by default.** The scan is `kind="tcp"` unless `--protocol udp|all` is passed;
  UDP is opt-in because a merged list gets noisy fast, and UDP has no listening state, so a
  socket with a peer address is a client rather than a listener.
- **Not remote.** Only the local machine is inspected (`psutil.net_connections`); there
  is no SSH/agent mode for another host.
- **No privilege escalation.** If killing a process needs admin/root, `pkport` reports
  the refusal — it does not self-elevate or prompt for credentials.
- **No GUI.** Terminal only, by design.
- **No port management.** No forwarding, tunnelling, reserving, or reserving-release of
  ports.
- **No persistent state.** No config file, no history, no allowlist of ports to protect
  beyond the built-in system-process guard.

## User Stories / Use Cases

1. **Stale dev server.** I started three dev servers, closed two terminals, and port 3000
   is still taken. Run `pkport`, see `3000 — node`, press Enter, confirm, done.
2. **Which process is on this port?** Run `pkport -l` and read the table: port, PID,
   process name, owner, CPU.
3. **Free a port from a script.** A setup script needs port 8080 clear; it calls
   `pkport -k 8080 -y` and continues if nothing was listening.
4. **Kill a port without scrolling to it.** The list can be long; press `a` and type the
   port number instead of navigating to its row. The typed port is resolved against the
   current scan, so it has to be listening — otherwise it is reported as not listening.
5. **See where a process lives.** Press `p` to add the executable path column — useful
   for telling two same-named processes apart.
6. **Don't let me break my machine.** A system service holds a port; `pkport` labels the
   row with a warning marker and refuses to kill it, both in the TUI and the CLI.
7. **Spot a runaway process.** The CPU column shows a process burning a core, so the
   right one gets killed.
8. **Non-interactive environment.** Stdout is piped, so `pkport` falls back to a plain
   listing instead of trying to draw a picker.
9. **Feed a script.** A script wants the list, not a picture of it: `pkport -l --json` emits
   rows as objects, so nothing parses column positions that move whenever a column is added.
10. **Find what's eating the machine.** `pkport --sort cpu` puts the busiest process first and
    unreadable samples last, instead of leaving that to a scan down the CPU column.
11. **Free a port before starting something.** A restart loop kills the holder and then waits
    for the socket to actually clear (`pkport --wait 8000 --timeout 30`) rather than assuming
    the kill was enough and racing the release.
12. **Find what's on a UDP port.** A DNS resolver on 53, mDNS on 5353 or a game server holds a
    UDP port with no connection state to inspect; `pkport --protocol udp` lists it with the same
    columns, and `--protocol all` shows a TCP and a UDP owner of one port number as two rows.

## Success Criteria

- A port's PID and process name resolve correctly for every listening TCP socket the OS
  will report to the current user — and, with `--protocol udp|all`, for every bound UDP
  socket, with a port held over both protocols shown as two distinct rows.
- Kills are confirmed before they happen (unless `-y`), and system-level processes are
  never terminated — including when a PID is recycled between scan and kill.
- A blocked attribute (`AccessDenied`, `NoSuchProcess`) degrades to `?` or a warning
  message, never a traceback and never a silently dropped row. A refused socket table is
  the same principle one level up: the scan falls back to `lsof` and labels the result
  partial instead of failing.
- The same behaviour on Ubuntu and Windows, with one documented macOS difference: the
  socket table there is root-only, so an unprivileged run lists what `lsof` may see and
  says the list is incomplete. The CI matrix runs the suite on all three, but every
  listing test mocks `psutil`, so a green macOS run proves nothing about this.
- All four entry points work: bare `pkport` (TUI), `pkport -l`, `pkport -k PORT`,
  `pkport -k PORT -y`, plus the non-TTY fallback.
- Installing via `uv tool`, `pipx`, `pip`, wheel, or the `.exe` yields a working
  `pkport` command.
- The listing is usable from a script: `--json` needs no column parsing, `--sort` reorders the
  rows without letting them reshuffle between scans, and `--wait` reports through a
  distinguishable exit code (`3` on timeout) rather than prose.
