import json
import os
import shutil
import socket

# bandit flags any subprocess import; the one call below has a fixed argv and no shell
import subprocess  # nosec B404
import sys
import threading
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from time import monotonic, sleep
from typing import cast

import click
import psutil
import questionary
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import FormattedTextControl, HSplit, Window
from prompt_toolkit.layout.containers import to_container
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.widgets import Frame
from questionary.prompts.common import InquirerControl

from pkport.ui import HINT, STYLE, print_banner, print_cancelled


@dataclass
class PortRow:
    port: int
    # "tcp" or "udp". A port number alone is not an identity: tcp/8080 and udp/8080 can be
    # held by different processes at the same time, and collapsing them would merge two rows.
    protocol: str = "tcp"
    pids: set[int] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)
    users: set[str] = field(default_factory=set)
    containers: set[str] = field(default_factory=set)  # containers publishing this port
    cpu: float | None = None  # summed over the row's pids; None when it can't be read
    # None until the project predicate is asked for; see in_project()
    project: bool | None = None


@dataclass
class ProcessRow:
    """Every port held by the same set of processes — the grouped view's row."""

    pids: set[int] = field(default_factory=set)
    ports: set[int] = field(default_factory=set)
    protocol: str = "tcp"
    names: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)
    users: set[str] = field(default_factory=set)
    containers: set[str] = field(default_factory=set)
    cpu: float | None = None
    project: bool | None = None


Row = PortRow | ProcessRow


def row_ports(row: Row) -> list[int]:
    return sorted(row.ports) if isinstance(row, ProcessRow) else [row.port]


def ports_label(row: Row) -> str:
    """'Port 8080' or 'Ports 3000, 3001' — shared by the confirm prompt and messages."""
    ports = row_ports(row)
    if len(ports) == 1:
        return f"Port {ports[0]}"
    return f"Ports {', '.join(map(str, ports))}"


def _matches_query(row: Row, query: str) -> bool:
    """Whether a row matches a typed filter.

    Scoped to the fields worth searching — the port, process names, users and container
    names, plus the protocol so `udp` can narrow a mixed listing. The rendered row is
    deliberately not searched: its PID and CPU digits would match almost any short query,
    which is what makes filter-over-the-whole-line useless at 40 rows.
    """
    needle = query.lower()
    fields = [str(port) for port in row_ports(row)]
    fields.append(row.protocol)
    fields.extend(row.names)
    fields.extend(row.users)
    fields.extend(row.containers)
    return any(needle in field.lower() for field in fields)


def row_payload(row: PortRow, show_paths: bool = False, show_protocol: bool = False) -> dict:
    """The machine-readable form of a row.

    Built from the model, never from the table: column order, widths and the ⚠ marker are
    presentation and must not leak into JSON. A set renders as a sorted list and stays empty
    rather than null when nothing could be read, so a process genuinely named `?` is still
    distinguishable from one whose name was denied. Only `cpu` is nullable, because "could not
    read it" and "read it as 0.0" are different facts. `protocol` joins the object only when
    the scan covered both socket types — the same condition as the PROTO column — because a
    TCP-only listing cannot have a collision to disambiguate.
    """
    payload: dict[str, object] = {"port": row.port}
    if show_protocol:
        payload["protocol"] = row.protocol
    payload["pids"] = sorted(row.pids)
    payload["names"] = sorted(row.names)
    payload["users"] = sorted(row.users)
    payload["cpu"] = row.cpu
    if show_paths:
        payload["paths"] = sorted(row.paths)
    return payload


def _search_box_tokens(state: dict) -> StyleAndTextTuples:
    """The contents of the search box, kept out of the TUI so a test can read it."""
    if not state["query"] and not state["filtering"]:
        return [("class:searchbox-idle", "/ type to filter, Enter to stop typing")]
    text = f"/ {state['query']}{'▏' if state['filtering'] else ''}"
    if state["query_missed"]:
        return [("class:searchbox-miss", text), ("class:searchbox-idle", "  no match")]
    style = "class:searchbox-active" if state["filtering"] else "class:searchbox"
    return [(style, text)]


def group_by_process(rows: list[PortRow]) -> list[ProcessRow]:
    """Collapse port rows into one row per process.

    Grouped by the whole pid *set* rather than a single pid: one port can be held
    by several processes, and a PortRow carries only their summed CPU, so splitting
    it per process would have to invent an attribution. Rows with no resolvable pid
    group together and stay unselectable, exactly as they were. The protocol is part of
    the key too: a grouped row lists port numbers, and a number held over both TCP and UDP
    means two different sinks, so those stay two rows.
    """
    groups: dict[tuple[frozenset[int], str], ProcessRow] = {}
    for row in rows:
        key = (frozenset(row.pids), row.protocol)
        group = groups.get(key)
        if group is None:
            group = ProcessRow(pids=set(row.pids), protocol=row.protocol)
            groups[key] = group
        group.ports.add(row.port)
        group.names.update(row.names)
        group.paths.update(row.paths)
        group.users.update(row.users)
        group.containers.update(row.containers)
        if row.cpu is not None:
            # every row in a group came from the same pid set, so they all carry the
            # same total; adding them would multiply it by the number of ports
            group.cpu = row.cpu if group.cpu is None else max(group.cpu, row.cpu)
    return sorted(groups.values(), key=lambda group: (min(group.ports), group.protocol))


# (header, width, alignment). A width of 0 means "as wide as the content".
# The header and every row are rendered from one of these specs so they can't drift.
COLUMNS = (
    ("PORT", 6, "<"),
    ("PID", 8, "<"),
    ("PROCESS", 24, "<"),
    ("USER", 20, "<"),
    ("CPU", 7, ">"),
)

# The grouped view needs a wider first column: one cell lists several ports.
GROUPED_COLUMNS = (
    ("PORTS", 20, "<"),
    ("PID", 8, "<"),
    ("PROCESS", 24, "<"),
    ("USER", 20, "<"),
    ("CPU", 7, ">"),
)

PATH_COLUMN = ("PATH", 0, "<")

# Shown only when the scan covers both protocols, which is the only time a reader has to
# tell two rows with the same port number apart.
PROTO_COLUMN = ("PROTO", 6, "<")

# Gutter for multi-select. Both marks are the same width so the header, which carries
# the blank one, stays aligned with the rows.
SELECTED_MARK = "[x] "
UNSELECTED_MARK = "    "

# cpu_percent() reports 0.0 on its first call for a process, so the value needs a
# priming call followed by this wait before the second, meaningful reading.
CPU_SAMPLE_INTERVAL = 0.1

# How often the open picker re-reads the scan and repaints. A full warm rescan costs
# about the same as the CPU-only pass it replaces (~130-325ms for ~30 processes on
# Windows with EDR active, dominated by cpu_times()), hence 2s rather than tighter.
REFRESH_INTERVAL = 2.0

# Consecutive failures after which the automatic refresh gives up and says so, rather
# than swallowing errors forever and letting the list rot silently.
MAX_REFRESH_FAILURES = 3

# Process exit codes for the CLI, so a script can tell a kill apart from a refusal.
EXIT_OK = 0  # at least one process was terminated
EXIT_NOTHING = 1  # nothing to kill: not listening, no PID, or already gone
EXIT_BLOCKED = 2  # found, but not killed: protected, denied, declined, or no terminal
EXIT_TIMEOUT = 3  # --wait gave up: the port was still listening at the deadline

# How often --wait re-reads the socket table. Cheap enough to poll tightly because it never
# samples CPU or reads process attributes; see _port_is_listening().
WAIT_POLL_INTERVAL = 0.2

_SPINNER = "|/-\\"


class CustomPortRequest:
    """Sentinel: the user pressed 'a' to kill a custom (typed) port."""


CUSTOM_PORT_REQUEST = CustomPortRequest()

# Names of kernel/system-level processes; killing them can crash or destabilize the OS.
SYSTEM_PROCESS_NAMES = {
    # Windows kernel and critical services
    "system",
    "system idle process",
    "secure system",
    "registry",
    "memcompression",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "lsm.exe",
    "svchost.exe",
    "fontdrvhost.exe",
    "spoolsv.exe",
    "sihost.exe",
    "taskhostw.exe",
    # Unix init/supervisors
    "init",
    "systemd",
    "systemd-resolved",
    "launchd",
    "kernel_task",
}

# Windows reserves low PIDs for kernel/system processes (e.g. "System" is PID 4);
# on Unix even PID 1 can be an ordinary process, so names carry that role there.
SYSTEM_PID_THRESHOLD = 5

# The optional user config: `protect_ports` and `protect_processes` say what pkport must never
# kill, the same way the system list does. Absent is the common case and protects nothing; a
# malformed file warns once on stderr and protects nothing either, so it can never break the
# tool. `XDG_CONFIG_HOME` is honoured where it is set.


