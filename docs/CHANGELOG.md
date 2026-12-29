# Changelog — pkport

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Releases are cut by pushing a
`v*` tag, which triggers `.github/workflows/release.yml` to publish the wheel, the sdist,
and `pkport.exe`.

## [Unreleased]

### Added

- `--force` escalates a kill when a process ignores termination: after the 2 s grace period the
  survivors are sent `kill()` (what `kill -9` does) and waited on again, and the message says
  which processes died after escalation so a cooperative process stays distinguishable from a
  stubborn one. Both guards, the system-process rule and the `config.toml` rules, are re-checked
  on the live process immediately before that `kill()`, because an extra 2 s is time for a PID to
  be recycled, and a refusal there is reported beside "still running after escalation" instead of
  being swallowed. Without the flag nothing changes: a survivor is still only counted as
  `stalled`, reported as still running, and exits `2`. `KillResult.escalated` carries the count so
  the exit code and the green/yellow rule stay honest, in single kills, batch kills and
  `--wait --kill` alike; `--force` with `--list`, `--json` or a bare `--wait` is a usage error.
  On Windows `terminate()` is already a hard kill, so there is nothing to escalate there. Added
  for #41.
- `ruff` (lint and format check) and `pyright` now gate CI before the test suite and are
  available locally through `make lint`. Both sit in the `dev` dependency group, so the locked
  versions are what contributors and CI run. Ruff is configured at 100 columns with an explicit
  rule set in `pyproject.toml`, and the code was fixed and formatted once so the gate starts
  green — style and type problems fail the build instead of the review. Added for #32.
- An optional `config.toml` (`$XDG_CONFIG_HOME/pkport/config.toml`, else
  `~/.config/pkport/config.toml`) protects ports and processes from being killed:
  `protect_ports = [5432]` and `protect_processes = ["postgres"]`. A matching row is refused
  in the picker and with `-k` — `-y` does not override it — and carries the same `⚠` marker
  as a system process, but its message names the rule that matched and how to lift it rather
  than reusing the system-process wording; a row protected by both reports both reasons. An
  absent file protects nothing and a malformed one warns on stderr and protects nothing
  either. Added for #31.
- `--protocol tcp|udp|all` picks which socket type the listing, the picker and `--json` scan;
  the default stays `tcp`, and a TCP listing is unchanged. UDP has no listening state, so a
  socket with a peer address is treated as a client on an ephemeral port and left out, which
  leaves the listeners — a DNS resolver on 53, mDNS on 5353, a game server. With `all` a port
  number held over both TCP and UDP renders as two rows rather than merging its owners: the
  table gains a `PROTO` column and `--json` a `protocol` field. `--kill` and `--wait` act on
  one port, so they need one protocol — `--protocol all` is a usage error there. Added for #30.

## [0.6.1] — 2026-12-16

### Fixed

- The scan no longer dies when the socket table is refused, which macOS does for an unprivileged
  process unless every connection is root-owned. It falls back to `lsof`, which still lists the
  connections that user may see — also the only ones they could kill — and says so rather than
  passing a partial list off as the whole one: the table gets a warning above it, `--json` puts
  that warning on stderr so stdout stays a document, and the picker header carries a `⚠`.
  Fixed for #47.
- Process names, owners, executable paths and container names are sanitised before they reach
  the terminal. A local process chooses its own name, and escape sequences placed there were
  executed by the terminal emulator in the table, the picker rows, the kill-result message and
  the system-process warning. Non-printable characters now display as `?`, one column each so
  the layout does not move; `--json` still carries the raw value, escaped by `json.dumps`.
  Fixed for #50.

## [0.6.0] — 2026-12-13

### Added

- `--wait PORT` blocks until nothing is listening on that port, then exits `0` — the inverse of
  killing, for scripts that have to free a port before starting something. `--timeout N` is a
  ceiling rather than a duration and gives up with its own exit code `3`; `--wait P --kill P`
  frees the holder first. Progress is drawn only on a terminal, so a pipe captures nothing.
- `--sort port|cpu|name` orders the listing and the picker's initial order. `cpu` sorts
  descending with unreadable samples last, and every key breaks ties by port so the list does not
  reshuffle itself between scans. The default order is unchanged.
- `--json` prints the listing as an array of row objects for scripting, so consumers no longer
  parse column positions. `--paths` adds each process's executable path, and also works with the
  plain table. Unreadable values stay `null` (and sets stay empty lists) rather than becoming
  `?`. `--json` always takes the non-interactive path and suppresses the banner.
- `/` in the picker narrows the list as you type, in a bordered `filter` box drawn above the
  rows so there is no doubt whether the search is active. The query matches ports, process
  names, users and container names — not the rendered line, whose PID and CPU digits would
  match almost anything. `Backspace` edits, `Esc` clears, and `Enter` commits the query instead
  of killing, so a half-typed search cannot kill the row it happens to be pointing at. Every
  other key stays a single-key command while you are not typing.
- `--filter-cwd`, and `f` in the picker, keep only the processes that belong to the current
  project — the git root above the working directory, matched on a process's working directory
  or its executable path. The header is marked `[project]` while it narrows, and the filter
  fails open: when nothing matches, every row is shown and the header says so.
- A container-published port shows the container's name beside the proxy process that owns it,
  so a Docker dev server is identifiable instead of reading as `com.docker.backend`. Resolved
  from the Docker CLI, which stays optional: absent or stopped, the output is unchanged and the
  scan pays nothing.

