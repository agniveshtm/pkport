# Decisions — pkport

> Newest at the bottom. Append-only; superseded decisions are replaced by a new entry
> that links back, never by editing history.
>
> Entries dated before 2026-11-28 were reconstructed from the commit history and the
> shipped code when docs were bootstrapped. The decision and its observable rationale are
> accurate; options weighed in conversation at the time may not all be captured.

---

## 2026-08-01 — Python 3.12 with Click for the CLI surface

- **Decision:** Python 3.12, single `main` Click command with `--list` / `--kill` /
  `--yes` options.
- **Alternatives:** a shell script per OS; Go/Rust single binary; `argparse`.
- **Why:** `psutil` and `questionary` only exist in Python, so the language was fixed by
  the problem rather than chosen freely. Click over `argparse` for the eager-callback
  option (`--list` needs to run and exit during parsing), `IntRange` validation, and
  `click.style`/`click.clear` for terminal output without a second dependency.

## 2026-08-02 — questionary + prompt_toolkit for the interactive picker

- **Decision:** `questionary.select` with custom `prompt_toolkit` `KeyBindings` layered
  on top, and a shared `questionary.Style` in `ui.py`.
- **Alternatives:** hand-rolled numbered `input()` prompt; `curses`/`textual` full-screen
  TUI; `inquirer`.
- **Why:** arrow-key selection, inline re-rendering, and `confirm`/`text` prompts come for
  free, and prompt_toolkit's binding layer allows the single-key commands (`q`, `a`, `p`)
  that make the tool feel like a picker rather than a wizard. A full-screen framework
  would be far more code for one list and one confirm dialog.

## 2026-08-03 — psutil for port and process discovery

- **Decision:** `psutil.net_connections(kind="tcp")` filtered to `CONN_LISTEN`, plus
  `psutil.Process` for name/path/owner/CPU.
- **Alternatives:** parse `netstat -ano` (Windows) / `lsof -i` (Unix) output; native
  `ctypes` calls per OS.
- **Why:** one cross-platform API instead of three parsers whose output format differs
  per OS version and locale. It also returns richer process attributes than `netstat`,
  which only gives a PID.

## 2026-08-03 — Plain listing fallback when there is no TTY

- **Decision:** `run()` checks `sys.stdin.isatty() and sys.stdout.isatty()`; if either is
  false it prints the table and exits instead of drawing the picker.
- **Alternatives:** fail with an error; require an explicit `--no-tui` flag.
- **Why:** interactive widgets write ANSI escapes and read raw keystrokes, which corrupts
  piped output and hangs in CI. Falling back to the readable table makes the bare
  `pkport` command safe in a script, and `-l` already existed as the explicit form.

## 2026-08-03 — PyInstaller one-file exe with UPX disabled

- **Decision:** build `pkport.exe` with PyInstaller (`console=True`), `upx=False`.
- **Alternatives:** ship only the wheel; Nuitka; a `conda`/`shiv` archive.
- **Why:** the exe target is Windows users who have no Python at all. UPX packing is
  disabled deliberately — compressed binaries trigger far more antivirus heuristic false
  positives, which is fatal for a tool whose job is to terminate processes.

## 2026-08-03 — uv + uv_build, with a tag-driven release workflow

- **Decision:** `uv` for dependency management and `uv_build` as the backend;
  `.github/workflows/release.yml` triggers on `v*` tags, verifies the tag matches
  `pyproject.toml`, then publishes a wheel, an sdist, and the Windows `.exe`.
- **Alternatives:** Poetry/Hatchling; manual `twine upload`; publishing to PyPI.
- **Why:** `uv sync` / `uv tool install` keeps the dev and install paths identical to
  what the README documents. Gating the release on tag == pyproject version prevents the
  classic "released 0.2.0 that reports itself as 0.1.0" drift, and building artifacts only
  on tags keeps CI minutes off ordinary pushes.

## 2026-08-07 — System-process identification: name list plus a Windows-only low-PID rule

- **Decision:** a process is system-level if its name is in `SYSTEM_PROCESS_NAMES` **or**
  (on Windows only) its PID is below `SYSTEM_PID_THRESHOLD = 5`.
- **Alternatives:** name list alone; low-PID rule on every platform; a curated allowlist
  of "killable" processes.
- **Why:** on Windows, PIDs below 5 are kernel processes ("System" is PID 4) and this holds
  regardless of the process name, which catches anything not in the list. On Unix the same
  rule would be wrong — a container's PID 1 is an ordinary application — so it is gated on
  `sys.platform == "win32"`. A killable allowlist was rejected as unusable: dev servers can
  be any interpreter or runtime.

## 2026-08-07 — Revalidate process identity at kill time, failing closed

- **Decision:** `kill_row()` re-reads each live `psutil.Process` and calls
  `is_protected_process()` immediately before `terminate()`. If the live name cannot be
  read (`AccessDenied`/`NoSuchProcess`), treat the process as protected.
- **Alternatives:** trust the scan-time row; refuse only when the scan-time name looked
  system-level.
- **Why:** the picker holds rows in memory while the user decides, so a PID can be
  recycled by a kernel process in between — terminating it would be catastrophic. Failing
  closed means the worst case is a refusal the user can retry, rather than an
  unrecoverable mistake.

## 2026-11-28 — One `COLUMNS` spec drives both the header and every row

- **Decision:** `COLUMNS = ((header, width, align), ...)` plus `PATH_COLUMN`, with
  `format_header()` and `format_row()` both rendered through the same padding helper.
- **Alternatives:** keep the two hardcoded header strings that `list_plain()` had and add
  a third for the TUI; compute widths dynamically per call.
