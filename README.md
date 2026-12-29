# PKPORT

<p align="center">
  <img src="src/pkport/assets/logo.png" alt="pkport logo" width="180">
</p>

```
██████╗ ██╗  ██╗██████╗  ██████╗ ██████╗ ████████╗
██╔══██╗██║ ██╔╝██╔══██╗██╔═══██╗██╔══██╗╚══██╔══╝
██████╔╝█████╔╝ ██████╔╝██║   ██║██████╔╝   ██║
██╔═══╝ ██╔═██╗ ██╔═══╝ ██║   ██║██╔══██╗   ██║
██║     ██║  ██╗██║     ╚██████╔╝██║  ██║   ██║
╚═╝     ╚═╝  ╚═╝╚═╝      ╚═════╝ ╚═╝  ╚═╝   ╚═╝
```

Discover and kill dev server ports from an interactive terminal picker or directly via CLI flags.

**Website & downloads:** [agniveshtm.github.io/pkport](https://agniveshtm.github.io/pkport/)

## Features

- **Auto-discovery** — scans listening TCP ports (UDP with `--protocol`) and resolves the owning process names.
- **Interactive TUI** — pick a port from a searchable/enhanced menu, confirm, and kill it without leaving the terminal.
- **Plain-text listing** — `pkport -l` prints a clean table of ports, PIDs, process owners, and CPU usage.
- **Live CPU** — while the picker is open the `CPU` column re-reads every couple of seconds, so a process that starts burning a core shows up without relaunching.
- **Grouped view** — press `g` to collapse ports held by the same process into one row, showing that process once instead of once per port, so an editor holding six ports takes one line instead of six.
- **Kill several at once** — `space` marks rows and `Enter` kills the marked set after a single confirmation, instead of one trip through the picker per port.
- **Live list** — the picker rescans and redraws every couple of seconds, so a server that died (or appeared) shows up on its own like a task manager. `r` forces an immediate refresh. While rows are marked the rescan pauses so nothing moves under your selection, but the CPU numbers keep ticking.
- **Type to filter** — press `/` and type: the list narrows as you go, matching ports, process
  names, users and container names. It is a mode, so `p`, `g`, `q` and the rest stay single-key
  commands the rest of the time, and `Enter` while typing commits the search rather than killing.
- **Project scoping** — press `f` in the picker, or pass `--filter-cwd`, to keep only the
  servers started from the current project. The project is the git root above the working
  directory, and a row matches on its working directory or its executable, so an interpreter
  under `.venv`/`node_modules` is caught even when the OS refuses to report where it runs.
  The filter fails open: if nothing matches, everything is shown and the header says so rather
  than leaving an empty list.
- **Container names** — when a port is published by a container, the container's name is shown
  beside the proxy process that owns it, so `com.docker.backend` on 5432 reads as
  `postgres-dev`. Docker is optional: absent or stopped, the output is unchanged and the scan
  pays nothing.
- **Kill by port** — `pkport -k <PORT>` (CLI) or press `a` in the TUI to type a custom port and terminate it.
- **Safe by default** — asks for confirmation before killing, with `-y` to bypass.
- **Protected by you** — an optional config lists ports and process names pkport must never kill, and `-y` does not override it.
- **Escalate on request** — `--force` sends `kill()` to a process that ignores termination, once the grace period has passed and protection has been re-checked; without the flag a survivor is only reported as stalled.
- **Robust error handling** — gracefully handles `AccessDenied` (permission errors) and `NoSuchProcess` (already-gone processes).
- **Non-TTY friendly** — falls back to plain listing when stdin/stdout aren't a terminal (perfect for CI/scripts).
- **Cross-platform** — Linux, macOS, and Windows.

> **Permissions:** Some system processes guard their details (e.g. the owner shown under `USER`, the executable path shown under `p`, and the `CPU` reading) and block termination. In those cases the affected rows show `?` for the blocked column and killing may require elevated **admin / root privileges**, depending on your OS.
>
> On **macOS** the socket table itself is root-only, so an unprivileged run falls back to `lsof` and lists the connections that user may see — which are also the only ones they could kill. That list is partial by definition, and pkport says so: a warning above the table, a `⚠ partial list` marker in the picker header, and a note on stderr under `--json`.

## Architecture

```
pkport/
├── .github/
│   └── workflows/
│       ├── test.yml              # CI: lint + type check, then the pytest matrix (3 OSes)
│       └── release.yml           # CD: sdist/wheel + Windows .exe on v* tags
├── docs/
│   ├── PRD.md                    # What is being built, for whom, and what is out of scope
│   ├── ARCHITECTURE.md           # Modules, data flow, key design choices
│   ├── DECISIONS.md              # Lightweight ADR log
│   ├── timeline.md               # Chronological progress log
│   └── CHANGELOG.md              # Release notes, Keep a Changelog format
├── src/
│   └── pkport/
│       ├── __init__.py
│       ├── main.py               # CLI entry point, port collection, kill logic
│       └── ui.py                 # Banner, TUI styling, shared UI helpers
├── tests/
│   └── test_main.py              # unit + CLI + TUI tests (psutil mocked)
├── .python-version               # Python 3.12
├── Makefile                      # make test → pytest, make lint → ruff + pyright
├── pyproject.toml                # Project metadata + uv_build backend
└── uv.lock                       # Locked dependency graph
```

## Flow

```mermaid
flowchart TD
    cli(["pkport"]) --> banner["Print ASCII banner"]
    banner --> scan["Scan listening ports<br/>(tcp by default)"]
    scan --> picker["Interactive picker<br/>↑/↓ · Enter · p · a"]
    picker --> confirm["Confirm kill (y/n)<br/>→ kills process(es) on port"]
    confirm -->|again| scan
    picker -->|"r / auto-refresh"| scan
    picker -->|q| quit(["Quit"])

    cli -.->|"pkport -l"| list["List ports and exit"]
    cli -.->|"pkport -k PORT [-y]"| one["Kill a specific port and exit"]
```

Non-interactive paths: `pkport -l` lists ports and exits; `pkport -k <PORT> [-y]` kills a specific port.

## Tech Stack

| Category     | Technology                                   |
| ------------ | -------------------------------------------- |
| Language     | Python 3.12                                  |
| CLI          | [Click](https://click.palletsprojects.com/)  |
| Process info | [psutil](https://github.com/giampaolo/psutil) |
| Interactive  | [questionary](https://questionary.readthedocs.io/) / [prompt_toolkit](https://python-prompt-toolkit.readthedocs.io/) |
| Testing      | pytest, ruff, pyright                        |
| Packaging    | uv / uv_build / PyInstaller                  |

## Keybindings & Commands

### TUI Keybindings

| Key      | Action                                    |
| -------- | ----------------------------------------- |
| `↑` / `↓` | Move through the port list              |
| `space`  | Mark the highlighted row for a batch kill  |
| `Enter`  | Kill the marked rows, or the highlighted one |
| `p`      | Toggle the process executable path column |
| `g`      | Group ports by process (and back)         |
| `f`      | Show only rows belonging to this project (and back) |
| `/`      | Filter — type to narrow, `Enter` stops typing, `Esc` clears |
| `r`      | Rescan and redraw now (the list also self-refreshes) |
| `a`      | Kill a custom port (prompts for the number) |
| `q`      | Quit the picker                           |

### CLI Commands

| Command                 | Description                                              |
| ----------------------- | -------------------------------------------------------- |
| `pkport`                | Launch the interactive TUI (or plain list if not a TTY)  |
| `pkport --list` / `-l`  | List listening ports with PID and process name           |
| `pkport --protocol P`   | Socket type to scan: `tcp` (default), `udp`, or `all`    |
| `pkport --filter-cwd`   | Keep only processes whose working directory or executable is in this project |
| `pkport --json`         | Print the listing as JSON (always the non-interactive path) |
| `pkport --sort KEY`     | Order the listing and the picker's initial order: `port` (default), `cpu`, `name` |
| `pkport --wait PORT`    | Block until nothing is listening on PORT, then exit 0 |
| `pkport --timeout N`    | Give up waiting after N seconds; exits `3`           |
| `pkport --paths`        | Include each process's executable path                   |
| `pkport --kill PORT` / `-k PORT` | Kill the process listening on `PORT`          |
| `pkport -y` / `--yes`   | Skip the confirmation prompt (used with `--kill`)        |
| `pkport --force`        | Escalate survivors to `kill()` after the grace period (no cleanup runs) |
| `pkport --version`      | Print the installed version                              |

Example:

```bash
pkport -k 8080 -y     # kill whatever is on port 8080, no questions asked
```

`--kill` reports the outcome through the exit code, so scripts can branch on it:

| Code | Meaning |
| ---- | ------- |
| `0` | A process was terminated |
| `1` | Nothing to kill — not listening, no PID, or already gone |
| `2` | Found but not killed — protected, permission denied, declined, or no terminal for confirmation |
| `3` | `--wait` reached its timeout: the port was still listening |

### Force-killing a stuck process

A dev server that ignores or blocks `SIGTERM` survives the 2 s grace period, so pkport reports it
as still running and exits `2`. Passing `--force` adds a second, deliberate step: the survivors
are sent `kill()` (what `kill -9` does) and waited on again.

```bash
pkport -k 8080 -y --force
```

It is opt-in because `kill()` cannot be caught: the process gets no cleanup — no flushed
buffers, no temp-file removal, no child reaping. Both guards, the system-process rule and your
`config.toml` rules, are re-checked on the live process immediately before that `kill()`, since
an extra 2 s is time for a PID to be recycled, and a refusal there is reported rather than
swallowed. The result message says which processes died after escalation, so a cooperative
process stays distinguishable from a stubborn one. On Windows `terminate()` is already a hard
kill, so there is nothing to escalate there.

### JSON output

`pkport --json` prints the listing as an array of objects, so scripts no longer parse column
positions. It always takes the non-interactive path, and the banner is suppressed so stdout is
nothing but JSON.

```bash
pkport -l --json | jq '.[] | select(.port == 3000)'
pkport -l --json --paths | jq -r '.[] | [.port, .names[0], .paths[0]] | @tsv'
```

```json
[
  {
    "port": 3000,
    "pids": [111],
    "names": ["node"],
    "users": ["agniv"],
    "cpu": 1.5
  }
]
```

| Field | Type | Notes |
| --- | --- | --- |
| `port` | number | the listening port |
| `protocol` | string | `tcp` or `udp`; only with `--protocol all`, omitted otherwise |
| `pids` | number[] | every pid holding the port, sorted |
| `names` | string[] | process names, sorted |
| `users` | string[] | process owners, sorted |
| `cpu` | number or `null` | summed over the row's pids; `null` when it could not be read |
| `paths` | string[] | only with `--paths`, omitted otherwise |

Two rules the shape follows on purpose:

- **A set is a list, never `null`.** Nothing readable is an empty list, which keeps a process
  genuinely named `?` distinguishable from one whose name was denied. Only `cpu` is nullable,
  because "could not read it" and "read it as `0.0`" are different facts.
- **Presentation does not leak.** Column order, padding and the `⚠` marker belong to the table
  renderer; the payload is built from the row model.

`--kill` is not JSON: it reports through its exit code, so `-k` with `--json` is a usage error
rather than a silent mix of formats.

### Ordering

`--sort` orders both the table and the picker's initial order:

| Key | Order |
| --- | --- |
| `port` (default) | ascending, byte-identical to the output before this flag existed |
| `cpu` | descending, with unreadable samples **last** |
| `name` | case-insensitive process name, then port |

Every key breaks ties by port ascending, so a list sorted by CPU does not reshuffle itself
between scans when two processes sit at the same number. An unreadable sample sorts last rather
than as `0.0`, because a denied read is not an idle process.

### Waiting for a port

`--wait PORT` blocks until nothing is listening on that port, then exits `0`. It is the inverse
of killing, for the script shape that has to free a port before starting something:

```bash
pkport --wait 8000 && python manage.py runserver      # start once it clears
pkport --wait 8000 --timeout 30 || echo "still busy"  # give up loudly instead of hanging
```

It is a poll loop, not a reservation: the port is never bound or held, so anything can take it
between `--wait` returning and your server binding. What it does guarantee is that the port was
observably clear at exit time, which is what `-k && runserver` cannot promise -- killing a
process does not free its socket instantly.

`--timeout N` is a ceiling, not a duration: the command returns the moment the port frees, and
only spends N seconds if it never does. Without it the wait has no deadline, so pass one in a
script.

`--kill` is not a boolean here, because it already takes a port. Give it the same port to free it
first, then wait:

```bash
pkport --wait 8000 --kill 8000 -y && python manage.py runserver
```

Progress is drawn only on a terminal, so a pipe captures nothing.

### UDP

UDP has no listening state — every UDP socket is just bound — so `--protocol udp` treats a
socket that has a peer address as a client on an ephemeral port and leaves it out. What is
left is the socket waiting for datagrams: a DNS resolver on 53, mDNS on 5353, a game server.

```bash
pkport -l --protocol udp          # UDP only, same columns as TCP
pkport -l --protocol all          # both, with a PROTO column
```

The default stays `tcp`. A port number is not an identity across protocols: tcp/8080 and
udp/8080 can be two different processes, so with `--protocol all` they render as two rows and
the table gains a `PROTO` column — `--json` gains a `protocol` field for the same reason.
`--kill` and `--wait` act on one port, so they need one protocol: `--protocol all` is a usage
error there.

## Configuration

One optional file — `$XDG_CONFIG_HOME/pkport/config.toml`, or `~/.config/pkport/config.toml`
— lists what pkport must never kill:

```toml
protect_ports = [5432, 3306]
protect_processes = ["postgres", "mysqld", "ollama app.exe"]
```

A protected row is refused everywhere — the picker, `-k`, and `-y` does not override it —
and it carries the same `⚠` marker as a system process. The refusal says why, naming the
rule that matched and how to lift it, instead of reusing the system-process wording:

```
⚠️  Port 5432 is protected by your config (protect_ports lists 5432). Remove the entry from ~/.config/pkport/config.toml to allow killing it.
```

Names match case-insensitively. A row protected by both the system rule and your config
reports both reasons. The file is optional and never breaks the tool: absent, nothing is
protected; malformed, a warning goes to stderr and pkport runs with no protection.

## Benchmark

Run the test suite with `make test` (or `uv run pytest tests/`). `make lint` runs the same two
gates as CI before the tests: `ruff check` + `ruff format --check` at 100 columns, then
`pyright` over `src` and `tests`. Sample output:

```
============================================ test session starts ============================================
platform win32 -- Python 3.12.13, pytest-9.1.1, pluggy-1.6.0
rootdir: D:\Projects\pkport
configfile: pyproject.toml
collected 40 items

tests\test_main.py ........................................                                            [100%]

============================================ 40 passed in 0.98s =============================================
```

## Installation

### Prerequisites

- **Python 3.12+** — the package supports Python >= 3.12.
- **Git** — required for the `git+https://` install commands below.
- One of: [uv](https://docs.astral.sh/uv/), [pipx](https://pipx.pypa.io/), or `pip` (bundled with Python).

### Install via uv tool

The cleanest way — installs globally and registers the `pkport` command:

```bash
uv tool install git+https://github.com/agniveshtm/pkport.git
pkport
```

> **Tip:** For reproducible installs, pin to a specific release tag, e.g. `git+https://github.com/agniveshtm/pkport.git@v0.6.1`.

### Install via pipx

```bash
pipx install git+https://github.com/agniveshtm/pkport.git
pkport
```

> **Tip:** For reproducible installs, pin to a specific release tag, e.g. `git+https://github.com/agniveshtm/pkport.git@v0.6.1`.

### Install via pip

```bash
pip install git+https://github.com/agniveshtm/pkport.git
pkport
```

> **Tip:** For reproducible installs, pin to a specific release tag, e.g. `git+https://github.com/agniveshtm/pkport.git@v0.6.1`.

### Install via Executable (.exe)

Download `pkport.exe` from [Releases](https://github.com/agniveshtm/pkport/releases)

Run `pkport.exe` directly — no Python installation required

### Install via Wheel

Download `pkport-<version>-py3-none-any.whl` from [Releases](https://github.com/agniveshtm/pkport/releases)

Install it (replace `<version>` with the actual version from the release, e.g. `0.6.1`):

```bash
cd Downloads
uv tool install ./pkport-<version>-py3-none-any.whl
```

Run:

```bash
pkport
```

### Install from Source (Development)

```bash
git clone https://github.com/agniveshtm/pkport.git
cd pkport
uv sync
uv run pkport
```

## Updating

pkport is installed as a [uv tool](https://docs.astral.sh/uv/concepts/tools/): uv puts it in its own isolated environment and puts the `pkport` command on your PATH, so it doesn't clash with your other Python packages.

Check your installed version:

```bash
uv tool list
```

Update to the latest version:

```bash
uv tool upgrade pkport
```

`uv tool upgrade` keeps the version constraint you installed with, so if you pinned a tag (or it reports nothing to do) reinstall from the git URL instead:

```bash
uv tool install --force git+https://github.com/agniveshtm/pkport.git
```

Or pin a specific release:

```bash
uv tool install --force git+https://github.com/agniveshtm/pkport.git@v0.6.1
```

Other install methods:

| Installed via | Update with |
| ------------- | ----------- |
| pipx | `pipx upgrade pkport` |
| pip | `pip install --upgrade git+https://github.com/agniveshtm/pkport.git` |
| Executable / wheel | Download the new file from [Releases](https://github.com/agniveshtm/pkport/releases) |

To uninstall: `uv tool uninstall pkport`

## Usage

```bash
# Interactive picker (TTY)
pkport

# List listening ports
pkport -l

# Kill a specific port with confirmation
pkport -k 3000

# Kill a specific port without confirmation
pkport -k 3000 -y
```

Example `pkport -l` output:

```
PORT   PID      PROCESS                  USER                     CPU
3000   456      node                     agniv                   1.5%
8080   123      python                   root                   12.7%
```

The interactive picker shows the same columns as a header above the list, and `p` adds the executable `PATH` column to both the header and the rows.

## Project Links

- [uv](https://docs.astral.sh/uv/) — Python package manager used for sync/build/install
- [Click](https://click.palletsprojects.com/) — CLI framework
- [Python Standard Library](https://docs.python.org/3/library/) — core building blocks
- [questionary](https://questionary.readthedocs.io/) — interactive prompts
- [psutil](https://github.com/giampaolo/psutil) — process/system utilities
- [PyInstaller](https://pyinstaller.org/) — standalone executable builds
- [GitHub Repository](https://github.com/agniveshtm/pkport)
- [Releases](https://github.com/agniveshtm/pkport/releases)

## License

[MIT](LICENSE) © 2026 [agniveshtm](https://github.com/agniveshtm)
