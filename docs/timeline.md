# Timeline — pkport

> Append-only, newest at the bottom. One `## YYYY-MM-DD` heading per work session.
>
> The entries before 2026-11-28 were reconstructed from the commit history when this
> folder was bootstrapped; they record what landed, not a live session log.

## 2026-08-01

- Initialized the project: package skeleton, `pyproject.toml`, `.gitignore`.

## 2026-08-02

- Added the `PKPORT` ASCII banner and the `questionary` style theme.
- Wired the dependencies and the `main` entry point.
- Split styling out of `style.py` into `ui.py` with the banner/print helpers.

## 2026-08-03

- Implemented the core: TCP listening-port discovery, port→PID→process resolution, and
  killing from an interactive picker. Merged as PR #1.
- Fixed the Click option binding — `expose_value=False` keeps the option out of
  `ctx.params` so `main()` needs no parameter for it; the callback itself runs because
  the option is `is_eager=True`.
- Added the `pytest` suite, `Makefile`, and both GitHub Actions workflows.
- Wrote `README.md` and added the MIT `LICENSE`.
- Added PyInstaller as a dev dependency together with `pkport.spec`, giving the
  standalone Windows `.exe`; also corrected the install instructions and `release.yml`
  (PR #3).
- Fixed the `--list` flag so it actually fires during parsing (PR #4).
- Added `permissions: contents: read` to both workflows, closing code-scanning alert #1
  (PR #5).
- Cleared several rounds of Codacy, CodeRabbit, and Qodo findings along the way.
- Tagged **v0.1.0** (immediately after PR #4, before the PR #5 permissions fix).

## 2026-08-04

- Added the `p` key: toggle a `PATH` column showing each process's executable, scanned
  lazily only when the column is shown.
- Added the `a` key: type a port number instead of scrolling to its row. The typed port is
  resolved against the current scan, so it must be listening.
- Fixed the p-toggle refresh to map rows **by port** rather than by position, so a
  vanishing port cannot push the wrong data into a row.
- Cleared another round of Codacy / CodeRabbit / Qodo findings.
- Bumped to **v0.2.0**; merged as PR #7.

## 2026-08-06

- Cleaned up the wording of several `click.echo` messages.

## 2026-08-07

- Added the system-process guardrail: system/kernel processes are marked ` ⚠`, refused in
  both the TUI and the CLI, and revalidated at kill time so a recycled PID cannot be
  terminated (fails closed when identity is unreadable). Issues #8–#11, PR #12.
- Removed `Qodo.md`.
- Bumped to **v0.3.0**; merged as PR #13.

## 2026-11-01

- Dependabot bumped setuptools 83.0.0 → 84.1.0 (PR #14).

## 2026-11-28

- Filed issue #15 for the port-table interface: a header row, a `USER` column, and a
  `CPU` column.
- Implemented it: a single `COLUMNS` spec now drives both the header and every row, so
  the TUI (header rendered as a leading separator, skipped by the pointer) and the `-l`
  table cannot drift. Added `USER` from `username()` and `CPU` from the primary
  `cpu_percent()`, primed and re-read after 0.1s; blocked reads fall back to `?` via a
  shared `_safe_attr()` helper. Test count 10 → 40, including headless TUI tests that
  drive real keystrokes. Merged as PR #16.
- Reordered the columns to `PORT PID PROCESS USER CPU` so the owner follows the process.
- Bootstrapped this `docs/` folder (PRD, architecture, decisions, changelog) after the
  fact — the project had run for three months without one.
- Filed 15 backlog issues (#18–#32) from a review of what the tool still lacks: two defects
  and thirteen features.

## 2026-11-29

- Fixed #18: `-k` returned `0` on every failure path, so a script could not tell a kill from
  a refusal. `kill_row()` now returns a structured `KillResult` and `kill_port_flow()` maps
  it to `0` killed / `1` nothing to kill / `2` found but blocked, documented in the README.
- Fixed #26: the picker crashed with `AttributeError: 'InquirerControl' object has no
  attribute 'pointed_at'` when no listening port could be attributed to a process, because
  questionary cannot place the pointer when every choice is disabled. `interactive_tui()`
  now detects that case and falls back to the plain table with an explanation.
- Added a `print_rows()` helper so `list_plain()` and the fallback render through one path.
- Addressed the CodeAnt review on PR #33: a process that survives `wait_procs()` was being
  reported as "already gone" with exit 1, and kill messages were styled green regardless of
  outcome. Added a `stalled` count to `KillResult` (blocked, not nothing-to-kill) and a
  `color` property so only a real kill is green.
- Fixed #19: added `--version`, read from `importlib.metadata` so `pyproject.toml` stays the
  single source of truth. The frozen exe needed `copy_metadata("pkport")` in `pkport.spec`,
  otherwise it reports `unknown`; `release.yml` now asserts the exe's version matches
  `pyproject.toml` instead of only smoke-testing `--help`.
- Made the picker's CPU column live (option B from the feasibility study): a `ProcCache`
  keeps one `psutil.Process` per PID so `cpu_percent()` deltas span the real elapsed
  interval, and a daemon thread re-samples CPU-only every 2s then calls
  `app.invalidate()`. Rows are never reordered, so the pointer cannot land on a different
  process than the one aimed at. Measured 100-300ms per tick for ~30 processes, so 2s
  rather than the 1s the estimate assumed.

## 2026-11-30

- Addressed the CodeAnt review on PR #35. The live tick and the `p` rescan shared
  `ProcCache` without synchronization: reproduced wrong readings (a core-saturating process
  reported 66.5%) though not the dict-mutation crash, and put every cache operation plus
  both sampling paths under one `RLock`.
- A denied `cpu_percent()` was evicting the PID as if it had died, and since live ticks only
  sample cached PIDs that row stayed `?` until a rescan. Denial now keeps the entry and
  retries on the next tick; only `NoSuchProcess` evicts.

## 2026-12-01

- Implemented #20: a `ProcessRow` type and a `group_by_process()` pivot, so the picker can
  render one row per process with `g`. A real 5-row list collapsed to 3 in testing, with CPU
  summed across a process's ports. Grouping is a view over the same scan, so `g` costs no
  rescan, and the flat view stays the default because people also think in ports.
- Grouped by the whole pid *set*, not a single pid: one port can be held by several
  processes and a `PortRow` only carries their summed CPU, so splitting would invent an
  attribution. Rows with no resolvable pid group together and stay unselectable.
- Replaced the per-choice title patching that `p` used with one `rebuild()` path shared by
  `p` and `g`, mapping the pointer by port instead of by position. That also fixed `p`
  silently keeping rows whose port had disappeared.
- Fixed the CodeAnt findings on PR #36, three of them real:
  the grouped view summed each row's CPU, so a process holding three ports reported three
  times its load and then dropped when the live tick recomputed it per pid — a group's rows
  all carry the same sample, so it is taken rather than added;
  the ports cell used a fixed four-port cap that overflowed the 20-wide column, so the cell
  is now built against its own width;
  and `a` resolved a typed port against the rows captured before a `p` rescan, so it now
  re-scans before resolving.
- Implemented #21: `space` marks rows and `Enter` kills the marked set after one confirmation.
  Selection is a set of ports rather than rows (rows are unhashable and change identity each
  scan), rendered through a fixed gutter; `g` clears it because regrouping changes what a row
  covers, and a batch touching a system-level row is refused whole rather than partly killed.
- CodeAnt caught that the all-or-nothing promise only covered scan-time names: the batch was
  killed sequentially, so a row whose pid had been recycled was refused by `kill_row()`'s own
  revalidation only after the earlier rows were already dead. `kill_rows()` now preflights
  every row's live identity before terminating any of them.
- Implemented #22: the picker now refreshes itself every 2s, like a task manager. `r` stays
  as the manual fallback. The tick does a full rescan while nothing is marked and drops to the
  CPU-only pass once something is, so rows never move under a selection; tick and key
  handlers share one lock and swap the choice list by assignment rather than mutating it. The
  loader is `rescan(show_paths)` instead of a lambda hardcoding `collect_paths=True`, so a
  refresh only pays for executable paths when that column is on, and a refresh prunes marks
  whose port stopped listening — a stale mark would otherwise re-arm against whatever process
  took the port number next.
- Reversed my own call on auto-refresh within the session: the "15% of a core" objection was
  wrong, because the CPU tick it replaces already pays for the `cpu_times()` pass.
- Fixed the CodeAnt review on PR #38: the timer checked for marks before scanning and then
  installed the result regardless, so a mark made during a scan was overwritten; marks were
  keyed by port alone, so a rebound port inherited one; an unpickable rescan could replace a
  usable list; and one bad scan killed the refresher thread. Marks now record the pid set they
  were made against, the install is re-validated under the lock via `_install_refresh()`, and
  the tick survives a transient failure.
- Fixed the Codacy finding on PR #38 (*Try, Except, Continue*): the refresher's
  `except Exception: continue` is gone. Failures are counted by `_record_refresh_failure()`,
  three in a row stop the timer and flag the header with the manual `r` fallback named.

## 2026-12-05

- Ran a full security audit of v0.5.0 (`060314b`) with the `security-audit` skill. No target
  code was executed — no OS-enforced sandbox was available — so nothing could be *confirmed*;
  two leads came back `needs_validation` and two candidates were rejected by independent
  verification. Artifacts live outside the repo, in
  `~/security-audit-skill/pkport/run-2/`; the repository was not modified by the audit.
- Fixed the two build-chain findings it surfaced. `[build-system].requires` pinned
  `uv_build>=0.11.28,<0.12.0`, a version range holding no lock entry, so `uv build` resolved
  the backend that produces the published wheel from PyPI at release time inside a
  `contents: write` job — it was floating to `0.11.33` today. The backend is now pinned
  exactly and also listed in the locked `dev` group, so `uv.lock` records it with an sdist
  and per-wheel `sha256` like any other dependency.
- `uv.lock` had gone backwards: `revision = 5` at the prior audit's ref (`81421f0`,
  2026-11-01) and `revision = 3` from v0.4.0 onward, i.e. it had last been written by an
  older uv than the one that produced the reviewed revision. Adding `uv_build` to the lock
  forced a rewrite and it is `revision = 5` again. Confirmed by `git show 81421f0:uv.lock`,
  not by recall — the earlier note that it was a downgrade was right, and a plain
  `uv lock` is a no-op at `revision = 3`, so re-locking alone would not have shown it.
- Added `--locked` to every `uv sync` in both workflows and `uv build --no-build-isolation`
  in `build-package`, with a `uv sync --locked` there so the pinned backend is installed.
  The point is not tidiness: without `--locked` an out-of-date lock is silently re-resolved
  in the write-scoped job and the release is built from inputs no commit recorded.
- Verified the artifact path end to end on this machine: `uv sync --locked` resolves 20
  packages, `uv build --no-build-isolation` produces the sdist and then the wheel *from* that
  sdist exactly as CI does, `uv lock --check` exits 0, and the suite is still 90 passed with
  pyright clean.
- The audit also produced two runtime leads I did not touch, because neither is a fix that
  can be called correct without the runtime observation the audit could not make: `kill_row`
  re-derives the process from a scan-time PID and revalidates protection only, never
  identity; and peer-set Linux process names reach the terminal unencoded through five
  `click.echo` sites.
- Applied the CodeAnt finding on PR #40. Pinning the backend was not sufficient by itself:
  `uv sync` builds the root project through that same build isolation, so the sync that
  installed the pinned backend was itself resolving it from `[build-system].requires`, outside
  `uv.lock` — the write-scoped job could execute a backend the lock did not vouch for. Every
  job now syncs twice: `--no-install-project` first, to install the locked set while building
  nothing, then `--no-build-isolation` to build the project against the backend the lock
  hash-pins. Checked from a clean project environment that both steps succeed and that the
  wheel and sdist are produced by the locked backend.
- Implemented #23: a container-published port now shows the container's name beside the proxy
  process that owns it, so `com.docker.backend` on 5432 reads as `postgres-dev`. The lookup
  shells out to `docker ps`, so it is gated — only run when a listener's name matches a known
  Docker proxy, outside the `ProcCache` lock, with a ten-second cache of both results and
  failures. Every failure mode returns an empty map rather than failing the scan.
- Verified the degradation path live rather than only mocked: Docker's CLI is installed on this
  machine but its daemon is stopped, and `docker_containers()` returns `{}` in 255 ms with no
  exception, while a full `scan_ports()` over 45 real listeners still completes in 376 ms. The
  "with Docker running" half of the issue's acceptance criteria is covered by unit tests against
  the documented `docker ps` output shape, not by a real container, because no daemon was
  available to start one.
- Implemented #24: `--filter-cwd`, and `f` in the picker, keep only the processes belonging to
  the current project — the git root above the working directory. A row matches on its working
  directory or its executable, so an interpreter under `.venv`/`node_modules` is caught even
  when Windows refuses to report the cwd. The predicate is computed lazily per row and cached,
  so the filter costs nothing while it is off, and it fails open: with no match, every row is
  shown and the header says "showing all".
- A test caught a one-render lag of my own making: `rerender()` wrote the header before
  `view()` recomputed the filter's fallback flag, so the header reported the previous state.
  The list is now built first and the header written after it.
- Verified both paths against the real machine rather than only in tests: from the repository
  the list narrows to the handful of listeners started there, and from an empty directory no
  process matches, so the fallback prints its note and shows all 44 ports.
- Implemented #25: `/` opens a typing mode in the picker and narrows the list as you type,
  matching ports, process names, users and container names. Deliberately not questionary's
  `use_search_filter`: it binds every printable key and would swallow `a`, `p`, `q`, `g`, `f`,
  `r` and `space`, so `p` could never be typed to search for `postgres`. The command bindings
  now carry `filter=idle` and the typing ones `filter=typing`, both from one state flag;
  `use_jk_keys` is off because `j`/`k` would steal two letters from every query.
- Two deliberate safety choices: `Enter` commits the query rather than killing, so a half-typed
  search cannot kill the row it happens to point at, and a query matching nothing fails open to
  the full list with `(no match)` in the header — partly because questionary cannot place the
  pointer on an all-disabled list, which is the 0.5.0 empty-picker crash. Searching is scoped to
  fields, not the rendered row, after the issue's spike measured `30` matching 2 of 44 rows off
  PID and CPU digits.
- The issue's spike expected a monkeypatched `InquirerControl.filtered_choices`; not needed.
  `build_choices()` already rebuilds on every `g`/`p`, so the filter is one more predicate in
  `view()`. 132 → 148 tests, driven headlessly through real keystrokes.
- Corrected #25 after trying it for real: the query was being appended to the header row, so on
  a long table the only sign that a search was active sat inside the thing being filtered. It is
  now a bordered `Frame` titled `filter`, inserted between the question prompt and the rows at
  index 1 of questionary's root `HSplit`, with `searchbox`/`-active`/`-miss` styles for the
  contents. Two gotchas recorded in DECISIONS: questionary's own search line renders *below* the
  list and only when its internal filter is set (which pkport never sets), and the frame has to
  be inserted via `to_container()` or the first render dies on `Frame has no attribute reset`.
- The catch-all typing binding now returns `NotImplemented` for non-printable keys instead of
  swallowing them, so the arrows, `Ctrl+C` and everything else fall through to questionary while
  the box has focus — a catch-all that eats them leaves no way out but the two keys bound here.
- Verified the box by rendering the picker headlessly into a `PlainTextOutput` and reading the
  drawn screen, rather than assuming `Frame` looks right: `┌────| filter |────┐` with the query
  inside, above the rows. 148 → 154 tests.
## 2026-12-13

- Implemented #27: `--json` prints the listing as an array of row objects built from `PortRow`,
  so scripts stop parsing column positions. `--paths` was added because the issue referred to it
  as though it existed — the CLI had no way to ask for paths at all — and it feeds both the
  table and the JSON. Unknown `cpu` stays `null`; unreadable sets stay empty lists, which is
  what keeps a process genuinely named `?` distinguishable from a denied one.
- `--json` implies the listing and suppresses the banner, and the project filter's fail-open
  note moves to stderr so `| jq` never sees prose. `-k` with `--json` is a usage error: a kill
  has no row array to describe and already reports through its exit code.
- Verified against the real machine, not only in tests: `pkport -l --json` emits 44 rows that
  `json.loads` accepts, and the empty case prints `[]` rather than prose. 154 → 166 tests, and
  the schema is now documented in the README as the issue required.
- Implemented #28: `--sort port|cpu|name` orders the listing and the picker's initial order.
  `cpu` sorts descending with unreadable samples last - a denied read must not rank as an idle
  process - and every key breaks ties by port ascending, which is what stops the list
  reshuffling itself between scans as the samples move. The picker needed no new machinery for
  the pointer: `rerender()` already remaps by port, so a re-sort under a live tick keeps the
  pointer on the process it was on.
- Verified against the real machine: `pkport -l --json --sort cpu` returns the samples in
  descending order with the unknowns at the end. 168 -> 180 tests, covering each key, the ties,
  the `None` case, the grouped row ordering by its lowest port, and the pointer staying on the
  same port across a refresh.
- Implemented #29: `--wait PORT` blocks until nothing is listening, then exits 0, with
  `--timeout N` as a ceiling rather than a duration. The poll deliberately avoids
  `collect_listening_ports()` - that primes a CPU sample per pid behind a 100 ms sleep and reads
  name/username for every listener, ~0.6 s an iteration, against ~1 ms for the filtered socket
  table. The timeout got its own exit code (`3`), since 0/1/2 already mean killed, nothing to
  kill and blocked.
- `--kill` had to become a pair: the issue proposes `--wait PORT --kill`, but `--kill PORT` was
  already spent on the kill flow, so the combination is `--wait P --kill P`. A failed kill on the
  same port exits immediately instead of waiting out a holder that cannot be removed. Progress is
  drawn only on a TTY, so a pipe captures nothing.
- Tests use a real throwaway listener rather than a fixed sleep, as the issue asked: bind an
  ephemeral loopback socket, close it on a timer, and assert the wait returns promptly; a second
  test holds the listener and asserts exit `3` at the deadline. 180 -> 192 tests.
- Fixed the macOS CI leg for #29: `psutil.net_connections()` raises `AccessDenied` there unless
  every connection is root-owned - psutil documents it and swallows only `NoSuchProcess` - so the
  nine tests that bind a real listener went red while every mocked test stayed green.
  `_port_is_listening()` now falls back to `_port_is_free()`. The first fallback used
  `connect_ex()` and was wrong: a listener with a full accept backlog refuses connections, so
  "cannot connect" read as "nothing listening", and a `listen(1)` socket filled up within two
  polls. Binding instead opens no connections and is the question the next command asks anyway.
- Noted while fixing it, not fixed here: `collect_listening_ports()` calls
  `psutil.net_connections()` unguarded, so `pkport -l` and the picker should hit the same
  `AccessDenied` on an unprivileged macOS host. 195 tests.

## 2026-12-14

- Released v0.6.0: tag on the bump commit, `release` and `test` both green, wheel, sdist and
  `pkport.exe` published.
- Implemented #47, the latent bug noted above. The scan tries the socket table first and, when
  it is refused, reads `(port, pid)` pairs out of `lsof -nP -iTCP -sTCP:LISTEN -F pn`; name,
  path, user and cpu stay `psutil.Process` reads, so rows are shaped identically either way.
  Chose the fallback over an empty list with a warning because the connections lsof shows are
  also the only ones an unprivileged user could kill.
- The refusal is reported rather than hidden: `_LAST_SCAN_PARTIAL` drives a warning above the
  plain table, a `⚠ partial list` in the picker header, and stderr under `--json` so stdout
  stays a document. Empty-and-refused gets its own sentence, since "No TCP ports are being
  listened on" would be false. lsof exit 1 ("matched nothing") counts as an answer; 2 and up do
  not. 195 -> 211 tests, covering the fallback, a missing or wedged lsof, a non-zero exit, the
  field parser's address forms, and both front ends' notes.
- Verified end to end through the real CLI with `net_connections` forced to raise: `-l` renders
  the lsof rows, `--json` emits a parseable array with the warning on stderr, and a refused
  table with nothing to show prints the two honest lines instead of a traceback. Not verified on
  macOS itself - the tests mock the refusal, so psutil's real trigger condition and lsof's real
  output are still an open item on #47.

## 2026-12-16

- Implemented #49, from the audit of v0.6.0: `actions/checkout@v4` was the last action in
  either workflow still resolved through a floating tag, at four sites (`release.yml:15, 32,
  64`, `test.yml:18`), two of which run in a job holding `contents: write` that then publishes
  the release. All four are now pinned to `11d5960a326750d5838078e36cf38b85af677262`, which is
  what `v4` resolved to at the time (v4.4.0) — the pipeline behaves as before, and the tag can
  no longer move under it. Every `uses:` in both workflows is now a 40-character SHA.
- Implemented #50, the other half of the v0.5.0 audit lead that the new audit confirmed:
  process names, owners, executable paths and container names reached the terminal raw, and a
  local process picks its own name. `_printable()` replaces every non-printable character with
  `?` at the three builders that print a row — `_cells()` (table and picker),
  `system_warning()` and the names in `kill_row()`'s message — one character for one, so the
  column widths do not move. Sanitised at the render boundary rather than at ingestion, which
  keeps `--json` faithful: `json.dumps` escapes the bytes and a script still reads the true
  name. 211 -> 217 tests; the fixtures include an OSC 52 clipboard write and a title set.
- Codacy flagged two new issues on the PR: the lsof spawn passed a resolved path as `argv[0]`,
  which its rule reads as a non-static command, and a test fixture raised
  `subprocess.TimeoutExpired`. The spawn now passes the literal `lsof` on a PATH extended with
  `/usr/sbin` and `/usr/bin`, so the fallback still finds lsof without a variable argv; the
  test raises `TimeoutError`, an OSError the handler already catches. 217 -> 216 tests (three
  parametrised cases became two).
- CodeAnt called the result a critical hole: a bare `lsof` is resolved again after the
  `shutil.which` check, so a writable PATH directory could swap the binary in between. The
  mechanism is real and the severity is not — planting a file there needs write access to a
  PATH directory, which for another user means a world-writable directory on the victim's
  PATH, and for the same user is no boundary at all; every program invoking a command by name
  works this way, and `_query_docker()` already did. Taken anyway, because it is a deletion:
  the `shutil.which` gate is gone and the spawn's own lookup is the only resolution, so there
  is no check whose answer could disagree with what runs. A host without lsof now fails as a
  `FileNotFoundError` in the same silence.

## 2026-12-17

- Implemented #30: UDP sockets behind `--protocol tcp|udp|all`, default `tcp`. UDP has no
  listening state, so the filter is the peer address — a UDP socket with a `raddr` is a client
  on an ephemeral port, and what is left is the bound listener. A `PortRow` now carries its
  protocol and the scan keys on `(protocol, port)`, so a TCP and a UDP owner of one port
  number stay two rows instead of merging; `group_by_process()` keys on `(pid set, protocol)`
  for the same reason and `sort_rows()` breaks a port tie tcp-first.
- With `all` the table gains a `PROTO` column and `--json` a `protocol` field; with `udp` the
  columns stay the TCP ones and the payload keeps its shape, per the issue's "same columns".
  `--kill` and `--wait` take one protocol — `--protocol all` is a usage error — and the wait
  poll and bind-probe fallback follow the protocol. lsof runs `-iUDP` per protocol for `all`,
  skipping `->` connected sockets; Docker annotations stay on TCP rows only. 216 -> 241 tests,
  and verified against a real TCP and UDP socket bound to one port: `-l` lists one row,
  `--protocol all` lists two with the PROTO column, and the `-k --protocol all` check exits 2.
- Implemented #31: an optional `config.toml` under `$XDG_CONFIG_HOME/pkport/` (else
  `~/.config/pkport/`) with `protect_ports` and `protect_processes`. A matching row is refused
  in the picker, in `kill_rows`' preflight and in `-k`, and `-y` does not override it; it
  carries the same `⚠` marker, but `protection_warnings()` gives it its own message naming the
  rule, the matched entry and the file to edit — and returns both lines when the system rule
  and the config both hit. `KillResult.user_refused` keeps config refusals out of the
  "system-level" count. The config is read once (`tomllib`), absent protects nothing, a
  malformed one warns on stderr and protects nothing. 241 -> 255 tests; verified through the
  real CLI against a real listener behind a real config: the row renders with `⚠` and
  `-k PORT -y` exits 2 with the config wording.

## 2026-12-26

- Implemented #32: `ruff` 0.17.8 and `pyright` 1.1.414 added to the `dev` group, configured in
  `pyproject.toml` — line length 100, explicit `select = ["E", "F", "W", "I", "B", "UP"]`,
  `include = ["*.py"]` because ruff 0.17 otherwise reformats Markdown code blocks and checks
  `uv.lock`, and `[tool.pyright]` over `src` and `tests` at 3.12. Initial findings fixed
  rather than suppressed so the gate starts blocking: sorted imports, `zip(..., strict=False)`
  in `_format_cells`, a missing trailing newline, PEP 695 generics replacing the `TypeVar`s,
  four long lines wrapped, one `ruff format` pass. A new `lint` job in `test.yml` runs the
  three commands on ubuntu before the matrix; `make lint` runs them locally. 255 tests still
  pass; ruff, ruff format --check and pyright all clean.

## 2026-12-27

- Implemented #41: `--force` escalates the survivors of the 2 s `terminate()` grace period to
  `kill()`. `KillResult.escalated` counts the pids that died after the second step while they
  stay in `killed`, so `EXIT_OK` and the green/yellow rule are unchanged; the messages say
  "killed after escalation" in both the single-row and the batch wording, and the picker, `-k`
  and `--wait --kill` all pass the flag through. Both guards are re-checked on the live process
  immediately before `kill()`, a refused survivor stays in the "still running after escalation"
  tally, and `--force` with `--list`, `--json` or a bare `--wait` is a usage error. Without the
  flag nothing changed — the old stalled message is pinned by test. 255 -> 268 tests; verified
  through the real CLI against a real listener (`-k 8123 -y --force` kills and exits 0,
  `--list --force` exits 2, `--help` lists the flag). The ignore-SIGTERM path is test-only on
  this machine: on Windows `terminate()` is already a hard kill, so escalation cannot trigger.