- **Why:** the header had already started drifting — the TUI had none, `list_plain()` had
  two different f-strings, and the `p` toggle changed the row layout without touching
  either. A single spec makes adding a column an entry in `COLUMNS` plus a matching value
  in `_cells()`, and makes header/row misalignment structurally impossible. Fixed widths
  over dynamic ones to keep the output predictable and the `p` toggle cheap; long names
  push their own row out of alignment, which matches the behaviour the tool already had.

## 2026-11-28 — `CPU` is sampled on every scan, accepting the cost

- **Decision:** always show a CPU column. Prime `cpu_percent()` for every PID, sleep
  `CPU_SAMPLE_INTERVAL` (0.1s), read again, and sum per row.
- **Alternatives:** a lazy column behind a key (like `p` for paths); reuse the previous
  sample on refresh; sample only on first scan.
- **Why:** a column that is sometimes `0.0` because nobody pressed a key is worse than a
  slower scan, and a stale-on-refresh column would show silent nonsense exactly when the
  user is looking for a runaway process. The two `cpu_times()` reads dominate the real
  cost (~10ms per process on a machine where EDR hooks `OpenProcess`), so a 34-process
  scan costs ~0.7s against ~0.05s without the column — accepted, with the lazy toggle
  recorded here as the fallback if it becomes annoying in practice.

## 2026-11-28 — `?` is the universal "could not read" marker

- **Decision:** any attribute the OS refuses to report renders as `?`, in its own column,
  while the row itself survives. `0.0%` therefore means "measured, idle" and never
  "unknown".
- **Alternatives:** drop rows with unreadable data; blank the cell; use `-` or `N/A`.
- **Why:** protected processes are exactly the ones a user needs to identify, so dropping
  them hides the answer. A single marker keeps the convention learnable, and reserving
  `?` for "unknown" is what lets `0.0%` carry real meaning.

## 2026-11-29 — Live CPU in the picker: background thread, CPU-only refresh, order frozen

- **Decision:** while the picker is open, a daemon thread re-samples CPU every
  `CPU_REFRESH_INTERVAL` (2s) and calls `app.invalidate()`. The refresh is CPU-only and
  rewrites titles in place; rows are never added, removed, or re-sorted. A `ProcCache`
  keeps one `psutil.Process` per PID alive across scans.
- **Alternatives:** a `--watch` display-only loop (no interaction); a full
  `prompt_toolkit` Application of our own (sortable columns, sparklines); re-running the
  full scan each tick; prompt_toolkit's `create_background_task()`.
- **Why:** reusing the `Process` object is what makes live sampling viable at all —
  `cpu_percent()` reports the delta since its own previous call, so a reused object
  measures the real elapsed interval while a fresh one reports `0.0` until re-primed.
  It also fixes the jitter of a 100ms slice: the displayed number becomes an average
  over the refresh interval, which is what `top` shows. CPU-only because the static
  `name`/`username`/`exe` reads are pure waste on a tick. Order frozen because a
  CPU-sorted list moves rows under the cursor, and `Enter` killing a different process
  than the one on screen is the worst failure this tool could have.
  `create_background_task()` was rejected on evidence: its source requires a running
  loop and its docstring says it is not threadsafe, while `invalidate()` is documented
  as the thread-safe repaint trigger. 2s rather than 1s because a tick measured
  100-300ms for ~30 processes on Windows with EDR active (~10-30% of a core), which
  also supersedes the pessimistic "~0.7s per scan" figure recorded above — a cold scan
  measures 275-291ms today, and the earlier number was taken under heavier load.

## 2026-12-01 — Grouped view pivots the rows instead of rescanning, and groups by pid set

- **Decision:** add `ProcessRow` plus a pure `group_by_process(rows)` pivot, rendered by
  the same `_cells()`/`_format_cells()` machinery from a `GROUPED_COLUMNS` variant, toggled
  with `g` in the picker. The flat port-sorted view stays the default and the plain table
  is untouched.
- **Alternatives:** key `collect_listening_ports()` by pid so grouping happens during the
  scan; replace the flat view outright; sort grouped rows by CPU; group by a single pid.
- **Why:** a pivot keeps one scan as the source of truth, so `g` is instant and cannot
  disagree with the rows the user was already looking at — and `kill_row()`, the guardrail,
  and the CPU tick all work unchanged because both row types expose the same `pids`/`names`/
  `cpu` shape. A pid-keyed scan would have meant rewriting collection, the CPU cache, and
  every message for no additional capability. The flat view is kept because people ask
  "who has 3000?" as often as "what is this process doing?". Grouping by the whole pid set
  rather than one pid is forced by the data: `PortRow.cpu` is a sum over its pids, so
  splitting a shared port per process would have to invent a per-process attribution.
  Rows stay sorted by their lowest port, not by CPU, so the pointer never moves under the
  cursor — the same safety rule the live tick follows.

  Superseded detail: this entry first summed the CPU of a group's rows, which reported a
  process holding three ports at three times its real load and made the value drop when the
  live tick recomputed it per pid. A group's rows all describe the same pid set, so they
  carry the same sample — it is taken, not added.

## 2026-12-01 — Multi-select tracks ports, and switching grouping clears the marks

- **Decision:** `space` marks rows and `Enter` returns `list[Row]` (the marked set, or the
  pointed row when nothing is marked). Selection is a `set[int]` of ports, rendered through a
  fixed four-character gutter. `g` clears the selection. A batch containing any system-level
  row is refused entirely, and `kill_rows()` preflights every row's live identity before
  terminating any of them.