@dataclass(frozen=True)
class UserProtection:
    """What the user's config refuses to kill. Empty means the config protects nothing."""

    ports: frozenset[int] = frozenset()
    processes: frozenset[str] = frozenset()  # lowercased, like SYSTEM_PROCESS_NAMES


# Read once per process: the picker checks protection on every render, and re-parsing a file
# per row is waste. A test that writes a config resets this to None.
_PROTECTION: UserProtection | None = None


def config_file() -> Path:
    """Where the optional config lives: $XDG_CONFIG_HOME/pkport/config.toml, else ~/.config."""
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "pkport" / "config.toml"


def _config_problem(path: Path, problem: str) -> None:
    """Say the config was ignored; on stderr so a JSON listing on stdout stays a document."""
    click.echo(click.style(f"pkport: ignoring {path}: {problem}", fg="yellow"), err=True)


def _read_protection(path: Path) -> UserProtection:
    """Parse one config file.

    Missing protects nothing silently; malformed protects nothing loudly.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return UserProtection()
    except OSError as error:
        _config_problem(path, f"cannot be read ({error.strerror or error})")
        return UserProtection()
    try:
        table = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        _config_problem(path, f"not valid TOML ({error})")
        return UserProtection()
    ports = table.get("protect_ports", [])
    processes = table.get("protect_processes", [])
    if not isinstance(ports, list) or not all(
        isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
        for port in ports
    ):
        _config_problem(path, "protect_ports must be a list of port numbers between 1 and 65535")
        return UserProtection()
    if not isinstance(processes, list) or not all(
        isinstance(name, str) and name.strip() for name in processes
    ):
        _config_problem(path, "protect_processes must be a list of process names")
        return UserProtection()
    return UserProtection(
        ports=frozenset(ports),
        processes=frozenset(name.strip().lower() for name in processes),
    )


def protection() -> UserProtection:
    """The user's protection rules, read from the config file once per process."""
    global _PROTECTION
    if _PROTECTION is None:
        _PROTECTION = _read_protection(config_file())
    return _PROTECTION


# Processes that front a container's published port. psutil reports the proxy, not the
# workload, so the useful answer — which container — has to come from Docker itself.
DOCKER_PROXY_NAMES = {
    "com.docker.backend",  # Docker Desktop on macOS and Windows
    "com.docker.vpnkit",  # Docker Desktop networking
    "vpnkit",
    "docker-proxy",  # Linux
    "dockerd",  # some drivers publish from the daemon itself
}

# `docker ps` costs ~200ms cold and the picker rescans every 2s, so a container set is
# reused across a few ticks; a container appearing or leaving rarely matters between them.
DOCKER_CACHE_TTL = 10.0

# A wedged daemon must not stall a scan, so the query is abandoned rather than awaited.
DOCKER_QUERY_TIMEOUT = 2.0

# lsof walks every process' file table, so on a loaded machine it is the slowest thing in
# a scan. It only runs where the socket table is refused, where the alternative is no list
# at all, but it still must not hang the picker's refresh tick.
LSOF_QUERY_TIMEOUT = 3.0


def _low_pid_is_system(pid: int) -> bool:
    """The low-PID heuristic is Windows-specific; elsewhere rely on the name list."""
    return sys.platform == "win32" and pid < SYSTEM_PID_THRESHOLD


def _version() -> str:
    """The installed distribution version, so pyproject.toml stays the one source of truth.

    A standalone build has no dist-info unless pkport.spec copies it in, hence the fallback.
    """
    try:
        return metadata.version("pkport")
    except metadata.PackageNotFoundError:
        return "unknown"


def validate_port(text: str) -> bool | str:
    if not text.isascii() or not text.isdigit():
        return "Port must be a number"
    port = int(text)
    if not 1 <= port <= 65535:
        return "Port must be between 1 and 65535"
    return True


def prompt_custom_port() -> int | None:
    custom_bindings = KeyBindings()

    @custom_bindings.add("escape", eager=True)
    def cancel_custom_port(event):
        # Esc is a meta-command prefix, so eager=True skips the timeoutlen wait;
        # aborting with KeyboardInterrupt makes it behave exactly like Ctrl+C.
        event.app.exit(exception=KeyboardInterrupt, style="class:aborting")

    value = questionary.text(
        "Enter a port to kill",
        validate=validate_port,
        style=STYLE,
        key_bindings=custom_bindings,
    ).ask(kbi_msg="")
    return int(value) if value is not None else None


# The orders the listing and the picker can start in.
SORT_KEYS = ("port", "cpu", "name")

# What `--protocol` accepts. `all` scans both socket types; the default is tcp alone so an
# existing invocation sees exactly the rows it always did.
PROTOCOLS = ("tcp", "udp", "all")


def _protocol_list(protocol: str) -> tuple[str, ...]:
    """The socket types to read for a `--protocol` value."""
    return ("tcp", "udp") if protocol == "all" else (protocol,)


def sort_rows[T: Row](rows: Sequence[T], key: str = "port") -> list[T]:
    """Order rows for display.

    `cpu` is descending, and an unreadable sample sorts last rather than as zero — otherwise a
    denied read would rank as an idle process. Every key breaks ties by port ascending, then by
    protocol, which is what stops the list reordering itself between scans as the samples move
    and keeps tcp before udp when one port number has both.
    """

    def port_key(row: T) -> tuple[int, str]:
        return (min(row_ports(row)), cast(PortRow | ProcessRow, row).protocol)

    if key == "cpu":

        def cpu_key(row: T) -> tuple[int, float, tuple[int, str]]:
            if row.cpu is None:
                return (1, 0.0, port_key(row))
            return (0, -row.cpu, port_key(row))

        return sorted(rows, key=cpu_key)

    if key == "name":
        return sorted(
            rows,
            key=lambda row: (", ".join(sorted(row.names)).lower(), port_key(row)),
        )

    return sorted(rows, key=port_key)


def _safe_attr[T](read: Callable[[], T]) -> T | None:
    """Read a process attribute that may be blocked by the OS."""
    try:
        return read()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def project_root(start: Path | None = None) -> Path:
    """The git root at or above `start` (default: the working directory).

    `.git` is a file rather than a directory in a worktree or submodule, so existence is
    what is checked, not directory-ness. Outside a repository the start directory is the
    project, which keeps the filter useful in a plain folder.
    """
    root = (start or Path.cwd()).resolve()
    for candidate in (root, *root.parents):
        if (candidate / ".git").exists():
            return candidate
    return root


def _is_within(candidate: str | None, root: Path) -> bool:
    if not candidate:
        return False
    try:
        return Path(candidate).resolve().is_relative_to(root)
    except (OSError, ValueError):
        return False


def _belongs_to_project(pid: int, root: Path) -> bool:
    """True when the pid's working directory or executable sits inside `root`.

    The working directory is the better signal for a server started from the project, but
    Windows refuses it for most processes and some processes simply have none — so the
    executable path is checked as well, which is what catches an interpreter living inside
    the project (`.venv/bin/python`, `node_modules/...`).
    """
    try:
        proc = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    return _is_within(_safe_attr(proc.cwd), root) or _is_within(_safe_attr(proc.exe), root)


def in_project(row: Row, root: Path) -> bool:
    """Whether a row belongs to `root`, computed once per row object.

    Lazily computed rather than collected during the scan so the filter costs nothing until
    it is switched on, and cached so repeated renders do not re-read cwd() and exe().
    """
    if row.project is None:
        row.project = any(_belongs_to_project(pid, root) for pid in row.pids)
    return row.project