### Changed

- The wheel and the `.exe` are built from a locked dependency set and a pinned build backend,
  so a release cannot pick up a newer build backend or a re-resolved dependency set than the
  one that was reviewed.

## [0.5.0] — 2026-12-04

### Added

- `pkport --version` reports the installed version, read from package metadata so
  `pyproject.toml` stays the single source of truth. The standalone `.exe` bundles that
  metadata, so it no longer says `unknown`.
- The built `pkport.exe` carries the project icon instead of PyInstaller's default, and the
  README shows the logo.
- The picker now refreshes itself every couple of seconds, so a port that appeared or died
  while the list was open shows up without relaunching. `r` forces an immediate refresh, and
  the timer pauses while rows are marked so nothing moves under a selection.
- Multi-select in the picker: `space` marks rows and `Enter` kills the whole marked set after a
  single confirmation, so clearing five servers is one pass instead of five. A batch is
  all-or-nothing — every row's identity is revalidated before the first kill, and if any
  selected row is a protected or unverifiable process, nothing is terminated.
- A grouped view in the picker: `g` collapses ports held by the same process into one row,
  listing its ports (shortened to a count when they do not fit the column) and showing the
  process's CPU once rather than once per port.

### Changed

- The picker's `CPU` column now refreshes every 2 seconds while the list is open, and each
  refreshed value is an average over that interval rather than a single 100ms slice —
  steadier, and closer to what `top` reports. The first render after a scan still reflects
  the ~100ms priming window for processes it had not sampled before.
- Rescans reuse cached `psutil.Process` objects, so pressing `p` no longer re-primes every
  process and skips the sampling sleep when nothing is new.

### Fixed

- `pkport -k` now exits non-zero when nothing was killed (`0` killed, `1` nothing to kill,
  `2` found but blocked), so scripts can branch on the outcome instead of parsing prose.
- A process that survives `terminate()` past the grace period is reported as still running
  rather than "already gone", and counts as blocked rather than nothing-to-kill.
- Kill messages are only green when something actually died; refusals and denials are shown
  as warnings.
- The interactive picker no longer crashes when no listening port can be attributed to a
  process; it falls back to the plain table with an explanation.
- If automatic refresh fails three times in a row the timer stops and the header says so,
  rather than retrying silently forever. `r` still refreshes by hand.

## [0.4.0] — 2026-11-28

### Added

- Header row above the port list, in both the interactive picker and `pkport -l`.
- `PROCESS` is followed by a `USER` column showing the process owner.
- `CPU` column showing the primary per-process CPU percentage, right-aligned, summed
  across the PIDs sharing a port.
- The header grows with the `PATH` column when `p` is pressed.

### Changed

- The header and every row now render from one column spec, so they can no longer drift
  apart.
- Values the OS refuses to report (`AccessDenied`, `NoSuchProcess`) render as `?` in their
  own column instead of dropping the row.
- A full scan is slower by roughly the CPU sampling interval plus two `cpu_times()` reads
  per process (~0.7s for 34 processes on a Windows machine with EDR active).

### Fixed

- `pkport -l` no longer builds its header from separate hardcoded strings.

## [0.3.0] — 2026-08-07

### Added

- Guardrail against killing system-level processes: system rows are marked ` ⚠` and are
  refused in both the TUI and the CLI.
- Kill-time revalidation of process identity, so a PID recycled between scan and kill
  cannot be terminated. Fails closed when the live identity is unreadable.

### Changed

- Clearer `click.echo` messaging throughout the kill flows.

### Removed

- `Qodo.md`.

## [0.2.0] — 2026-08-04

### Added

- `p` key toggles a `PATH` column showing each process's executable path, scanned lazily
  only when the column is shown.
- `a` key to type a port number instead of scrolling to its row; the port is resolved
  against the current scan, so it must be listening.

### Changed

- The `p` refresh maps rows by port instead of by position, so a port that disappears
  between scans cannot shift another row's data.

### Security

- Added explicit `permissions` to the GitHub Actions workflows, closing code-scanning
  alert #1.

### Fixed

- Various Codacy, CodeRabbit, and Qodo review findings.

## [0.1.0] — 2026-08-03

### Added

- Listening TCP port discovery with PID and process-name resolution via `psutil`.
- Interactive picker (`questionary`) with arrow-key navigation, `Enter` to kill, `q` to
  quit, and per-kill confirmation.
- `--list` / `-l` plain-text table of ports, PIDs, and process names.
- `--kill PORT` / `-k PORT` to kill a specific port, with `-y` / `--yes` to skip
  confirmation.
- Non-TTY fallback: bare `pkport` prints the table instead of drawing a picker.
- `pytest` suite with `psutil` mocked, `Makefile` target, and a 3-OS CI matrix
  (Ubuntu, Windows, macOS).
- Release workflow building a wheel, an sdist, and a standalone Windows `.exe`
  (PyInstaller, UPX disabled).
- `README.md` with install paths for `uv tool`, `pipx`, `pip`, wheel, and `.exe`.

[Unreleased]: https://github.com/agniveshtm/pkport/compare/v0.6.1...HEAD
[0.6.1]: https://github.com/agniveshtm/pkport/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/agniveshtm/pkport/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/agniveshtm/pkport/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/agniveshtm/pkport/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/agniveshtm/pkport/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/agniveshtm/pkport/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/agniveshtm/pkport/releases/tag/v0.1.0