- **Alternatives:** a `set` of row objects or of list indices; questionary's `checkbox`
  prompt; selecting only in the flat view; killing the safe subset of a mixed batch.
- **Why:** rows are unhashable dataclasses and their identity changes on every scan, whereas a
  port is stable — so a port-keyed set survives the `p` rescan and any re-render without
  remapping. It also reuses `row_ports()`, the same accessor the renderer and the kill path
  already need, instead of introducing a second notion of row identity. `checkbox` was
  rejected because it has different navigation and cannot show the per-row "cannot resolve
  pid" reason the picker relies on. `g` clears the marks because regrouping changes what a
  row covers: one flat row is a port, one grouped row is several, so keeping the marks would
  silently change what a later `Enter` kills. A mixed batch is refused whole for the same
  reason the guardrail exists — a partial kill the user did not ask for is worse than a
  refusal they can act on. Enter returning a list rather than a union keeps one contract at
  the call site; a one-element list reuses the single-row wording so the common path reads
  unchanged.

  Superseded detail: the refusal was first enforced only on the scan-time names the UI had
  rendered. Because rows are killed sequentially with a wait between them, a row whose pid
  had been recycled into a system process was still caught — but only after the earlier rows
  were already dead, which is the partial kill the refusal exists to prevent. `kill_rows()`
  now checks each row's live identity first, so the batch either goes through or does not.

## 2026-12-02 — The picker refreshes itself, and pauses while rows are marked

- **Decision:** a daemon thread re-reads the scan every `REFRESH_INTERVAL` (2s) and repaints:
  a full rescan when nothing is marked, the cheap CPU-only pass once anything is. `r` forces
  the full refresh on demand. The loader is `rescan(show_paths)`, so a refresh only pays for
  executable paths when that column is on, and a refresh prunes marks whose port stopped
  listening.
- **Alternatives:** manual `r` only (the first version of this change); auto-refresh of
  values only, with new/vanished ports still needing `r`; dropping marks on every refresh
  instead of intersecting them; holding the lock across the scan so the check and the install
  cannot interleave.
- **Why:** I first shipped manual-only, arguing a 2s poll would burn ~15% of a core for a
  list nobody may be watching. That was wrong on the numbers: the CPU tick was *already*
  paying 100-300ms every 2s, and the expensive part of a scan is the `cpu_times()` pass that
  tick performs anyway — the full rescan measured 130-325ms, so the marginal cost is the
  ~12ms of `name`/`username` reads. A stale list is also a worse default than a live one;
  task managers refresh themselves and nobody asks them to. Refreshing values only was
  rejected because it gives the worst of both: the numbers move, so the list *looks* live,
  but the thing you actually care about — a port appearing or dying — still needs a keypress.
  The timer pauses on a non-empty selection because that is the one moment row churn can
  hurt: marks would be pruned out from under the user and the row under the pointer could
  change. Pruning rather than clearing keeps marks that still refer to something.
  Superseded detail: the first version checked for marks *before* scanning and installed the
  result unconditionally, and it keyed marks by port alone. Both were wrong under a 2s timer:
  a mark made during a scan was overwritten by that scan, and a port that died and was rebound
  kept its mark, so `Enter` could act on a process nobody marked. The scan now runs outside the
  lock and the install is re-validated once the lock is held, and a mark records the pid set it
  was made against — a rebind no longer matches. The lock is not held across the scan because a
  few hundred milliseconds of blocked keypresses is a worse trade than a discarded scan.

  Superseded detail: the tick first wrapped its body in `except Exception: continue`, which
  Codacy flagged as *Try, Except, Continue* — and it was the wrong shape regardless, since an
  unbounded swallow hides a persistent fault behind a list that merely looks stale. Failures
  are now counted in `_record_refresh_failure()`: three consecutive failures stop the timer and
  flag the header, `r` still refreshes by hand, and no `continue` sits inside a `try`.

## 2026-12-05 — The published artifacts are built from a locked set and a pinned backend

The security audit of v0.5.0 found that the one build input with no lock entry was the build
backend itself. `[build-system].requires` asked for `uv_build>=0.11.28,<0.12.0`, a range, and
`uv.lock` held no entry for it at all — so `uv build` resolved and executed a backend fetched
from PyPI at release time, inside a job holding `contents: write`, and its output is the wheel
people install. A range there is not a reproducibility nicety: it means the code that assembles
the artifact can change without a commit to this repository.

The backend is now pinned exactly (`uv_build==0.11.33`) and listed in the locked `dev` group,
so it appears in `uv.lock` with an sdist and per-wheel `sha256` like any other dependency, and
`uv build --no-build-isolation` uses that one instead of fetching another. Pinning alone would
have been half the fix: the pin says what to fetch, the lock entry plus `--no-build-isolation`
is what makes the build use what was reviewed.

Alongside it, every `uv sync` in both workflows now passes `--locked`. `uv build` and
`uv sync` re-resolve by default, and in the release jobs that turns an out-of-date lock into a
silent change of inputs rather than a failed build. A release should not be able to succeed
while the lock disagrees with the code that shipped it.

Worth recording because it was nearly missed: `uv.lock` had gone *backwards*, from
`revision = 5` at the prior audit's ref (`81421f0`) to `revision = 3` from v0.4.0 onward. A
plain `uv lock` is a no-op at `revision = 3` — the installed uv preserves it when nothing else
changes — so re-locking would not have revealed it. Adding the `uv_build` entry forced a
rewrite and the revision went to 5 on its own. The lesson is general: a lock that reads
consistently can still have been written by the wrong tool, and the way to notice is to compare
it against a ref, not to re-run the resolver.