@dataclass
class ProcCache:
    """One `psutil.Process` per PID, kept alive across scans.

    Reusing the object is what makes live sampling cheap: `cpu_percent()` reports
    the delta since *its own* previous call, so a reused object measures the real
    elapsed interval, while a freshly built one reports 0.0 until primed again.

    The picker samples this cache from a background thread while `p` can trigger a
    full rescan on the UI thread, so every operation runs under `lock`: the dicts
    must not be mutated mid-iteration, and two threads calling `cpu_percent()` on
    the same object corrupt each other's baseline (a saturated process was measured
    at 66% instead of ~100%). RLock because a rescan nests `_sample_cpu()`.
    """

    procs: dict[int, psutil.Process] = field(default_factory=dict)
    primed: set[int] = field(default_factory=set)
    lock: threading.RLock = field(default_factory=threading.RLock)

    def get(self, pid: int) -> psutil.Process | None:
        with self.lock:
            proc = self.procs.get(pid)
            if proc is not None:
                return proc
            try:
                proc = psutil.Process(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return None
            self.procs[pid] = proc
            return proc

    def forget(self, pid: int) -> None:
        with self.lock:
            self.procs.pop(pid, None)
            self.primed.discard(pid)

    def keep_only(self, alive: set[int]) -> None:
        with self.lock:
            for pid in [pid for pid in self.procs if pid not in alive]:
                self.forget(pid)


def _sample_cpu(cache: ProcCache) -> dict[int, float]:
    """CPU percent per PID; PIDs seen for the first time are primed before sampling."""
    with cache.lock:
        fresh = [pid for pid in cache.procs if pid not in cache.primed]
        for pid in fresh:
            try:
                # the priming call always reports 0.0; it exists to start the clock
                cache.procs[pid].cpu_percent()
            except psutil.NoSuchProcess:
                cache.forget(pid)
            except psutil.AccessDenied:
                pass  # still listening, just unreadable now; retried on a later tick
            else:
                cache.primed.add(pid)
        if fresh:
            sleep(CPU_SAMPLE_INTERVAL)

        samples: dict[int, float] = {}
        for pid, proc in list(cache.procs.items()):
            if pid not in cache.primed:
                # priming was denied, so any value here would be the meaningless 0.0
                continue
            try:
                samples[pid] = proc.cpu_percent()
            except psutil.NoSuchProcess:
                cache.forget(pid)
            except psutil.AccessDenied:
                pass  # not death: the row reads '?' and recovers without a rescan
        return samples


# Whether the last scan had to work around a refused socket table, i.e. whether its rows
# are everything this machine listens on or only what this user is allowed to see. Written
# by the scan and read by both front ends: it describes the environment, not any one row,
# so it has nowhere to live on a row.
_LAST_SCAN_PARTIAL = False

PARTIAL_SCAN_NOTE = (
    "The socket table is restricted to elevated permissions, so this list may be incomplete."
)


def _protocol_label(protocol: str) -> str:
    """ "TCP", "UDP" or "TCP and UDP" — how a sentence names the selected sockets."""
    return "TCP and UDP" if protocol == "all" else protocol.upper()


def _empty_scan_message(protocol: str = "tcp") -> str:
    """Nothing came back, which is not the same fact as nothing being listened on."""
    if _LAST_SCAN_PARTIAL:
        return "The socket table was refused, and lsof saw no listener this user can access."
    return f"No {_protocol_label(protocol)} ports are being listened on."


def _psutil_listening_sockets(protocol: str = "tcp") -> list[tuple[str, int, int | None]]:
    """(protocol, port, pid) for every listening socket of the requested type(s).

    TCP has a listening state to filter on. UDP has none — every socket is just bound —
    so the filter is the peer instead: a UDP socket with a remote address is a client with
    an ephemeral local port, not a listener.
    """
    sockets: list[tuple[str, int, int | None]] = []
    for proto in _protocol_list(protocol):
        for conn in psutil.net_connections(kind=proto):
            if proto == "tcp":
                if conn.status != psutil.CONN_LISTEN:
                    continue
            elif conn.raddr:
                continue
            port = getattr(conn.laddr, "port", None)
            if port is None:
                continue
            sockets.append((proto, port, conn.pid))
    return sockets


def _lsof_path() -> str:
    """The PATH to run lsof on: the caller's, plus the directories macOS keeps it in.

    lsof lives in /usr/sbin, which the default PATH has but the one a virtualenv or a
    service manager hands us may not. The argv keeps the name a literal — no variable
    command word for a scanner to lose track of — so the child gets a PATH carrying those
    directories, and the spawn's own lookup is what finds the binary.
    """
    path = os.environ.get("PATH", "")
    entries = path.split(os.pathsep) if path else []
    extra = [directory for directory in ("/usr/sbin", "/usr/bin") if directory not in entries]
    return os.pathsep.join(entries + extra)


def _parse_lsof_sockets(stdout: str, protocol: str = "tcp") -> list[tuple[int, int | None]]:
    """(port, pid) pairs from `lsof -F pn` field output.

    With `-F`, lsof prints one field per line behind a leading letter: `p<pid>` opens a
    process block and every `n<address>` after it is one of that process' files. An address
    is `host:port` — `*:8080`, `127.0.0.1:3000`, `[::1]:443` — so only the tail is read,
    and `-nP` guarantees it is numeric. A connected UDP socket prints its peer after `->`
    and is a client, not a listener, so it is skipped. A socket that belongs to no process
    has no `p` block and keeps pid None, exactly as psutil reports it.
    """
    sockets: list[tuple[int, int | None]] = []
    pid: int | None = None
    for line in stdout.splitlines():
        tag, value = line[:1], line[1:]
        if tag == "p":
            try:
                pid = int(value)
            except ValueError:
                pid = None
        elif tag == "n":
            if protocol == "udp" and "->" in value:
                continue
            try:
                sockets.append((int(value.rpartition(":")[2]), pid))
            except ValueError:
                continue
    return sockets


def _lsof_listening_sockets(protocol: str = "tcp") -> list[tuple[str, int, int | None]]:
    """The same triples, for a platform that refuses the socket table.

    The name is resolved once, by the spawn itself: there is no separate lookup whose
    answer a second one could disagree with. A host without lsof fails as
    FileNotFoundError, an OSError that lands in the same silence as every other failure.
    `all` is two calls, one per protocol, because lsof's TCP listener filter does not
    apply to UDP. Each call spells its argv out in place rather than taking a list built
    elsewhere: a scanner has to be able to read the command it is auditing.
    """
    sockets: list[tuple[str, int, int | None]] = []
    env = {**os.environ, "PATH": _lsof_path()}
    for proto in _protocol_list(protocol):
        try:
            if proto == "tcp":
                completed = subprocess.run(  # nosec B603 B607
                    ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pn"],
                    capture_output=True,
                    text=True,
                    timeout=LSOF_QUERY_TIMEOUT,
                    check=False,
                    env=env,
                )
            else:
                completed = subprocess.run(  # nosec B603 B607
                    ["lsof", "-nP", "-iUDP", "-F", "pn"],
                    capture_output=True,
                    text=True,
                    timeout=LSOF_QUERY_TIMEOUT,
                    check=False,
                    env=env,
                )
        except (OSError, subprocess.SubprocessError):
            continue
        # lsof exits 1 to mean "matched nothing", which is an answer; 2 and up are its errors
        if completed.returncode not in (0, 1):
            continue
        sockets.extend(
            (proto, port, pid) for port, pid in _parse_lsof_sockets(completed.stdout, proto)
        )
    return sockets


def _listening_sockets(protocol: str = "tcp") -> tuple[list[tuple[str, int, int | None]], bool]:
    """Listening sockets as (protocol, port, pid), plus whether that view is incomplete.

    The psutil table is the whole truth and costs one call. macOS refuses it to an
    unprivileged process unless every connection is root-owned — psutil raises rather than
    degrading, as `_port_is_listening()` already works around — and there lsof still
    answers with the connections that user may see. Those are also the only ones they
    could kill, so the partial list is the actionable one, not a broken one.
    """
    try:
        return _psutil_listening_sockets(protocol), False
    except psutil.AccessDenied:
        return _lsof_listening_sockets(protocol), True


def collect_listening_ports(
    collect_paths: bool = False, cache: ProcCache | None = None, protocol: str = "tcp"
) -> list[PortRow]:
    global _LAST_SCAN_PARTIAL
    cache = cache if cache is not None else ProcCache()
    with cache.lock:
        sockets, partial = _listening_sockets(protocol)
        _LAST_SCAN_PARTIAL = partial
        rows: dict[tuple[str, int], PortRow] = {}
        seen: set[int] = set()
        for proto, port, pid in sockets:
            row = rows.setdefault((proto, port), PortRow(port=port, protocol=proto))
            if pid is None:
                continue
            row.pids.add(pid)
            seen.add(pid)
            proc = cache.get(pid)
            if proc is None:
                continue
            name = _safe_attr(proc.name)
            if name is not None:
                row.names.add(name)
            if collect_paths:
                path = _safe_attr(proc.exe)
                if path is not None:
                    row.paths.add(path)
            user = _safe_attr(proc.username)
            if user is not None:
                row.users.add(user)

        cache.keep_only(seen)
        samples = _sample_cpu(cache)
        for row in rows.values():
            known = [samples[pid] for pid in row.pids if pid in samples]
            row.cpu = sum(known) if known else None
        # by port, then protocol: tcp/8080 before udp/8080, and tcp-only order is unchanged
        return [rows[key] for key in sorted(rows, key=lambda key: (key[1], key[0]))]


def _published_ports(ports_field: str) -> set[int]:
    """Host ports from one container's `docker ps` Ports field.

    Shaped like `0.0.0.0:5432->5432/tcp, [::]:5432->5432/tcp`, with ranges written as
    `8000-8010->8000-8010/tcp`. An entry with no `->` is exposed but never published, and
    a `/udp` mapping cannot appear here because the scan only reads tcp.
    """
    found: set[int] = set()
    for entry in ports_field.split(","):
        if "->" not in entry:
            continue
        published, _, container_side = entry.partition("->")
        if not container_side.strip().endswith("/tcp"):
            continue
        host = published.strip().rsplit(":", 1)[-1]  # drops the 0.0.0.0 / [::] prefix
        first, _, last = host.partition("-")
        try:
            start = int(first)
            end = int(last) if last else start
        except ValueError:
            continue
        if end < start or end - start > 65535:
            continue
        found.update(range(start, end + 1))
    return found


def _parse_docker_ps(stdout: str) -> dict[int, str]:
    """Host port -> container name, from `docker ps` names-and-ports output."""
    mapping: dict[int, str] = {}
    for line in stdout.splitlines():
        name, _, ports_field = line.partition("\t")
        name = name.strip()
        if not name:
            continue
        for port in _published_ports(ports_field):
            mapping.setdefault(port, name)  # two containers cannot share a host port
    return mapping


def _query_docker() -> dict[int, str]:
    if shutil.which("docker") is None:
        return {}
    # without this a Windows run would flash a console window on every refresh tick
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        # The argv stays a literal so the command is statically inspectable, there is no
        # shell, and nothing in pkport mutates PATH, so resolving "docker" here and again
        # in the spawn cannot disagree.
        completed = subprocess.run(  # nosec B603 B607
            ["docker", "ps", "--format", "{{.Names}}\t{{.Ports}}"],
            capture_output=True,
            text=True,
            timeout=DOCKER_QUERY_TIMEOUT,
            check=False,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if completed.returncode != 0:
        # no daemon, no permission, or a broken install: say nothing and carry on
        return {}
    return _parse_docker_ps(completed.stdout)


_CONTAINER_CACHE: tuple[float, dict[int, str]] | None = None


def docker_containers(*, use_cache: bool = True) -> dict[int, str]:
    """Host port -> container name, or {} when Docker cannot answer.

    A dev tool must not fail because a container runtime is absent, so every failure mode
    here — no CLI, no daemon, no permission, a timeout — collapses to {}.
    """
    global _CONTAINER_CACHE
    now = monotonic()
    if use_cache and _CONTAINER_CACHE is not None:
        cached_at, cached = _CONTAINER_CACHE
        if now - cached_at < DOCKER_CACHE_TTL:
            return cached
    mapping = _query_docker()
    _CONTAINER_CACHE = (now, mapping)
    return mapping


def annotate_containers(rows: list[PortRow]) -> None:
    """Name the container behind any Docker-proxied row.

    Docker is only asked when a listener actually looks like a container proxy: when the
    signal is absent this has to cost nothing, which is why it is a separate step rather
    than part of the scan itself.
    """
    if not any({name.lower() for name in row.names} & DOCKER_PROXY_NAMES for row in rows):
        return
    mapping = docker_containers()
    for row in rows:
        if row.protocol != "tcp":
            continue  # Docker publishes TCP ports; the same number on UDP is someone else
        name = mapping.get(row.port)
        if name is not None:
            row.containers.add(name)


def scan_ports(
    collect_paths: bool = False, cache: ProcCache | None = None, protocol: str = "tcp"
) -> list[PortRow]:
    """Scan the listening ports, then annotate the ones a container publishes.

    The Docker step stays outside `ProcCache.lock` on purpose: it shells out, and holding
    the cache lock across it would block the picker's CPU tick for the query's duration.
    """
    rows = collect_listening_ports(collect_paths=collect_paths, cache=cache, protocol=protocol)
    annotate_containers(rows)
    return rows


@dataclass
class KillResult:
    """Outcome of a kill attempt: the message to show, plus what actually happened."""

    message: str
    killed: list[int] = field(default_factory=list)
    refused: int = 0  # system-level processes refused
    user_refused: int = 0  # processes refused by the user's config
    denied: int = 0
    stalled: int = 0  # terminated, but still alive after the grace period
    escalated: int = 0  # ignored terminate(); killed with kill() after the grace period

    @property
    def exit_code(self) -> int:
        if self.killed:
            return EXIT_OK
        if self.refused or self.user_refused or self.denied or self.stalled:
            return EXIT_BLOCKED
        return EXIT_NOTHING

    @property
    def color(self) -> str:
        """Green only when something actually died; every other outcome is a warning."""
        return "green" if self.killed else "yellow"


def kill_row(row: Row, *, force: bool = False) -> KillResult:
    terminated = []
    denied = 0
    refused = 0
    user_refused = 0
    for pid in row.pids:
        try:
            proc = psutil.Process(pid)
            # the scan-time identity is stale (PID recycling); revalidate the live process
            if is_protected_process(proc):
                refused += 1
                continue
            # the user's own rule is checked on the live process too, never on the scan alone
            if is_user_protected(row, proc):
                user_refused += 1
                continue
            proc.terminate()
            terminated.append(proc)
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            denied += 1
    if terminated:
        # brief grace period so the freed port disappears from the next refresh
        gone, alive = psutil.wait_procs(terminated, timeout=2)
        killed = [proc.pid for proc in gone]
    else:
        killed = []
        alive = []
    escalated = 0
    escalated_attempted = False
    if force and alive:
        escalated_attempted = True
        survivors = []
        declined = []
        for proc in alive:
            try:
                # the extra grace period is time enough for a pid to be recycled, so both
                # guards are re-checked on the live process, exactly as before terminate()
                if is_protected_process(proc):
                    refused += 1
                    declined.append(proc)
                    continue
                if is_user_protected(row, proc):
                    user_refused += 1
                    declined.append(proc)
                    continue
                proc.kill()
                survivors.append(proc)
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                denied += 1
        if survivors:
            gone, alive = psutil.wait_procs(survivors, timeout=2)
            escalated = len(gone)
            killed.extend(proc.pid for proc in gone)
            alive.extend(declined)
        else:
            alive = declined
    stalled = len(alive)

    names = _printable(", ".join(sorted(row.names)))
    if killed:
        suffix = f"; {denied} process(es) need elevated permissions" if denied else ""
        if escalated:
            suffix += f"; {escalated} process(es) killed after escalation"
        if alive:
            suffix += f"; {len(alive)} process(es) still running"
        if refused:
            suffix += f"; {refused} system-level process(es) not killed"
        if user_refused:
            suffix += f"; {user_refused} protected by your config, not killed"
        where = ports_label(row).lower()
        message = f"Killed PID {', '.join(map(str, killed))} ({names}) on {where}{suffix}"
    elif stalled:
        suffix = f"; {denied} process(es) need elevated permissions" if denied else ""
        if refused:
            suffix += f"; {refused} system-level process(es) not killed"
        if user_refused:
            suffix += f"; {user_refused} protected by your config, not killed"
        after = "escalation" if escalated_attempted else "terminate()"
        message = f"{ports_label(row)}: {stalled} process(es) still running after {after}{suffix}"
    elif refused or user_refused:
        suffix = f"; {denied} process(es) need elevated permissions" if denied else ""
        reasons = []
        if refused:
            reasons.append(f"{refused} system-level process(es)")
        if user_refused:
            reasons.append(f"{user_refused} process(es) protected by your config")
        message = f"{ports_label(row)}: refused to kill {' and '.join(reasons)}{suffix}"
    elif denied:
        message = f"{ports_label(row)}: permission denied, {denied} process(es) not killed"
    else:
        message = f"{ports_label(row)}: process already gone"
    return KillResult(
        message=message,
        killed=killed,
        refused=refused,
        user_refused=user_refused,
        denied=denied,
        stalled=stalled,
        escalated=escalated,
    )


def is_system_process(row: Row) -> bool:
    """True when the row is held by a kernel/system-level process."""
    if any(_low_pid_is_system(pid) for pid in row.pids):
        return True
    return any(name.lower() in SYSTEM_PROCESS_NAMES for name in row.names)


def is_protected_process(proc: psutil.Process) -> bool:
    """True when `proc`'s live identity is system-level; fail closed when unverifiable."""
    if _low_pid_is_system(proc.pid):
        return True
    try:
        return proc.name().lower() in SYSTEM_PROCESS_NAMES
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return True


def system_warning(row: Row) -> str:
    names = _printable(", ".join(sorted(row.names))) or "an unknown system process"
    return (
        f"⚠️  {ports_label(row)} is held by a system-level process ({names}). "
        "Killing it may crash or destabilize the operating system."
    )


def _config_matches(row: Row) -> list[str]:
    """The config rules that hit `row`, each naming its key and the entry it matched."""
    rule = protection()
    matched: list[str] = []
    ports = sorted(set(row_ports(row)) & rule.ports)
    if ports:
        matched.append(f"protect_ports lists {', '.join(map(str, ports))}")
    names = sorted({name for name in row.names if name.lower() in rule.processes})
    if names:
        matched.append(f"protect_processes lists {_printable(', '.join(names))}")
    return matched


def is_user_protected(row: Row, proc: psutil.Process | None = None) -> bool:
    """True when the user's config protects `row` — by port, or by a process name.

    With a live `proc` its name is re-read rather than trusting the scan-time one, as the
    system rule does. A name that cannot be read counts as protected once any name rule
    exists: the match cannot be ruled out, which is the fail-closed stance.
    """
    rule = protection()
    if set(row_ports(row)) & rule.ports:
        return True
    if not rule.processes:
        return False
    if proc is None:
        return any(name.lower() in rule.processes for name in row.names)
    try:
        return proc.name().lower() in rule.processes
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return True


def is_protected_row(row: Row) -> bool:
    """True when either the system rule or the user's config refuses this row."""
    return is_system_process(row) or is_user_protected(row)


def config_warning(row: Row) -> str | None:
    """Why the user's config refuses `row`, naming the rule that matched and how to lift it."""
    matched = _config_matches(row)
    if not matched:
        return None
    return (
        f"⚠️  {ports_label(row)} is protected by your config ({'; '.join(matched)}). "
        f"Remove the entry from {config_file()} to allow killing it."
    )


def protection_warnings(row: Row) -> list[str]:
    """Every reason `row` cannot be killed: the system rule, the user's config, or both."""
    warnings: list[str] = []
    if is_system_process(row):
        warnings.append(system_warning(row))
    config = config_warning(row)
    if config is not None:
        warnings.append(config)
    return warnings


def _columns(
    show_paths: bool, grouped: bool = False, show_protocol: bool = False
) -> tuple[tuple[str, int, str], ...]:
    base = GROUPED_COLUMNS if grouped else COLUMNS
    if show_protocol:
        base = base[:1] + (PROTO_COLUMN,) + base[1:]
    return base + (PATH_COLUMN,) if show_paths else base


def _format_cells(
    cells: list[str], show_paths: bool, grouped: bool = False, show_protocol: bool = False
) -> str:
    padded = []
    for cell, (_, width, align) in zip(
        cells, _columns(show_paths, grouped, show_protocol), strict=False
    ):
        if width <= 0:
            padded.append(cell)
        else:
            padded.append(cell.rjust(width) if align == ">" else cell.ljust(width))
    return " ".join(padded).rstrip()


def format_header(
    show_paths: bool = False, grouped: bool = False, show_protocol: bool = False
) -> str:
    return _format_cells(
        [header for header, _, _ in _columns(show_paths, grouped, show_protocol)],
        show_paths,
        grouped,
        show_protocol,
    )


def _ports_cell(row: Row, width: int) -> str:
    """List the ports, shortening to a count so the cell never exceeds its column."""
    ports = row_ports(row)
    text = ", ".join(map(str, ports))
    if len(text) <= width:
        return text
    for count in range(len(ports) - 1, 0, -1):
        head = ", ".join(map(str, ports[:count]))
        candidate = f"{head} +{len(ports) - count}"
        if len(candidate) <= width:
            return candidate
    return text[: width - 1] + "…"


def _printable(text: str) -> str:
    """Text fit for a terminal: every non-printable character becomes `?`.

    Process names, owners, paths and container names are chosen by the other side — a local
    process picks its own name — and a terminal emulator executes the escape sequences it is
    handed, so a row is sanitised on the way out rather than trusted. One character for one,
    so a name that carried control bytes still occupies the width its column was sized for.
    The model keeps the raw value: `--json` is not a terminal, and `json.dumps` escapes it.
    """
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def _cells(row: Row, show_paths: bool, show_protocol: bool = False) -> list[str]:
    pids = ", ".join(map(str, sorted(row.pids))) or "-"
    users = _printable(", ".join(sorted(row.users))) or "?"
    names = _printable(", ".join(sorted(row.names))) or "?"
    containers = _printable(", ".join(sorted(row.containers)))
    label = f"{names} ({containers})" if containers else names
    name_cell = f"{label} ⚠" if is_protected_row(row) else label
    cpu = "?" if row.cpu is None else f"{row.cpu:.1f}%"
    ports_width = _columns(show_paths, isinstance(row, ProcessRow))[0][1]
    cells = [_ports_cell(row, ports_width), pids, name_cell, users, cpu]
    if show_protocol:
        cells.insert(1, row.protocol)
    if show_paths:
        cells.append(_printable(", ".join(sorted(row.paths))) or "?")
    return cells


def format_row(row: Row, show_paths: bool = False, show_protocol: bool = False) -> str:
    return _format_cells(
        _cells(row, show_paths, show_protocol),
        show_paths,
        isinstance(row, ProcessRow),
        show_protocol,
    )


def apply_cpu_update(
    live: list[questionary.Choice],
    samples: dict[int, float],
    render: Callable[[Row], str],
) -> None:
    """Refresh only the CPU column of the rows already on screen.

    Row identity and order are never touched, so the pointer cannot end up on a
    different process than the one the user aimed at. `render` is the picker's own
    label function, so a repaint keeps the selection gutter.
    """
    for choice in live:
        row = choice.value
        if not isinstance(row, (PortRow, ProcessRow)):
            continue
        known = [samples[pid] for pid in row.pids if pid in samples]
        row.cpu = sum(known) if known else None
        choice.title = render(row)


def _record_refresh_failure(state: dict) -> bool:
    """Count a failed scan; report whether the automatic refresh should give up.

    Bounded rather than unbounded on purpose: a refresher that keeps retrying forever
    hides a persistent fault behind a list that merely looks stale, and one that dies on
    the first fault does the same. Three consecutive failures stops the timer and flags
    the header, while `r` keeps working by hand.
    """
    state["failures"] += 1
    state["stale"] = state["failures"] >= MAX_REFRESH_FAILURES
    return state["stale"]


def _install_refresh(state: dict, rows: list[PortRow], force: bool) -> bool:
    """Install a rescan into the picker state, unless doing so would be hostile.

    Three refusals, each for a different reason:

    - the tick must not move rows under a selection, so an unforced refresh is dropped
      when anything is marked -- including when it was marked *during* the scan;
    - a list where nothing can be picked would leave the picker unusable, so it is not
      installed over a list that still has selectable rows;
    - a mark belongs to the process that was marked, so it is dropped when that port is
      held by different pids now (the port can be rebound between scans).

    Returns whether the list was installed.
    """
    if not force and state["selected"]:
        return False
    if not any(row.pids for row in rows) and any(row.pids for row in state["rows"]):
        return False
    state["rows"] = rows
    shown = {row.port: frozenset(row.pids) for row in rows}
    state["selected"] = {
        port: pids for port, pids in state["selected"].items() if shown.get(port) == pids
    }
    return True


def _selectable_index(choices: list, prefer: set[int]) -> int:
    """Index of the row to point at: the one holding a preferred port, else the first."""
    fallback = 0
    for index, choice in enumerate(choices):
        if not isinstance(choice, questionary.Choice) or isinstance(choice, questionary.Separator):
            continue  # header and hint
        if choice.disabled:
            continue
        if not fallback:
            fallback = index
        row = choice.value
        if prefer and isinstance(row, (PortRow, ProcessRow)) and prefer & set(row_ports(row)):
            return index
    return fallback


def select_row(
    rows: list[PortRow],
    rescan: Callable[[bool], list[PortRow]] | None = None,
    refresh_cpu: Callable[[], dict[int, float]] | None = None,
    project: Path | None = None,
    show_paths: bool = False,
    sort: str = "port",
    show_protocol: bool = False,
) -> list[Row] | CustomPortRequest | None:
    state: dict = {
        "show_paths": show_paths,
        "sort": sort,
        "show_protocol": show_protocol,
        "grouped": False,
        "filter_cwd": False,
        "filter_fell_back": False,
        "query": "",
        "filtering": False,
        "query_missed": False,
        "rows": list(rows),
        # port -> the pids it was marked against, so a mark cannot outlive its process
        "selected": {},
        "failures": 0,
        "stale": False,
    }
    hint = questionary.Separator(HINT)
    live: list[questionary.Choice] = []

    def view() -> list[Row]:
        rows = state["rows"]
        state["filter_fell_back"] = False
        state["query_missed"] = False
        if state["filter_cwd"] and project is not None:
            matching = [row for row in rows if in_project(row, project)]
            # fail open: a filter that matched nothing must never leave an empty list
            if matching:
                rows = matching
            else:
                state["filter_fell_back"] = bool(rows)
        if state["query"]:
            matching = [row for row in rows if _matches_query(row, state["query"])]
            if matching:
                rows = matching
            else:
                # fail open for the same reason, and for one more: questionary cannot place
                # the pointer on a list whose every choice is disabled
                state["query_missed"] = bool(rows)
        visible: list[Row] = []
        visible.extend(group_by_process(rows) if state["grouped"] else rows)
        # sorted last, after grouping, so a grouped row orders by its own ports and cpu
        return sort_rows(visible, state["sort"])

    def is_marked(row: Row) -> bool:
        if not row.pids:
            return False
        pids = frozenset(row.pids)
        return all(state["selected"].get(port) == pids for port in row_ports(row))

    def header_text() -> str:
        text = UNSELECTED_MARK + format_header(
            state["show_paths"], state["grouped"], state["show_protocol"]
        )
        if state["filter_cwd"]:
            if state["filter_fell_back"]:
                text += "   ⚠ no process belongs to this project, showing all"
            else:
                text += "   [project]"
        if state["stale"]:
            text += "   ⚠ auto-refresh stopped, press r"
        if _LAST_SCAN_PARTIAL:
            text += "   ⚠ partial list, socket table denied"
        return text

    def label_for(row: Row) -> str:
        gutter = SELECTED_MARK if is_marked(row) else UNSELECTED_MARK
        return gutter + format_row(row, state["show_paths"], state["show_protocol"])

    header = questionary.Separator(header_text())

    def build_choices() -> list[questionary.Choice]:
        # annotated, otherwise the Separator seed infers list[Separator] and the rows
        # below fail to append -- Separator is a Choice subclass, not the other way round
        choices: list[questionary.Choice] = [header]
        live.clear()
        for row in view():
            label = label_for(row)
            if row.pids:
                choice = questionary.Choice(title=label, value=row)
                live.append(choice)
            else:
                choice = questionary.Choice(title=label, disabled="cannot resolve pid")
            choices.append(choice)
        choices.append(hint)
        return choices

    question = questionary.select(
        "Select a port to kill",
        choices=build_choices(),
        # non-empty so questionary doesn't render its default "(Use arrow keys)" at the top
        instruction=" ",
        style=STYLE,
        # j/k would steal two letters from the `/` query; arrows already move the pointer
        use_jk_keys=False,
    )

    # A bordered search box above the rows. questionary renders its own search line *below*
    # the list, and only while its internal filter is set — pkport filters in view() instead,
    # so that line never appears and this window takes the slot between the prompt and the rows.
    search_box = Frame(
        Window(
            FormattedTextControl(lambda: _search_box_tokens(state)),
            height=Dimension.exact(1),
            style="class:searchbox-window",
        ),
        title="filter",
    )
    layout_root = question.application.layout.container
    if isinstance(layout_root, HSplit):
        # to_container(): Frame is a widget wrapper, and the layout tree calls
        # reset()/write_to_screen() on whatever it holds, so the raw object raises AttributeError
        layout_root.children.insert(1, to_container(search_box))

    bindings = cast(KeyBindings, question.application.key_bindings)

    # `/` opens a typing mode instead of binding every printable key: the single-key commands
    # are the point of this picker, and questionary's own search filter would swallow a, p, q,
    # g, f and space, so `p` could never be typed to search for "postgres".
    idle = Condition(lambda: not state["filtering"])
    typing = Condition(lambda: state["filtering"])

    # the tick thread and the key handlers both swap `choices` and `state`, so they take
    # turns; a swap assigns the list rather than mutating it, so a render already in
    # flight keeps iterating the list it started with
    lock = threading.RLock()
    stop = threading.Event()
    if refresh_cpu is not None or rescan is not None:
        app = question.application

        def tick_values() -> None:
            if refresh_cpu is None:
                return
            samples = refresh_cpu()
            with lock:
                apply_cpu_update(list(live), samples, label_for)
                app.invalidate()

        def tick() -> None:
            # a daemon thread because prompt_toolkit's background tasks need the event
            # loop, which questionary owns; invalidate() is safe to call from a thread
            while not stop.wait(REFRESH_INTERVAL):
                if state["stale"]:
                    return  # gave up after repeated failures; `r` still refreshes by hand
                if state["selected"]:
                    # rows must not move under a deliberate selection: values only
                    tick_values()
                elif rescan is not None:
                    refresh(app)
                else:
                    tick_values()

        threading.Thread(target=tick, name="pkport-refresh-tick", daemon=True).start()

    def control(app):
        return next(
            (
                w.content
                for w in app.layout.find_all_windows()
                if isinstance(w.content, InquirerControl)
            ),
            None,
        )

    def inquirer_control(event):
        return control(event.app)

    def refresh(app, force: bool = False) -> None:
        """Re-read the scan and re-render, unless a selection appeared meanwhile.

        The scan runs outside the lock — it takes a few hundred milliseconds and would
        otherwise block every keypress — so the list is installed only if the selection
        is still empty once the lock is held again. That is what makes "the timer pauses
        while rows are marked" true rather than merely likely.
        """
        if rescan is None:
            return
        if not force and state["selected"]:
            return
        try:
            rows = rescan(state["show_paths"])
        except Exception:
            # Deliberately broad and deliberately bounded: psutil can raise anything from
            # OSError to RuntimeError depending on the platform and driver, and a refresher
            # that dies on one of them leaves a stale list looking live. Counting means a
            # persistent failure stops the timer and says so in the header instead of
            # hiding in a loop forever.
            with lock:
                _record_refresh_failure(state)
                rerender(app)
            return
        with lock:
            state["failures"] = 0
            state["stale"] = False
            if _install_refresh(state, rows, force):
                rerender(app)

    def rerender(app) -> None:
        """Re-render in place, keeping the pointer on the same port if it survives."""
        ic = control(app)
        if ic is None:
            return
        pointed = ic.get_pointed_at().value if ic.choices else None
        keep = set(row_ports(pointed)) if isinstance(pointed, (PortRow, ProcessRow)) else set()
        # built first: view() is what recomputes the filter's fallback flag, and the header
        # reports it, so reading the header any earlier would show the previous render's state
        choices = build_choices()
        header.title = header_text()
        ic.choices = choices
        ic.pointed_at = _selectable_index(choices, keep)
        app.invalidate()

    def rebuild(event) -> None:
        with lock:
            rerender(event.app)

    @bindings.add("q", eager=True, filter=idle)
    def cancel_selection(event):
        event.app.exit(result=None)

    @bindings.add("a", eager=True, filter=idle)
    def custom_port(event):
        event.app.exit(result=CUSTOM_PORT_REQUEST)

    @bindings.add(" ", eager=True, filter=idle)
    def toggle_marked(event):
        ic = inquirer_control(event)
        row = ic.get_pointed_at().value if ic is not None else None
        if not isinstance(row, (PortRow, ProcessRow)):
            return
        with lock:
            if is_marked(row):
                for port in row_ports(row):
                    state["selected"].pop(port, None)
            else:
                pids = frozenset(row.pids)
                for port in row_ports(row):
                    state["selected"][port] = pids
            rerender(event.app)

    @bindings.add("r", eager=True, filter=idle)
    def refresh_list(event):
        refresh(event.app, force=True)

    @bindings.add("g", eager=True, filter=idle)
    def toggle_grouped(event):
        with lock:
            state["grouped"] = not state["grouped"]
            # regrouping changes what a single row covers, so a port-level mark would no
            # longer mean "this row"; drop it rather than guess
            state["selected"].clear()
            rerender(event.app)

    @bindings.add("f", eager=True, filter=idle)
    def toggle_project(event):
        with lock:
            if project is None:
                return  # nothing to filter against
            state["filter_cwd"] = not state["filter_cwd"]
            rerender(event.app)

    @bindings.add("p", eager=True, filter=idle)
    def toggle_paths(event):
        with lock:
            state["show_paths"] = not state["show_paths"]
            showing = state["show_paths"]
        # scan with paths only when the column is about to be shown
        if showing:
            refresh(event.app, force=True)
        else:
            rebuild(event)

    @bindings.add("/", eager=True, filter=idle)
    def start_query(event):
        with lock:
            state["filtering"] = True
            rerender(event.app)

    @bindings.add(Keys.Any, filter=typing)
    def type_query(event):
        if not event.data.isprintable():
            # Hand the arrows, Ctrl+C and the rest back to questionary. A catch-all that
            # swallowed them would leave no way out of the box but the two keys bound here.
            return NotImplemented
        with lock:
            state["query"] += event.data
            rerender(event.app)

    @bindings.add(Keys.Backspace, eager=True, filter=typing)
    def erase_query(event):
        with lock:
            state["query"] = state["query"][:-1]
            rerender(event.app)

    @bindings.add(Keys.Escape, eager=True, filter=typing)
    def clear_query(event):
        with lock:
            state["query"] = ""
            state["filtering"] = False
            rerender(event.app)

    @bindings.add(Keys.ControlM, eager=True)
    def pick_row(event):
        # Enter commits the query while the operator is typing. It must never kill from here:
        # the row under the pointer at that moment is whatever the half-typed query left.
        if state["filtering"]:
            with lock:
                state["filtering"] = False
                rerender(event.app)
            return
        ic = inquirer_control(event)
        if ic is None:
            event.app.exit(result=None)
            return
        marked = [row for row in view() if row.pids and is_marked(row)]
        if marked:
            picked = marked
        else:
            pointed = ic.get_pointed_at().value
            picked = [pointed] if isinstance(pointed, (PortRow, ProcessRow)) else []
        if not picked:
            return  # nothing selectable under the pointer: stay in the picker
        # exit without marking the question answered, so the picked
        # row's text is not appended to the "? Select a port to kill" line
        event.app.exit(result=picked)

    try:
        return question.ask(kbi_msg="")
    finally:
        stop.set()


def _blocked_rows(rows: Sequence[Row]) -> list[Row]:
    """Rows whose *live* identity is protected or cannot be verified.

    A batch is all-or-nothing: `kill_row()` revalidates too, but it does so after
    earlier rows are already dead, so a batch must be cleared before anything dies.
    """
    blocked: list[Row] = []
    for row in rows:
        for pid in row.pids:
            try:
                proc = psutil.Process(pid)
            except psutil.NoSuchProcess:
                continue  # already gone: nothing to kill, not a refusal
            except psutil.AccessDenied:
                blocked.append(row)
                break
            if is_protected_process(proc) or is_user_protected(row, proc):
                blocked.append(row)
                break
    return blocked


def kill_rows(rows: Sequence[Row], *, force: bool = False) -> KillResult:
    """Kill several rows in one pass and report them together."""
    port_text = ", ".join(map(str, sorted({port for row in rows for port in row_ports(row)})))
    blocked = _blocked_rows(rows)
    if blocked:
        subject = ports_label(rows[0]) if len(rows) == 1 else f"Ports {port_text}"
        return KillResult(
            message=(
                f"{subject}: nothing killed — a protected or unverifiable process "
                f"is among the {len(rows)} selected row(s)"
            ),
            refused=len(blocked),
        )
    results = [kill_row(row, force=force) for row in rows]
    if len(results) == 1:
        return results[0]
    killed = [pid for result in results for pid in result.killed]
    refused = sum(result.refused for result in results)
    user_refused = sum(result.user_refused for result in results)
    denied = sum(result.denied for result in results)
    stalled = sum(result.stalled for result in results)
    escalated = sum(result.escalated for result in results)

    if killed:
        message = f"Killed {len(killed)} process(es) on ports {port_text}"
    else:
        message = f"Ports {port_text}: nothing killed"
    extras = []
    if refused:
        extras.append(f"{refused} system-level process(es) not killed")
    if user_refused:
        extras.append(f"{user_refused} protected by your config, not killed")
    if denied:
        extras.append(f"{denied} process(es) need elevated permissions")
    if escalated:
        extras.append(f"{escalated} process(es) killed after escalation")
    if stalled:
        extras.append(f"{stalled} process(es) still running")
    if extras:
        message += "; " + "; ".join(extras)
    return KillResult(
        message=message,
        killed=killed,
        refused=refused,
        user_refused=user_refused,
        denied=denied,
        stalled=stalled,
        escalated=escalated,
    )


def confirm_kill(rows: Sequence[Row]) -> bool | None:
    ports = sorted({port for row in rows for port in row_ports(row)})
    pids = sorted({pid for row in rows for pid in row.pids})
    if len(rows) == 1:
        prompt = f"Kill {ports_label(rows[0]).lower()} (PID {', '.join(map(str, pids))})?"
    else:
        prompt = (
            f"Kill {len(rows)} selected rows on ports "
            f"{', '.join(map(str, ports))} (PIDs {', '.join(map(str, pids))})?"
        )
    return questionary.confirm(prompt, default=False, style=STYLE).ask(kbi_msg="")


def confirm_exit_to_interactive() -> None:
    """Protected rows are unkillable from the TUI: the only way out is back to the list."""
    questionary.select(
        "Exit to interactive list?",
        choices=[questionary.Choice(title="Return to the interactive list", value=None)],
        instruction=" ",
        style=STYLE,
    ).ask(kbi_msg="")


def resolve_port(rows: Sequence[Row], port: int, protocol: str = "tcp") -> Row | None:
    """Look up `port` in `rows`; print a warning and return None if it can't be killed."""
    row = next((r for r in rows if port in row_ports(r)), None)
    if row is None:
        click.echo(
            click.style(
                f"Port {port}: no {_protocol_label(protocol)} process is listening on it",
                fg="yellow",
            )
        )
        return None
    if not row.pids:
        click.echo(
            click.style(f"Port {port}: listening, but no process could be identified", fg="yellow")
        )
        return None
    return row


def print_rows(
    rows: list[PortRow], show_paths: bool = False, note: str = "", show_protocol: bool = False
) -> None:
    header = format_header(show_paths, show_protocol=show_protocol)
    if note:
        header += f"   {note}"
    click.echo(click.style(header, fg="bright_black"))
    for row in rows:
        click.echo(format_row(row, show_paths, show_protocol))


def interactive_tui(
    subtitle: str,
    project: Path | None = None,
    show_paths: bool = False,
    sort: str = "port",
    protocol: str = "tcp",
    force: bool = False,
) -> None:
    print_banner(subtitle)
    cache = ProcCache()
    show_protocol = protocol == "all"
    while True:
        rows = scan_ports(collect_paths=show_paths, cache=cache, protocol=protocol)
        if not rows:
            click.echo(click.style(_empty_scan_message(protocol), fg="yellow"))
            return
        if not any(row.pids for row in rows):
            # a picker with no selectable choice makes questionary raise on 'pointed_at'
            click.echo(
                click.style(
                    f"Listening {_protocol_label(protocol)} ports found, but none could be "
                    "attributed to a process. Try running with elevated permissions.",
                    fg="yellow",
                )
            )
            print_rows(rows, show_protocol=show_protocol)
            return
        picked = select_row(
            rows,
            rescan=lambda show_paths: scan_ports(
                collect_paths=show_paths, cache=cache, protocol=protocol
            ),
            # CPU-only: skips the per-process name/owner reads a full scan repeats
            refresh_cpu=lambda: _sample_cpu(cache),
            project=project,
            show_paths=show_paths,
            sort=sort,
            show_protocol=show_protocol,
        )
        if picked is None:
            print_cancelled()
            return
        if isinstance(picked, CustomPortRequest):
            # Clear and re-show banner so the "Select a port to kill" prompt doesn't persist
            click.clear()
            print_banner(subtitle)
            port = prompt_custom_port()
            if port is None:
                # Esc/Ctrl+C in the custom-port prompt returns to the interactive list
                click.clear()
                print_banner(subtitle)
                continue
            # a `p` rescan inside the picker made the loop's rows stale, so look the
            # typed port up against a current scan instead of possibly-dead pids
            rows = scan_ports(cache=cache, protocol=protocol)
            row = resolve_port(rows, port, protocol)
            if row is None:
                # resolve_port already printed the reason; keep it visible above the next list
                continue
            picked_rows = [row]
        else:
            picked_rows = picked
        # fresh screen for the kill stage: banner, warning (if any), then the confirm prompt
        click.clear()
        print_banner(subtitle)
        protected = [row for row in picked_rows if is_protected_row(row)]
        if protected:
            # refuse the whole batch: a partial kill here would be a surprise
            for row in protected:
                for warning in protection_warnings(row):
                    click.echo(click.style(warning, fg="yellow"))
            confirm_exit_to_interactive()
            # the exit prompt shouldn't linger above the next list
            click.clear()
            print_banner(subtitle)
            continue
        confirmed = confirm_kill(picked_rows)
        if confirmed is None:
            print_cancelled()
            return
        result = kill_rows(picked_rows, force=force) if confirmed else None
        # refresh the screen so the confirm/warning lines don't linger above the next list
        click.clear()
        print_banner(subtitle)
        if result:
            click.echo(click.style(result.message, fg=result.color))


def list_plain(
    show_paths: bool = False,
    project: Path | None = None,
    as_json: bool = False,
    sort: str = "port",
    protocol: str = "tcp",
) -> None:
    rows = scan_ports(collect_paths=show_paths, protocol=protocol)
    show_protocol = protocol == "all"
    if _LAST_SCAN_PARTIAL:
        # before the table, and on stderr when stdout is a JSON document
        click.echo(click.style(PARTIAL_SCAN_NOTE, fg="yellow"), err=as_json)
    if not rows:
        if as_json:
            click.echo("[]")
        else:
            click.echo(click.style(_empty_scan_message(protocol), fg="yellow"))
        return
    note = ""
    if project is not None:
        matching = [row for row in rows if in_project(row, project)]
        if matching:
            rows = matching
            note = "[project]"
        else:
            # fail open, and say so rather than print a table that silently ignored the flag;
            # in JSON mode it goes to stderr so stdout stays parseable
            click.echo(
                click.style(
                    "No listening process belongs to this project; showing all ports.",
                    fg="yellow",
                ),
                err=as_json,
            )
    rows = sort_rows(rows, sort)
    if as_json:
        click.echo(
            json.dumps([row_payload(row, show_paths, show_protocol) for row in rows], indent=2)
        )
        return
    print_rows(rows, show_paths, note, show_protocol)


def run(
    subtitle: str,
    project: Path | None = None,
    show_paths: bool = False,
    sort: str = "port",
    protocol: str = "tcp",
    force: bool = False,
) -> None:
    if sys.stdin.isatty() and sys.stdout.isatty():
        interactive_tui(
            subtitle,
            project=project,
            show_paths=show_paths,
            sort=sort,
            protocol=protocol,
            force=force,
        )
    else:
        print_banner(subtitle)
        list_plain(show_paths=show_paths, project=project, sort=sort, protocol=protocol)


def _port_is_free(port: int, protocol: str = "tcp") -> bool:
    """Whether `port` can be bound on loopback right now.

    The fallback for platforms that refuse the socket table to an unprivileged process. Asking
    "can I bind it" rather than "can I connect to it" creates no connections, so repeated polls
    cannot fill a listener's accept backlog and turn a busy port into a refused one. It answers
    for a listener on `0.0.0.0` or `127.0.0.1`; a server bound to a single non-loopback address
    would read as free, which is the price of asking without privileges. The socket type
    follows the protocol: a UDP listener holds a datagram socket, so a stream bind would
    succeed right beside it.
    """
    socktype = socket.SOCK_STREAM if protocol == "tcp" else socket.SOCK_DGRAM
    probe = socket.socket(socket.AF_INET, socktype)
    try:
        probe.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _port_is_listening(port: int, protocol: str = "tcp") -> bool:
    """Whether anything is listening on `port` right now.

    Deliberately not collect_listening_ports(): that primes a CPU sample per pid with a ~100ms
    sleep and reads name/username for every listener, so a wait loop built on it pays ~0.6s an
    iteration for an answer the socket table gives in about a millisecond.
    """
    try:
        for conn in psutil.net_connections(kind=protocol):
            if getattr(conn.laddr, "port", None) != port:
                continue
            if protocol == "tcp":
                if conn.status == psutil.CONN_LISTEN:
                    return True
            elif not conn.raddr:  # a connected UDP socket is a client, not a listener
                return True
        return False
    except psutil.AccessDenied:
        # macOS refuses the table unless every connection is root-owned - psutil says so
        # outright and does not swallow it - so ask the port itself instead of failing the wait.
        return not _port_is_free(port, protocol)


def _clear_progress() -> None:
    click.echo("\r" + " " * 64 + "\r", nl=False)


def wait_for_port(
    port: int,
    timeout: float | None = None,
    kill: bool = False,
    protocol: str = "tcp",
    force: bool = False,
) -> int:
    """Block until `port` stops listening, then report through the exit code.

    The wait is observational: nothing is bound, reserved or held, and the only thing blocked
    is this process. Progress is drawn only on a terminal, so a pipe captures silence.
    """
    if kill and _port_is_listening(port, protocol):
        row = resolve_port(scan_ports(), port, protocol)
        if row is not None:
            result = kill_row(row, force=force)
            click.echo(click.style(result.message, fg=result.color))
            if result.exit_code == EXIT_BLOCKED:
                # protected or permission-denied: waiting cannot free it, so say so now
                # rather than sit until the deadline
                return EXIT_BLOCKED

    interactive = sys.stdout.isatty()
    started = monotonic()
    deadline = None if timeout is None else started + timeout
    frame = 0
    while _port_is_listening(port, protocol):
        if deadline is not None and monotonic() >= deadline:
            if interactive:
                _clear_progress()
            return EXIT_TIMEOUT
        if interactive:
            spin = _SPINNER[frame % len(_SPINNER)]
            click.echo(
                f"\r{spin} waiting for port {port} to free ({monotonic() - started:.0f}s)",
                nl=False,
            )
            frame += 1
        sleep(WAIT_POLL_INTERVAL)
    if interactive:
        _clear_progress()
    return EXIT_OK


def kill_port_flow(port: int, assume_yes: bool, protocol: str = "tcp", force: bool = False) -> int:
    """Kill `port`; return the process exit code for the outcome."""
    print_banner(f"Kill process on port {port}")
    row = resolve_port(scan_ports(protocol=protocol), port, protocol)
    if row is None:
        return EXIT_NOTHING
    if is_protected_row(row):
        for warning in protection_warnings(row):
            click.echo(click.style(warning, fg="yellow"))
        if is_system_process(row):
            refusal = f"Port {port}: refusing to kill a system-level process"
        else:
            refusal = f"Port {port}: refusing to kill a process protected by your config"
        click.echo(click.style(refusal, fg="yellow"))
        return EXIT_BLOCKED
    if not assume_yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            click.echo(
                click.style(
                    f"Port {port}: confirmation needs a terminal; use -y to bypass", fg="yellow"
                )
            )
            return EXIT_BLOCKED
        if confirm_kill([row]) is not True:
            print_cancelled()
            return EXIT_BLOCKED
    result = kill_row(row, force=force)
    click.echo(click.style(result.message, fg=result.color))
    return result.exit_code


@click.command(
    context_settings={"ignore_unknown_options": False},
)
@click.version_option(version=_version(), prog_name="pkport")
@click.option(
    "--list",
    "-l",
    "list_",
    is_flag=True,
    help="List all listening TCP ports with their owning process.",
)
@click.option(
    "--filter-cwd",
    is_flag=True,
    help="Keep only processes whose executable or working directory is in this project.",
)
@click.option("--paths", is_flag=True, help="Include each process's executable path.")
@click.option(
    "--protocol",
    "protocol",
    type=click.Choice(PROTOCOLS, case_sensitive=False),
    default="tcp",
    show_default=True,
    help="Socket type to scan: tcp, udp, or all. UDP has no listening state, so connected "
    "client sockets are left out. --kill and --wait need one protocol, not all.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print the listing as JSON, always taking the non-interactive path.",
)
@click.option(
    "--sort",
    "sort_key",
    type=click.Choice(SORT_KEYS, case_sensitive=False),
    default="port",
    show_default=True,
    help="Order the listing, and the picker's initial order.",
)
@click.option(
    "--wait",
    "wait_port",
    type=click.IntRange(1, 65535),
    help="Block until nothing is listening on PORT, then exit 0.",
)
@click.option(
    "--timeout",
    "wait_timeout",
    type=click.FloatRange(min=0),
    help="Give up waiting after N seconds (with --wait); exits 3.",
)
@click.option(
    "--kill",
    "-k",
    type=click.IntRange(1, 65535),
    help="Kill the TCP process listening on PORT.",
)
@click.option("-y", "--yes", is_flag=True, help="Skip the confirmation prompt.")
@click.option(
    "--force",
    "force",
    is_flag=True,
    help="After the grace period, escalate survivors to kill(). No cleanup runs.",
)
@click.pass_context
def main(
    ctx,
    list_,
    kill,
    yes,
    filter_cwd,
    paths,
    as_json,
    sort_key,
    wait_port,
    wait_timeout,
    protocol,
    force,
):
    """Discover and kill dev server ports"""
    project = project_root() if filter_cwd else None
    if wait_timeout is not None and wait_port is None:
        raise click.UsageError("--timeout only applies to --wait")
    if force and (list_ or as_json or (wait_port is not None and kill is None)):
        raise click.UsageError(
            "--force only applies to killing: -k, --wait --kill, or the interactive picker"
        )
    if protocol == "all" and (kill is not None or wait_port is not None):
        # a port number is not an identity across protocols: tcp/8080 and udp/8080 can be
        # two different processes, and guessing which one to act on is not ours to do
        raise click.UsageError("--kill and --wait need one protocol: use --protocol tcp or udp")
    if wait_port is not None:
        if list_ or as_json:
            raise click.UsageError("--wait does not combine with the listing")
        # the issue's "kill then wait". --kill already takes a PORT here, so the combination is
        # `--wait P --kill P` rather than a boolean modifier; any other pair kills then waits.
        if kill is not None:
            code = kill_port_flow(kill, yes, protocol=protocol, force=force)
            if kill == wait_port and code != EXIT_OK:
                ctx.exit(code)  # could not free it, so waiting would only time out
        ctx.exit(wait_for_port(wait_port, wait_timeout, protocol=protocol, force=force))
    if as_json and kill is not None:
        raise click.UsageError("--json describes the listing; -k reports through its exit code")
    if list_ or as_json:
        if not as_json:
            print_banner(f"Listening {_protocol_label(protocol)} ports")
        list_plain(
            show_paths=paths, project=project, as_json=as_json, sort=sort_key, protocol=protocol
        )
        ctx.exit()
    if kill is not None:
        ctx.exit(kill_port_flow(kill, yes, protocol=protocol, force=force))
    run(
        "Discover and kill dev server ports",
        project=project,
        show_paths=paths,
        sort=sort_key,
        protocol=protocol,
        force=force,
    )


if __name__ == "__main__":
    # pylint: disable=no-value-for-parameter
    # Click injects `ctx` via @click.pass_context at runtime
    main()
