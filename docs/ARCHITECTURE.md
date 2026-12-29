# Architecture — pkport

## Shape

A single-file core plus a styling module. There is no service, no storage, no async
runtime: every run scans, renders, optionally kills, and exits.

```
src/pkport/
├── __init__.py      # package docstring only
├── main.py          # everything: CLI, scan, model, rendering, kill logic, TUI flow
└── ui.py            # ASCII banner, TUI hint text, questionary style, banner printing
```

| File | Responsibility |
|---|---|
| `src/pkport/main.py` | Click command and options; `PortRow` model; `collect_listening_ports()` scan over `_listening_sockets()` (socket table, or `lsof` when it is refused); `scan_ports()` + `annotate_containers()` container annotation; `project_root()` / `in_project()` project filter; `_matches_query()` typed filter; `sort_rows()` ordering; `wait_for_port()` / `_port_is_listening()` polling; `row_payload()` JSON payload; `COLUMNS` spec + `format_header()` / `format_row()`; `select_row()` picker; `kill_row()` termination and the `--force` escalation; `is_system_process()` / `is_protected_process()` guard; `interactive_tui()`, `list_plain()`, `kill_port_flow()` entry flows |
| `src/pkport/ui.py` | `LOGO` banner, `HINT` key help, `STYLE` questionary theme, `print_banner()`, `print_cancelled()` |
| `tests/test_main.py` | Unit + CLI + headless-TUI tests; `psutil` is always mocked |
| `pkport.spec` | PyInstaller one-file build (`upx=False`) |
| `.github/workflows/` | `test.yml` (3-OS pytest matrix), `release.yml` (tag → wheel + `.exe`) |

## Entry points

`main()` is the only Click command; the three user-facing modes branch inside it. Because
`--list` is an eager option it is acted on during parsing, so it wins if `-l` and `-k` are
both passed.

```mermaid
flowchart TD
    start([pkport]) --> islist{"-l / --list ?"}
    islist -->|yes| banner1["print_banner() + list_plain()"]
    islist -->|no| iskill{"-k PORT ?"}
    iskill -->|yes| killflow["kill_port_flow(port, assume_yes)"]
    iskill -->|no| istty{"stdin and stdout are TTYs?"}
    istty -->|yes| tui["interactive_tui(subtitle)"]
    istty -->|no| banner2["print_banner() + list_plain()"]
    banner1 --> donelist(["ctx.exit()"])
```

`--list` uses `is_eager=True` + `callback` with `expose_value=False`, so it runs before
the rest of parsing and never appears in `ctx.params`. `kill` is a `click.IntRange(1,
65535)`, and `kill is not None` (not truthiness) distinguishes "no `-k`" from a provided
port.

## Data flow

One scan feeds both the picker and the table; the kill stage is reached only after a row is
chosen and the guardrail has cleared it. A scan also annotates container-published ports, but
only asks Docker when a listener actually looks like a container proxy — the lookup is optional
and can never fail the scan.

```mermaid
flowchart TD
    conns["psutil.net_connections(kind=protocol)"] --> denied{"AccessDenied?"}
    denied -->|no| listen["keep CONN_LISTEN (tcp), or no peer address (udp)"]
    denied -->|yes| lsof["lsof -iTCP -sTCP:LISTEN / -iUDP -F pn, and flag the scan partial"]
    lsof --> listen
    listen --> group["group by (protocol, port) into PortRow"]
    group --> procs["one psutil.Process per PID, from a ProcCache kept across scans"]
    procs --> cpu["CPU pass: prime unseen PIDs, sleep only if any were primed, then sample"]
    cpu --> agg["row.cpu = sum of readable samples, else None"]
    agg --> docker{"any row held by a container proxy?"}
    docker -->|no| render["COLUMNS spec then format_header() / format_row()"]
    docker -->|yes| containers["docker ps -> port : container name, cached for a few ticks"]
    containers --> render
    render --> tuichoice["TUI choice titles"]
    render --> plaintable["plain table for -l"]
    tuichoice --> pick["row picked from the list"]
    plaintable --> resolve["resolve_port(rows, port)"]
    pick --> guard{"is_system_process(row)?"}
    resolve --> guard
    guard -->|yes| refuse["system_warning() and refuse"]
    guard -->|no| yesflag{"-y passed? (CLI only)"}
    yesflag -->|yes| kill["kill_row(row)"]
    yesflag -->|no| hasterm{"TTY?"}
    hasterm -->|no| needterm["warn: confirmation needs a terminal, use -y"]
    hasterm -->|yes| confirm{"confirm_kill()?"}
    confirm -->|declined| cancelled["print_cancelled() (CLI) or loop back (TUI)"]
    confirm -->|accepted| kill
    kill --> revalidate["is_protected_process() per PID, catches a recycled system PID"]
    revalidate --> terminate["terminate() then wait_procs(timeout=2)"]
    terminate --> escalate{"--force and still alive?"}
    escalate -->|"no"| msg
    escalate -->|"yes"| recheck["re-check both guards, then kill() and wait_procs(timeout=2)"]
    recheck --> msg["message: killed / killed after escalation / refused / permission denied / already gone"]
    msg --> loop["TUI only: clear, reprint banner, rescan, loop"]
    refuse --> loop
```