Review refinement: pinning the backend and passing `--no-build-isolation` to `uv build` was
not enough on its own. `uv sync` also builds the root project, and it does so through that
same build isolation — so the very sync that installed the pinned backend was itself resolving
it from `[build-system].requires`, outside `uv.lock`. Each job now syncs twice: once with
`--no-install-project` to install the locked set while building nothing, then again with
`--no-build-isolation` to build the project against the backend `uv.lock` hash-pins. Verified
from a clean project environment: both steps succeed and the wheel and sdist come out of the
locked backend.

What this does not fix: which uv release the SHA-pinned `setup-uv` action provisions is not
visible in this repository, so the interaction between `--locked` and the release runner's uv
version remains an owner-observed question. `--locked` is what makes that question fail loudly
instead of silently.

## 2026-12-05 — A container's name annotates the row, and Docker is asked only when it can help

A container publishes its port through a proxy process — `com.docker.backend` on macOS and
Windows, `docker-proxy` on Linux — so psutil reports the proxy and the row says nothing about
what is actually listening. The container name is the useful answer and it exists only outside
psutil, in Docker's own state.

Three choices worth recording.

The name annotates the process cell instead of getting a column. A `CONTAINER` column would
widen every row for everyone, including the majority of runs with no container involved, and it
would add a sixth entry to a column spec that every render function reads. `node (myapp)` in the
cell already answers "which process", which is where the operator is looking anyway.

Docker is asked only when a listener's name matches a known proxy. That gate is the issue's
"no latency penalty when the signal is absent" constraint, and it is why annotation is a
separate step after the scan rather than part of it: when Docker is not involved the whole step
is one set intersection per row. It also runs outside `ProcCache.lock`, because a subprocess
held under that lock would block the picker's CPU tick for the query's duration.

Both the result and the failure are cached for ten seconds. `docker ps` measured ~212 ms cold
here and the picker rescans every two seconds, so without a cache a stopped daemon would be
re-launched on every tick. Caching the empty answer is the point: "no daemon" will not change
within ten seconds, and retrying it is pure cost.

Every failure mode — no CLI, no daemon, no permission, the two-second timeout — collapses to an
empty mapping and the scan carries on. A dev-server tool that refuses to list ports because a
container runtime is unhappy has the priorities backwards.

## 2026-12-05 — The project filter matches on cwd or exe, is computed lazily, and fails open

On a busy machine most of the list belongs to something else, and "which of these did I start
from here" is the question a developer actually has. The project is the git root at or above
the working directory; outside a repository the working directory is the project, so the filter
still means something in a plain folder.

Two signals, not one. `cwd()` is what actually identifies a server started from the project,
but Windows refuses it for most processes and some processes simply have none — so the
executable path is checked too, which is what catches an interpreter living inside the project
(`.venv/bin/python`, `node_modules/.bin/vite`). A row matches when either signal does. That
ordering matters for the issue's acceptance criterion: an unresolvable cwd must never hide a
row that would match on its executable.

Computed lazily, per row, rather than during the scan. `exe()` is the expensive read — it is
the whole reason the `PATH` column is opt-in behind `p` — and the filter is off by default, so
paying for it on every scan would slow the common case for a feature nobody asked for.
`in_project()` fills the flag on first ask and caches it on the row, so repeated renders do not
re-read. `any()` also short-circuits, so a row whose first pid matches costs one read.

Fails open. If nothing matches, every row is shown and the header says so. A filter the user
cannot see, returning an empty list over a machine that plainly has listeners, is the trap the
issue named. Both views — the picker and `pkport -l` — mark the narrowing header with
`[project]`, and say "no process belongs to this project, showing all" when it gave up. The
plain listing is the scriptable path, so it cannot be the one that stays silent about having
filtered.

One implementation note worth keeping: the header is now written *after* the choice list is
built. `view()` is what recomputes the fallback flag, and building the header first made it
report the previous render's state — a one-render lag that a test caught rather than a user.

## 2026-12-05 — `/` opens a typing mode, because a search filter would eat the keymap

Issue #25 wanted type-to-filter, and its feasibility spike found that questionary's own
`use_search_filter=True` is the cheap path. It is also the wrong one here. That flag binds
every printable character, and pkport's picker runs on single-key commands — `a`, `p`, `q`,
`g`, `f`, `r` and `space`. A filter that binds them means `p` can never be typed to search for
`postgres`, and `q` quits the tool the moment you start typing a name with a q in it. The
spike's suggested escape hatch, moving the commands to modifiers, trades one problem for a
worse one: `Ctrl+Q` is XON flow control in some terminals, and a tool whose whole appeal is one
keystroke should not need chords.

So `/` opens an explicit typing mode, the way less, vim and mutt do. It costs one keystroke and
buys three things: every command keeps working, the mode is discoverable in the hint line, and
the match predicate belongs to pkport instead of to questionary.

The command bindings carry `filter=idle` and the typing bindings carry `filter=typing`, both
derived from one `state["filtering"]` flag. While typing, a single `Keys.Any` binding appends
printable characters; questionary's own catch-all (which exists to swallow stray typing) is
registered earlier and loses to it. `use_jk_keys` had to be turned off: `j` and `k` are bound
to cursor movement by default and would otherwise steal two letters out of every query.

**Matching is scoped to fields — port, process names, users, container names — not to the
rendered row.** The spike measured why: a query of `30` matched 2 of 44 rows because the PID
and CPU digits supply the characters. Searching the line you can see is intuitive and useless.

**`Enter` commits the query; it does not kill.** Two Enters to kill a filtered row is one
keystroke more than the alternative, and the alternative kills whatever the half-typed query
happens to leave under the pointer. A key that changes meaning based on an invisible mode is
how people kill the wrong server.

**A query that matches nothing shows every row, with `(no match)` in the header.** Same
fail-open rule as the project filter, and one practical reason on top: questionary cannot place
the pointer on a list whose every choice is disabled, which is the `AttributeError` behind the
empty-picker crash fixed in 0.5.0.

The spike also concluded that overriding `InquirerControl.filtered_choices` was the only
extension point. It isn't needed: `build_choices()` already rebuilds the list on every `g` and
`p` toggle, so filtering is one more predicate inside `view()`. No third-party internals are
patched, nothing has to be restored in a `finally`, and there is nothing to fail loudly later.

**Superseded detail: the query first rendered inside the header row, which was wrong.** It was
appended to the header `Separator` — technically a row — so on a 40-line table the one line
telling you a search was active was buried in the table it was filtering. First feedback after
a real run: "i am not realizing whether the search is active or not … put the searching section
way top before the rows even start". The query now lives in its own bordered `Frame` titled
`filter`, inserted at index 1 of questionary's root `HSplit` — between the question prompt and
the choice list. Three things are worth knowing:

- questionary renders its own search line *below* the list, from `get_search_string_tokens()`,
  and only while its internal `search_filter` is set. pkport never sets it (it filters in
  `view()`), so that window stays hidden and the slot above the rows is free.
- The frame must be inserted as `to_container(search_box)`, not as the `Frame` object: the
  layout tree calls `reset()` and `write_to_screen()` on whatever it holds, and a raw `Frame`
  raises `AttributeError: 'Frame' object has no attribute 'reset'` on the first render.
- Border and title colours come from the `frame`, `frame.border` and `frame.label` classes in
  `ui.STYLE`, with `searchbox`, `searchbox-active`, `searchbox-idle` and `searchbox-miss` for
  the contents. A bordered box is what makes the mode legible; colour alone was not enough.

## 2026-12-13 — JSON is built from the row model, and a set is never null

`--json` exists because the only machine-readable output was a fixed-width table, so scripts
parsed column positions — and those move whenever a column is added, as the `USER`/`CPU` work
demonstrated. The payload is generated from `PortRow`, never by parsing `format_row()`: column
order, padding and the `⚠` marker are presentation, and any of them leaking into the schema
would couple a consumer to a layout decision.

Three shape choices worth recording, two of which differ from the issue's wording:

- **A set renders as a sorted list and stays empty when nothing was read — it is not null.**
  The issue said unreadable values stay `null`. For `cpu` that is exactly right and that is what
  happens. For `pids`/`names`/`users`/`paths` the underlying value is a set, and an empty list
  already carries the distinction the issue was after: a process genuinely named `?` renders as
  `["?"]` while a denied name renders as `[]`. Null would make "we read nothing" and "there is
  nothing to read" the same value, which is the ambiguity the change exists to remove.
- **`cpu` is the only nullable field.** A denied read and a genuine `0.0` are different facts,
  and the old table collapsed both into `?` and `0.0%`.
- **`--json` implies the listing and suppresses the banner.** A logo above the array is not
  JSON. Any warning that would otherwise sit on stdout — the project filter's fail-open note —
  goes to stderr instead, so `| jq` never sees prose.

`-k` with `--json` is a usage error rather than a silent mix of formats. A kill has no row
array to describe; it reports through its exit code, which 0.5.0 already made meaningful.
Emitting a second object shape for it would have been a schema nobody asked to review.

`--paths` was added rather than assumed: the issue referred to it as an existing flag, but the
CLI had no way to request paths at all — the `p` key was TUI-only. It now feeds both renderers,
and seeds the picker's PATH column so a scripted `pkport --paths` is not a silent no-op.

## 2026-12-13 — Sorting is a view concern, and cpu puts the unknowns last

Rows were always port-ordered because that is how the scan builds them, and the other question a
developer asks — which of these is eating the machine — had no answer short of reading the CPU
column by eye.

Sorting happens in `view()` and `list_plain()` through one `sort_rows()`, not in the scan. That
matters twice over. The picker's rescan returns port-ordered rows every couple of seconds, so a
sort applied at scan time would be undone by the next tick; applied at view time it survives. And
the sort runs *after* `group_by_process()`, so a grouped row orders by its own lowest port
instead of the groups being re-sorted by port behind your back.

`cpu` sorts descending with `None` last. The tempting key — `-(row.cpu or 0.0)` — ranks a denied
read as an idle process, which is exactly the ambiguity the `?` marker exists to prevent. Only
`cpu` has a non-default direction; `port` and `name` ascend.

Every key breaks ties by port ascending. Without it, two processes sitting at the same CPU would
swap places each time the samples were re-read, and the list would look like it was jittering on
its own.

The picker needed no new machinery for the pointer note in the issue. `rerender()` already
remaps the pointed row by port through `_selectable_index(choices, keep)` — the same rule the
refresh work needed — so re-sorting under a live tick keeps the pointer on the process it was on.
A test changes the order between scans and asserts the pick still lands on 8080.

`name` was written as "possibly" in the issue and is included: it is cheap, and scrolling a long
list by process is a real use. Ties fall back to port, as everywhere else.

## 2026-12-13 — `--wait` polls the socket table, and `--kill` had to become a pair

Waiting is the inverse of killing, for the script shape that frees a port before starting
something. `--wait PORT` returns the moment the port stops listening, and `--timeout N` is a
ceiling rather than a duration: it spends N seconds only if the port never frees.