### The kill loop over time

The picker is a loop, not a straight line: a refused kill — a system-level row, or a
declined confirmation — returns to the list and rescans, which is why the screen is cleared
after every outcome. Cancelling with `Ctrl+C` is the exception: `confirm_kill()` returns
`None`, so `print_cancelled()` runs and the TUI exits instead of looping.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant T as interactive_tui
    participant S as select_row (questionary)
    participant P as psutil

    U->>T: pkport
    T->>P: net_connections (or lsof, if refused) + name/exe/username/cpu_percent
    P-->>T: PortRow list
    T->>S: choices = header + rows + hint
    U->>S: Enter on a row
    S-->>T: PortRow
    T->>T: is_system_process(row)?
    alt system-level process
        T-->>U: warning and refusal
        Note over T,S: back to the list, nothing killed
    else ordinary process
        T->>U: confirm_kill()?
        U-->>T: yes
        T->>P: is_protected_process(pid) then terminate()
        P-->>T: gone / still alive / access denied
        T-->>U: result message
    end
    T->>T: clear screen, reprint banner, rescan
```

## PortRow

```python
@dataclass
class PortRow:
    port: int
    protocol: str = "tcp"  # "tcp" or "udp"; a row's identity is (protocol, port)
    pids: set[int]
    names: set[str]
    paths: set[str]        # only populated when the PATH column is requested
    users: set[str]
    cpu: float | None      # summed across pids; None when no sample was readable


@dataclass
class ProcessRow:
    """Every port held by the same set of processes — the grouped view's row."""
    pids: set[int]
    ports: set[int]
    protocol: str = "tcp"
    names: set[str]
    paths: set[str]
    users: set[str]
    cpu: float | None
```

Sets, not scalars, because one port can be listened on by several PIDs (SO_REUSEPORT,
IPv4/IPv6 dual binds, forked workers). Rendering joins them with `, `.

`protocol` is part of the identity for the same reason: tcp/8080 and udp/8080 can be held by
two different processes at once, so a collision is two rows and never one merged row. The
grouped view keys on `(pid set, protocol)` for the same reason — a grouped row lists port
numbers, and one number over two protocols is two sinks. The scan reads TCP only unless
`--protocol` asks for `udp` or `all`; UDP has no listening state, so a socket with a peer
address is a client on an ephemeral port and is dropped, leaving the bound ones.

`ProcessRow` is a *view* over the same scan, not a second scan: `group_by_process()` pivots
a `list[PortRow]` into one row per process, so toggling the grouped view costs nothing.
Rows are grouped by the whole pid **set** rather than a single pid, because a `PortRow`
carries only the summed CPU of its pids — splitting it per process would have to invent an
attribution. Every row in a group therefore carries the *same* per-process CPU, so the
group takes that value rather than adding the rows: summing would report a process holding
three ports at three times its real load. Ports with no resolvable pid group together and
stay unselectable, exactly as they were in the flat view.

## Rendering: one column spec per view

`COLUMNS` is a tuple of `(header, width, align)`; `PATH_COLUMN` is appended when paths
are shown, `PROTO_COLUMN` is inserted after the port column only when the scan covers both
protocols (`--protocol all`), and `GROUPED_COLUMNS` swaps the first column for a wider
`PORTS` cell when the grouped view is on. `format_header()` and `format_row()` both render
through `_format_cells()` against one of those specs, so a header cannot drift from its rows.
Adding a column takes two edits — an entry in the spec and a matching value in `_cells()` —
and because `_format_cells()` zips the cells against the spec, a mismatch truncates the
extra column silently instead of raising. A width of `0` means "as wide as the content"
(used for `PATH`, which is always last).

`format_row()` picks the spec from the row type, so callers never have to say which view
they are rendering. The ports cell is built against its own column width: it drops ports
into a `+N` remainder until the cell fits, so a long list can never push the row out of
line, and the confirmation prompt still names every port.

Current order: `PORT`/`PORTS`, `PROTO` (only for `--protocol all`), `PID`, `PROCESS`,
`USER`, `CPU` (+ `PATH` behind `p`). `CPU` is right-aligned so percentages line up; the
rest are left-aligned.

## The interactive picker

`select_row()` builds a `questionary.select` from the rows, with:

- a **leading `questionary.Separator`** carrying the header. Questionary skips
  `disabled`/separator choices when placing the pointer, so `Enter` still opens on the
  first real row.
- one `Choice` per row; rows without a resolvable PID are `disabled="cannot resolve
  pid"` and unselectable.