**The poll must not reuse the scan.** `collect_listening_ports()` primes a CPU sample per pid
behind a 100 ms sleep and reads `name`/`username` for every listener, which the issue measured at
~0.6 s an iteration. A wait loop built on it would spend most of its life doing work whose answer
it discards. `_port_is_listening()` reads `psutil.net_connections(kind="tcp")` and filters for
the port — about a millisecond — so the loop can poll every 200 ms and still cost nothing.

**The timeout needed its own exit code.** `0`/`1`/`2` already mean killed / nothing to kill /
blocked, and a timeout is none of those; it is now `3`. That is the whole reason the issue
cross-references the exit-code work: a script has to be able to tell "it freed" from "I gave up"
without parsing prose, and `&&` chains only on `0`.

**`--kill` could not be a boolean.** The issue proposes `--wait PORT --kill`, but this CLI already
spends `--kill PORT` on the kill flow, so a flag of the same name is impossible. The combination
is spelled `--wait P --kill P` instead: give it the same port to free it first, then wait. Any
other pair (`--wait A --kill B`) kills B and then waits on A, and when the two ports are the same
a failed kill exits immediately rather than sitting until the deadline — waiting cannot fix a
holder that is protected or permission-denied.

**The wait is observational, and the docs say so.** Nothing is bound, reserved or held, so
anything can take the port between `--wait` returning and the next command binding it. The
guarantee is only "the port was observably clear at exit". That is still worth having: it is what
`-k && runserver` cannot promise, because killing a process does not free its socket instantly.

Progress is drawn only when stdout is a TTY, so `pkport --wait 3000 && npm start` puts nothing in
the pipe. `--timeout` without `--wait`, and `--wait` with the listing, are usage errors rather
than silent no-ops, matching the `--json` + `-k` precedent.

**macOS refuses the socket table to non-root, and the fallback must not open connections.**
psutil's own `net_connections` says it: "on macOS this will fail with AccessDenied unless the
process is owned by root", and it catches only `NoSuchProcess`, so one root-owned connection
takes the whole call down. That surfaced as nine red tests on the `macos-latest` CI leg — the
only tests that call `net_connections` for real, since every other test mocks it. So
`_port_is_listening()` catches `AccessDenied` and asks the port directly through
`_port_is_free()`.

The first attempt at that fallback used `connect_ex()` and was wrong: a listener with a full
accept backlog refuses or stalls new connections, so "cannot connect" started meaning "nothing
is listening", and a `listen(1)` socket filled its backlog within two polls of a 200 ms loop.
The fallback now tries `bind()`, which opens no connections and answers the question the next
command is about to ask anyway. Its limit: a server bound to a single non-loopback address reads
as free, because the probe binds loopback.

This also implies a latent bug outside `--wait`: `collect_listening_ports()` calls
`psutil.net_connections()` unguarded, so `pkport -l` and the picker should hit the same
`AccessDenied` on an unprivileged macOS host. No CI job exercises that path for real.

## 2026-12-14 — A refused socket table falls back to lsof, and the list says it is partial

The latent bug above is fixed rather than latent, in #47. The guard `_port_is_listening()` got
was never the whole answer for the listing, because there the port is not known: "is 8000
listening" can be asked without the table, "what is listening" cannot.

**Three options, and why lsof won.** Warn and print an empty table: cheap, but "no listeners"
becomes a lie and the tool looks broken on the one platform where it isn't. Warn and exit
non-zero: honest, but it breaks any script that treats `-l` as list-or-fail, and the user is
still left without an answer. Fall back to `lsof -nP -iTCP -sTCP:LISTEN`: returns the
connections that user may see — which is also the set they can kill, since terminating a
root-owned listener wants the same privilege that reading the table wanted. So the partial list
is the actionable one here, not a degraded one.

**Only (port, pid) comes from lsof.** Name, path, user and cpu stay `psutil.Process` reads,
exactly as before, so the two sources cannot disagree about a row's shape and `ProcCache` still
works unchanged. `-F pn` asks for nothing else: the address tail is the port, `-nP` keeps it
numeric, and the command field is deliberately not requested because it is the only one that
could carry bytes no locale decode agrees on.

**The fallback is announced, not silent.** The refusal is a property of the environment, not of
any row, so it is `_LAST_SCAN_PARTIAL` rather than a field on `PortRow`: a warning above the
plain table, a `⚠ partial list` in the picker header beside the existing `⚠ auto-refresh
stopped`, and stderr under `--json` so stdout stays a document — the same split the project
filter's fail-open already uses (`err=as_json`). An empty *and* refused scan also gets its own
sentence, because "No TCP ports are being listened on" is false when the table was never
readable.

**lsof exits 1 when it matched nothing.** That is an answer, so 0 and 1 are parsed and 2+ is
discarded. A timeout, a missing binary or an error status degrades to no rows rather than a
traceback, the same silence the Docker query uses.

**Cost.** lsof walks every process' file table, the slowest thing in a scan, and it now runs on
every refresh tick of a picker that was refused. Accepted: the alternative is no list at all, and
the tick is 2 s. `LSOF_QUERY_TIMEOUT` caps it at 3 s so a wedged lsof cannot hang the picker.

**Not verified on macOS.** Every new test raises `AccessDenied` from a mocked
`net_connections`, so what is proven is pkport's handling, not psutil's actual trigger condition
or lsof's output on that platform. Reproducing on a real Mac remains open on #47.

## 2026-12-16 — Every action is pinned by commit SHA, including the one that was not