- a **trailing `Separator(HINT)`** with the key help.
- custom `KeyBindings` layered on the app: `q` quits, `a` returns the
  `CUSTOM_PORT_REQUEST` sentinel, `p` toggles the path column (rescans with
  `collect_paths=True`), `g` switches between the flat and grouped views, and `ControlM`
  picks the pointed-at row without marking the question answered.

`p`, `g`, `r` and `space` all end in one `rerender()`: it re-renders the whole choice list
from `state["rows"]` and maps the pointer **by port**, not by index, so a port that
disappeared cannot leave the pointer on a different process. `g` and `space` only pivot or
re-mark the rows already in hand, so they never rescan; `p` and `r` go through `refresh()`,
which re-reads the scan and calls `rerender()` only if the result is installable.

`refresh()` asks the caller for a rescan with the columns *currently shown*
(`rescan(show_paths)`), rather than the fixed `collect_paths=True` the `p` toggle used to
hardcode — otherwise pressing `r` with the path column off would pay for paths nobody asked
for. It also prunes the marks to ports that still listen: a mark on a port that stopped
listening would otherwise re-arm silently if that port number came back under a different
process.

### Multi-select

`space` marks the pointed row and `Enter` returns the marked set, or the pointed row alone
when nothing is marked — so single kills behave exactly as before. Each row's title starts
with a fixed four-character gutter (`[x] ` or blanks) and the header carries the blank one,
which is what keeps the columns aligned.

Selection is tracked as a set of **ports**, not rows or row indices. Rows are unhashable and
their identity changes on every scan, while a port is stable and survives both a rescan (`p`)
and a re-render. It also survives regrouping, which is why `g` deliberately clears it:
one flat row covers a single port but one grouped row covers several, so a mark would stop
meaning "this row" the moment the view changed.

A batch that contains a system-level row is refused **whole** rather than killed in part.
That promise needs two checks, not one: `interactive_tui()` refuses on the scan-time names it
rendered, and `kill_rows()` preflights every row's *live* identity before terminating
anything. Without the preflight a row whose pid was recycled, or which stopped reporting a
name, would be caught by `kill_row()`'s own revalidation only after the earlier rows were
already dead — a partial kill caused by a check that was supposed to prevent exactly that.
An already-dead process is not a block (there is nothing to kill); an unreadable one is.

`kill_rows()` otherwise merges the per-row `KillResult`s into one message, and a single-row
batch reuses that row's own wording so nothing reads differently for the common case.

### Live view

While the picker is open, a daemon thread re-reads the scan every `REFRESH_INTERVAL` and
calls `application.invalidate()` — documented as the thread-safe way to trigger a repaint. A
thread rather than prompt_toolkit's `create_background_task()` because that needs a running
event loop, which questionary owns, and is documented as not threadsafe.

With nothing marked it runs the whole scan, so new and vanished ports appear. Once anything is
marked it drops to the CPU-only pass: rows must not move under a deliberate selection, though
the values keep updating. `r` forces the full refresh on demand.

A scan that raises is counted rather than swallowed: after `MAX_REFRESH_FAILURES` (3)
consecutive failures the automatic refresh stops and the header says so — `⚠ auto-refresh
stopped, press r` — because a refresher that retries a broken scan forever, or dies on the
first one, both leave a stale list looking live. `r` keeps working by hand. There is no
`try/except/continue` in the loop: the policy lives in `_record_refresh_failure()`.

The scan runs *outside* the lock — it takes a few hundred milliseconds and would otherwise
block every keypress — so the result is installed only if the decision still holds when the
lock is taken again. A mark made while a scan was running therefore wins: that result is
discarded. Every handler that mutates `state` takes the same `RLock`, and a swap assigns the
choice list rather than mutating it, so a render already in flight keeps iterating the list it
started with.

Two deliberate constraints:

- **CPU only while marked.** The paused tick calls `_sample_cpu()` alone, skipping the
  per-process `name`/`username`/`exe` reads a full scan repeats. With nothing marked the full
  rescan is affordable: the expensive part is the `cpu_times()` pass, which the CPU-only tick
  pays anyway.
- **Stable order.** Rows are always sorted by their lowest port and never by CPU, so a refresh
  cannot reshuffle the list under the pointer. Ports may appear and disappear while nothing is
  marked; the pointer is remapped by port, falling back to the first selectable row only when
  its port is gone.