The v0.6.0 audit found the last floating reference in either workflow: `actions/checkout@v4`,
at four sites (`release.yml:15`, `:32`, `:64`, `test.yml:18`). Its siblings were already pinned
by 40-character SHA — `astral-sh/setup-uv` and `softprops/action-gh-release` — so this was an
oversight rather than a policy, and the fix brings the odd one out in line.

Pinned to `11d5960a326750d5838078e36cf38b85af677262`, the commit the `v4` tag resolved to when
the pin was written (v4.4.0). Knowing the release by its version is what made that checkable:
the pipeline behaves exactly as it did before, with the tag no longer able to move under it.

The two jobs that make it matter are `build-package` and `build-exe`, which carry
`permissions: contents: write` and publish the wheel, sdist and `.exe` through
`softprops/action-gh-release`. Code from a moved tag would run there with that token and could
replace the artifacts people install.

What this does not fix, because it is a different reference: the `uv` release the SHA-pinned
`setup-uv` action provisions is still chosen upstream at run time, since there is no `version:`
input and no `[tool.uv] required-version` here (audit finding X-a6f9c62cb0, rated low — upstream
`uv` already runs in those jobs by design). Nor do SHA pins maintain themselves: the version now
lives in a bare SHA, matching the sibling pins, so moving it forward is a manual commit.

## 2026-12-16 — Names are sanitised on the way to the terminal, not on the way in

The v0.6.0 audit confirmed what the v0.5.0 audit had only noted: process names, owners,
executable paths and container names reach the terminal unmodified, and a local process picks
its own name. Escape bytes placed there are executed by the victim's emulator — the table, the
picker rows, the kill-result message and the system-process warning all print the string, and
on `-k PORT` the table is never drawn, so the kill message is the first place the name appears.

One function, `_printable()`, replaces every non-printable character with `?`, and it is
called at the three builders that print a row: `_cells()` (which feeds both the table and the
picker), `system_warning()`, and the names in `kill_row()`'s message.

**At the render boundary, not at ingestion.** Sanitising where the fields enter `PortRow`
would have been one line per field and would have covered any echo site added later — the
property that makes it tempting. It was rejected because it makes the model lossy.
`row_payload()` is built from the model on the principle that real values stay distinguishable
from markers (a process really can be named `?`), and `--json` is not a terminal: `json.dumps`
escapes the bytes, so a consumer that wants the true name can still have it. Presentation
escapes; the data does not.

**One character for one**, rather than stripping. A name that carried an ESC still occupies
the width its column was padded to, so a hostile name cannot pull the columns left of it
inward — and `?` leaves a visible mark that something was there, where stripping would
silently rewrite the name into one that reads as legitimate.

## 2026-12-17 — UDP comes in behind `--protocol`, and a port number is no longer an identity

UDP ports are the ones that feel stuck because there is nothing to inspect: no connection
state, no `CONN_LISTEN`. #30 adds them, opt-in — `--protocol tcp|udp|all`, default `tcp` —
because a merged list gets noisy fast: a browser alone opens dozens of UDP sockets. The
default scan and every default output stay byte-identical to before.

**"Listening" for UDP means having no peer.** psutil reports every UDP socket as `NONE`, so
the `CONN_LISTEN` filter cannot apply. The filter is `raddr` instead: a UDP socket with a
remote address is a client that got an ephemeral local port, not a listener. What is left is
the socket really waiting for datagrams. The same rule is in the lsof fallback, where a
connected UDP socket prints its peer after `->`.

**A port number is not an identity.** tcp/8080 and udp/8080 can be held by two different
processes at once, so a `PortRow` carries its `protocol` and the scan keys rows on
`(protocol, port)` instead of the number alone. That is the collision #30 warned about:
rows merge only when both the number and the protocol match. `group_by_process()` keys on
`(pid set, protocol)` for the same reason — a grouped row lists port numbers, and one number
over two protocols is two sinks. `sort_rows()` breaks a port tie by protocol, tcp first, so
the order is deterministic.

**Where the protocol is shown.** Only when the scan covers both: with `--protocol all` the
table gains a `PROTO` column and `--json` gains a `protocol` field. With `--protocol udp`
every row is UDP by construction, so the columns stay exactly the TCP ones and the payload
keeps its documented shape; the banner says "Listening UDP ports". That keeps the default
TCP-only listing, and the JSON schema that pins it, untouched.

**Acting on a port takes one protocol.** `--kill PORT` and `--wait PORT` resolve one row, so
`--protocol all` is a usage error there — with two protocols on one number, which process to
terminate is not a guess pkport should make. `--protocol tcp` (the default) and `--protocol
udp` both work for kill and wait; the wait poll and its bind-probe fallback follow the
protocol too, since a UDP listener holds a datagram socket a stream bind would not see.

**Smaller pieces.** The macOS lsof fallback runs once per protocol for `all`, because
`-sTCP:LISTEN` has no UDP meaning. Docker annotation is skipped on UDP rows: `docker ps` maps
published TCP ports, and a UDP row on the same number is someone else. The `/` query also
matches the protocol, so `udp` narrows an `all` listing.

The kill flow keeps the same exit codes and reuses `kill_row()` unchanged, since a PID is a
PID and a scan just finds them by a different socket type.

## 2026-12-17 — The user's own protection list is a config file, and its refusal says why

The system guard is a hardcoded name list plus the Windows low-PID rule; it cannot express
"never kill my database". #31 adds one optional file — `$XDG_CONFIG_HOME/pkport/config.toml`,
else `~/.config/pkport/config.toml` — with `protect_ports` and `protect_processes`, parsed by
stdlib `tomllib`, read once per process into a `UserProtection` because the picker checks every
render. Absent protects nothing; malformed warns once on stderr and protects nothing either,
so the file can never break the tool. The whole file is ignored on a type error rather than
half-applied — a config that cannot be understood should not silently protect a subset.

**Matching, and the message.** A row matches by port number or by case-insensitive process
name (same shape as `SYSTEM_PROCESS_NAMES`). The refusal is the system refusal — same `⚠`
marker, same fail-closed revalidation on the live process, same exit code 2, and `-y` was
never a bypass — but the words are not: a config-protected row gets its own line naming the
rule that matched, the entry itself, and the file to edit to lift it. Reusing "may crash or
destabilize the operating system" for a process the user deliberately protected would be a
lie. `protection_warnings()` returns both lines when a row is protected by both rules.

**Separate counts.** `KillResult` gains `user_refused` beside `refused`: the system count
reports "system-level process(es) not killed" and must not swallow the config ones, so the
two messages stay truthful in the mixed case too. The batch preflight (`_blocked_rows`) checks
both rules on the live process, like the system one.

**Live re-check.** `is_user_protected(row, proc)` re-reads the live name instead of trusting
the scan-time one, and an unreadable name counts as protected when a name rule exists — the
same fail-closed stance as the system check, which also means an unreadable live name is
already refused as system-level before the user rule is consulted.

## 2026-12-26 — ruff and pyright gate the PR, at 100 columns and a pinned rule set

`.github/workflows/test.yml` ran `pytest` and nothing else, so style and type problems were
caught by reviewers — Codacy, CodeRabbit and Qodo found them on nearly every PR. #32 moves
that to a gate: `ruff check`, `ruff format --check` and `pyright` run in a `lint` job before the
test matrix, and `make lint` runs the same three commands locally. Both tools live in the
`dev` dependency group so the locked version is what CI and a contributor run, and nothing is
added to the runtime install.

**Line length 100, written down.** The code was written at about 100 columns; ruff's default
88 would have rewrapped lines that were deliberate. One number is read by both the formatter
and the linter.

**The rule set is explicit.** `select = ["E", "F", "W", "I", "B", "UP"]` — pycodestyle,
pyflakes, warnings, isort, bugbear, pyupgrade — rather than inheriting the installed ruff's
default, which in 0.17 covers far more (BLE, TRY, RET, PLR, S…) and can widen on any upgrade.
Any future rule is one line in the same place, reviewed like any other change.

**Python only.** Ruff 0.17's formatter also rewrites code blocks in Markdown and considers
`uv.lock`; `include = ["*.py"]` keeps the gate about the source, not generated files or docs.

**The initial findings were small enough to fix, not suppress** — the gate starts blocking
rather than advisory: imports sorted (I001), `zip(..., strict=False)` spelled out in
`_format_cells` (B905, keeping the documented truncation), the missing trailing newline
(W292), PEP 695 generics replacing the two `TypeVar`s (UP047), four over-long lines wrapped
(E501), and one `ruff format` pass. `pyright` was already at 0 errors over `src` and `tests`
with `pythonVersion = "3.12"`.

The lint job runs on `ubuntu-latest` alone: linting and type checking a pure-Python tree three
times buys nothing, and the pytest matrix is unchanged. `release.yml` was left as it was —
its test job repeats the pytest gate on the tagged commit and does not need the lint one.

## 2026-12-27 — --force escalates to kill() once the terminate grace period has passed

`kill_row()` sent `terminate()` and then reported a survivor as *"still running after
terminate()"*; nothing in the source ever called `kill()`, so a dev server that ignores `SIGTERM`
kept the port bound and the only way out was Task Manager or `kill -9` by hand. #41 adds the
second step behind `--force`.

**Opt-in, because `kill()` cannot be caught.** The process gets no cleanup: no flushed buffers,
no temp-file removal, no child reaping. That is the difference between stopping a dev server and
leaving a half-written file behind, so it is a deliberate second step rather than automatic.
Without the flag the current outcome is pinned by tests: the survivor is counted in
`KillResult.stalled`, reported as still running, and exits `2`.

**Both guards run again, on the live process.** An extra 2 s is enough time for a PID to be
recycled, and `is_protected_process()` fails closed on unreadable identity, so the system rule
and `is_user_protected()` are both re-checked immediately before `kill()` — the same pair that
runs before `terminate()`. A process the second check refuses is counted in `refused` /
`user_refused`, stays in the "still running after escalation" tally rather than being dropped,
and is never sent `kill()`. `--force` is not a way around the guard: a protected row is refused
at the first check and never reaches an escalation attempt at all.

**`escalated` on `KillResult`, and in the message.** Escalated kills are pids that really died,
so they land in `killed`: `exit_code` stays `EXIT_OK` and `color` stays green without either rule
learning about escalation. `escalated` counts the subset so the message can say how many died
only after the second step — `Killed PID 123 (node) on port 8080; 1 process(es) killed after
escalation` — and `kill_rows()` sums it into the batch message, so a marked batch escalates
exactly like a single row. The picker, `-k` and `--wait --kill` all carry the flag through.

**`--force` with nothing to kill is a usage error.** A flag that silently does nothing is worse
than a refusal: `--timeout` without `--wait` already raises, so `--force` against `--list`,
`--json` or a bare `--wait` does the same.

**Not fixed here.** `kill_row()` still does not compare `create_time` between scan and kill, so
an ordinary process that recycles the PID is terminated even with `--force`. Escalation widens
the window on that known, separately-tracked gap rather than closing it.