`ProcCache` is what makes this affordable. `cpu_percent()` returns the delta since *its
own* previous call, so a reused `Process` object measures the real elapsed interval
(2s here), while a freshly built one reports `0.0` until primed again. That also makes
the live number steadier than a single 0.1s slice. Dead PIDs are evicted on each pass;
`AccessDenied` is not death, so the entry is kept and retried on the next tick, and a row
whose process vanished or cannot be read shows `?` rather than a stale percentage.

Because the tick and the `p` rescan run on different threads, `ProcCache` carries one
`RLock` that every cache operation and both sampling paths take — two callers of
`cpu_percent()` on the same object would corrupt each other's baseline, and a rescan
mutating the dicts mid-iteration is a crash.

## Terminal hygiene

Multi-stage flows clear the screen and reprint the banner between stages (`click.clear()`
→ `print_banner()`), so a confirm prompt or a kill message never lingers above the next
listing. Pressing `q`, or declining a confirmation, routes through `print_cancelled()` —
the banner in yellow with "Closed by user". `Ctrl+C` and `Esc` in the custom-port prompt
raise `KeyboardInterrupt` instead, which Click turns into a plain exit.

## Safety model

Two independent layers, because the scan and the kill are separated in time:

1. **At render time** — `is_protected_row(row)` (system rule or the user's config) marks the
   row with ` ⚠` and blocks entry into the kill path.
2. **At kill time** — `is_protected_process(proc)` and `is_user_protected(row, proc)` re-read
   the *live* process and re-check identity before `terminate()`, so a PID recycled **by a
   protected process** cannot be killed. They **fail closed**: if the live name cannot be
   read, the process is treated as protected. Note the limit — the check only recognises
   protected names, so an unrelated ordinary process that reuses the PID is still terminated.
3. **At escalation time** (`--force` only) — the survivors of the grace period are put through
   both rules again immediately before `kill()`, for the same reason: an extra 2 s is time for a
   PID to be recycled. A refusal there does not disappear into the count — the process stays
   listed as still running after escalation beside the refusal, and it is never sent `kill()`.
   Without `--force` no `kill()` is sent at all and a survivor stays a `stalled` count, exit `2`.

System identity is a name list (`SYSTEM_PROCESS_NAMES`, Windows + Unix init/supervisors)
plus a low-PID heuristic that applies **only on Windows** (`SYSTEM_PID_THRESHOLD = 5`),
because on Unix even PID 1 can be an ordinary process in a container.

On top of that, the optional user config (`$XDG_CONFIG_HOME/pkport/config.toml`, else
`~/.config/pkport/config.toml`) adds `protect_ports` and `protect_processes`, read once per
process via `protection()` into a `UserProtection`. A row matches by port number or by
case-insensitive process name; the two rules yield two different messages
(`protection_warnings()` returns both when both apply), and a config refusal is counted in
`KillResult.user_refused` so it is never reported as "system-level". A missing config
protects nothing; a malformed one warns on stderr once and protects nothing either.

## Cross-platform notes

- `psutil.net_connections`, `Process.name/exe/username/cpu_percent` and a `lsof` fallback
  are the only OS-touching calls; everything above them is platform-neutral.
- `AccessDenied` is routine, not exceptional — system processes deny `username()` and
  `exe()`, and refuse `terminate()`. Every read goes through `_safe_attr()`, which
  returns `None` so the caller can fall back to `?`. macOS refuses the socket table itself
  to a non-root user unless every connection is root-owned, so `_listening_sockets()` falls
  back to `lsof` and sets `_LAST_SCAN_PARTIAL`, which the table warning and the picker header
  report. That scan is a **partial** view by construction; `_port_is_listening()` answers the
  narrower question separately by probing the port.
- CPU sampling cost is OS- and machine-dependent: `cpu_times()` is microseconds on a bare
  Linux box and can be ~10ms per process on a Windows machine with EDR hooking
  `OpenProcess`.

## Testing

`pytest`, one module, no OS-specific fixtures. `psutil.net_connections` and
`psutil.Process` are monkeypatched, so the suite exercises the real code paths against
`_FakeProcess` (which can be made to raise `AccessDenied` / `NoSuchProcess` per
attribute). The TUI is tested for real but headlessly: `create_pipe_input()` +
`DummyOutput()` feed actual keystrokes, so header placement, pointer start position, and
the `p` toggle are asserted on the choice objects the app builds. An autouse fixture pins
`CPU_SAMPLE_INTERVAL` to `0` so tests never sleep.

Two static gates run before the suite, locally through `make lint` and in CI's `lint` job:
`ruff check` with the rule set in `pyproject.toml` and `ruff format --check` at 100 columns,
then `pyright` over `src` and `tests` (0 errors). Ruff is configured to look at `*.py` only —
its 0.17 default also formats code blocks in Markdown and checks `uv.lock`, and the gate is
about the source, not generated files or docs.
