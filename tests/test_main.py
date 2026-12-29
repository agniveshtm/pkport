import io
import json
import os
import socket

# only to name TimeoutExpired; no process is ever started here
import subprocess  # nosec B404
import sys
import threading
import time
from types import SimpleNamespace

import click
import psutil
import pytest
import questionary
from click.testing import CliRunner
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.plain_text import PlainTextOutput
from questionary.prompts.common import InquirerControl

from pkport.main import (
    CUSTOM_PORT_REQUEST,
    DOCKER_CACHE_TTL,
    EXIT_BLOCKED,
    EXIT_NOTHING,
    EXIT_OK,
    EXIT_TIMEOUT,
    PARTIAL_SCAN_NOTE,
    KillResult,
    PortRow,
    ProcCache,
    ProcessRow,
    _belongs_to_project,
    _empty_scan_message,
    _install_refresh,
    _lsof_path,
    _matches_query,
    _parse_docker_ps,
    _parse_lsof_sockets,
    _port_is_listening,
    _published_ports,
    _record_refresh_failure,
    _sample_cpu,
    _search_box_tokens,
    _version,
    annotate_containers,
    apply_cpu_update,
    collect_listening_ports,
    config_warning,
    docker_containers,
    format_header,
    format_row,
    group_by_process,
    in_project,
    interactive_tui,
    is_protected_row,
    is_system_process,
    is_user_protected,
    kill_row,
    kill_rows,
    list_plain,
    main,
    project_root,
    protection,
    protection_warnings,
    resolve_port,
    row_payload,
    row_ports,
    scan_ports,
    select_row,
    sort_rows,
    system_warning,
    validate_port,
    wait_for_port,
)
from pkport.ui import HINT


@pytest.fixture(autouse=True)
def _no_cpu_wait(monkeypatch):
    """The CPU column needs a real interval; tests don't have to pay it."""
    monkeypatch.setattr("pkport.main.CPU_SAMPLE_INTERVAL", 0)


@pytest.fixture(autouse=True)
def _reset_container_cache():
    """The port->container map is process-wide; a stale one would leak between tests."""
    import pkport.main as module

    module._CONTAINER_CACHE = None
    yield
    module._CONTAINER_CACHE = None


@pytest.fixture(autouse=True)
def _reset_scan_partial():
    """Whether the socket table was refused is process-wide too, and set by every scan."""
    import pkport.main as module

    module._LAST_SCAN_PARTIAL = False
    yield
    module._LAST_SCAN_PARTIAL = False


@pytest.fixture(autouse=True)
def _empty_user_config(monkeypatch, tmp_path):
    """The user config is read once and lives under XDG_CONFIG_HOME; give every test its own
    empty one so a developer's real protect list can never leak into the suite."""
    import pkport.main as module

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    module._PROTECTION = None
    yield
    module._PROTECTION = None


def _write_config(tmp_path, text):
    """Write a config at the path the autouse fixture points XDG_CONFIG_HOME at."""
    path = tmp_path / "pkport" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    import pkport.main as module

    module._PROTECTION = None  # the cache is read-once; a fresh file needs a fresh read
    return path


def _conn(port, pid, status=None, raddr=()):
    return SimpleNamespace(
        status=status if status is not None else psutil.CONN_LISTEN,
        laddr=SimpleNamespace(port=port),
        raddr=raddr,
        pid=pid,
    )


def _udp_conn(port, pid, raddr=()):
    """A UDP socket: no listening state, so the peer address is the only signal there is."""
    return _conn(port, pid, status=psutil.CONN_NONE, raddr=raddr)


class _FakeProcess:
    def __init__(
        self,
        pid,
        name=None,
        exe=None,
        terminate_raises=None,
        user=None,
        cpu: float | Exception = 0.0,
        kill_raises=None,
    ):
        self.pid = pid
        self._name = name
        self._exe = exe
        self._terminate_raises = terminate_raises
        self._user = user
        self._cpu = cpu
        self._kill_raises = kill_raises
        self.kill_calls = 0

    def name(self):
        if self._name is None:
            return f"proc-{self.pid}"
        if isinstance(self._name, Exception):
            raise self._name
        return self._name

    def exe(self):
        if self._exe is None:
            return f"C:\\fake\\proc-{self.pid}.exe"
        if isinstance(self._exe, Exception):
            raise self._exe
        return self._exe

    def username(self):
        if self._user is None:
            return f"user-{self.pid}"
        if isinstance(self._user, Exception):
            raise self._user
        return self._user

    def cpu_percent(self):
        if isinstance(self._cpu, Exception):
            raise self._cpu
        return self._cpu

    def terminate(self):
        if self._terminate_raises is not None:
            raise self._terminate_raises

    def kill(self):
        self.kill_calls += 1
        if self._kill_raises is not None:
            raise self._kill_raises


class _TrackingProcess(_FakeProcess):
    """Records terminate() calls; used to assert the protection check fires first."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.terminated = 0

    def terminate(self):
        self.terminated += 1
        super().terminate()


class _RecycledProcess(_FakeProcess):
    """Answers successive name() reads from a list: the PID was recycled between checks."""

    def __init__(self, pid, names):
        super().__init__(pid)
        self._names = list(names)

    def name(self):
        return self._names.pop(0) if len(self._names) > 1 else self._names[0]


def _check(condition, message):
    if not condition:
        raise AssertionError(message)


def _title(choice) -> str:
    """Choice.title is str | FormattedText; pkport only ever sets a plain string."""
    title = choice.title
    return title if isinstance(title, str) else ""


def _stub_collector(monkeypatch, rows):
    """Point the scan at `rows`: list_plain and the CLI read collect_listening_ports."""
    monkeypatch.setattr(
        "pkport.main.collect_listening_ports",
        lambda collect_paths=False, cache=None, protocol="tcp": rows,
    )


def _capture_echo(monkeypatch):
    """Capture every line click.echo prints, and return the list that collects them."""
    lines = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg="", **kwargs: lines.append(msg))
    return lines


def _stub_kill_row_process(monkeypatch, *, survives: bool = False) -> _FakeProcess:
    """Fake PID 123 behind kill_row; wait_procs reports it gone, or still alive."""
    proc = _FakeProcess(123)
    gone, alive = ([], [proc]) if survives else ([proc], [])
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda procs, timeout=2: (gone, alive))
    return proc


def _stub_survivor_process(monkeypatch, proc: _FakeProcess | None = None) -> _FakeProcess:
    """Fake PID 123 that ignores terminate(): wait_procs only sees it gone after kill()."""
    proc = proc if proc is not None else _FakeProcess(123)

    def wait_procs(procs, timeout=2):
        gone = [p for p in procs if getattr(p, "kill_calls", 0)]
        alive = [p for p in procs if not getattr(p, "kill_calls", 0)]
        return gone, alive

    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", wait_procs)
    return proc


def test_collect_listening_ports_normal(monkeypatch):
    conns = [
        _conn(8080, 123),
        _conn(3000, 456),
    ]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports()

    _check([r.port for r in rows] == [3000, 8080], "expected sorted ports [3000, 8080]")
    _check(rows[0].pids == {456}, "expected row[0] pids {456}")
    _check(rows[0].names == {"proc-456"}, "expected row[0] names {'proc-456'}")
    _check(rows[0].users == {"user-456"}, "expected row[0] users {'user-456'}")
    _check(rows[0].cpu == 0.0, f"expected a zero CPU sample, got: {rows[0].cpu!r}")
    _check(rows[1].pids == {123}, "expected row[1] pids {123}")
    _check(rows[1].names == {"proc-123"}, "expected row[1] names {'proc-123'}")
    _check(rows[1].users == {"user-123"}, "expected row[1] users {'user-123'}")


def test_collect_listening_ports_skips_none_pid(monkeypatch):
    conns = [_conn(8080, None)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports()

    _check(len(rows) == 1, "expected exactly 1 row")
    _check(rows[0].port == 8080, "expected port 8080")
    _check(rows[0].pids == set(), "expected empty pids")
    _check(rows[0].names == set(), "expected empty names")
    _check(rows[0].users == set(), "expected empty users")
    _check(rows[0].cpu is None, f"expected unknown CPU, got: {rows[0].cpu!r}")


def test_collect_listening_ports_collects_cpu(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: _FakeProcess(pid, cpu=7.5))

    rows = collect_listening_ports()

    _check(rows[0].cpu == 7.5, f"expected CPU 7.5, got: {rows[0].cpu!r}")


def test_collect_listening_ports_sums_cpu_across_pids(monkeypatch):
    conns = [_conn(8080, 123), _conn(8080, 456)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr(
        "pkport.main.psutil.Process", lambda pid: _FakeProcess(pid, cpu=2.5 if pid == 123 else 3.0)
    )

    rows = collect_listening_ports()

    _check(rows[0].pids == {123, 456}, "expected both pids on one row")
    _check(rows[0].cpu == 5.5, f"expected summed CPU 5.5, got: {rows[0].cpu!r}")


def test_collect_listening_ports_handles_cpu_access_denied(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _FakeProcess(pid, cpu=psutil.AccessDenied(pid=pid)),
    )

    rows = collect_listening_ports()

    _check(rows[0].cpu is None, f"expected unknown CPU, got: {rows[0].cpu!r}")
    _check(rows[0].names == {"proc-123"}, "expected the name to survive a blocked CPU read")


def test_collect_listening_ports_handles_username_access_denied(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _FakeProcess(pid, user=psutil.AccessDenied(pid=pid)),
    )

    rows = collect_listening_ports()

    _check(rows[0].users == set(), "expected empty users")
    _check(rows[0].names == {"proc-123"}, "expected the name to survive a blocked user read")


def test_collect_listening_ports_handles_access_denied(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _FakeProcess(pid, name=psutil.AccessDenied(pid=123)),
    )

    rows = collect_listening_ports()

    _check(len(rows) == 1, "expected exactly 1 row")
    _check(rows[0].pids == {123}, "expected pids {123}")
    _check(rows[0].names == set(), "expected empty names")


def test_collect_listening_ports_handles_no_such_process(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _FakeProcess(pid, name=psutil.NoSuchProcess(pid=123)),
    )

    rows = collect_listening_ports()

    _check(len(rows) == 1, "expected exactly 1 row")
    _check(rows[0].pids == {123}, "expected pids {123}")
    _check(rows[0].names == set(), "expected empty names")


def test_collect_listening_ports_skips_exe_by_default(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports()

    _check(rows[0].names == {"proc-123"}, "expected process name collected")
    _check(rows[0].paths == set(), "expected no paths when not requested")


def test_collect_listening_ports_collects_paths(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports(collect_paths=True)

    _check(
        rows[0].paths == {r"C:\fake\proc-123.exe"},
        f"expected executable path, got: {rows[0].paths!r}",
    )


def test_collect_listening_ports_handles_exe_access_denied(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _FakeProcess(pid, name=f"proc-{pid}", exe=psutil.AccessDenied(pid=123)),
    )

    rows = collect_listening_ports(collect_paths=True)

    _check(rows[0].pids == {123}, "expected pids {123}")
    _check(rows[0].names == {"proc-123"}, "expected name retained")
    _check(rows[0].paths == set(), "expected empty paths")


def _table_refused(kind="tcp"):
    """The macOS shape: psutil raises instead of returning a partial table."""
    raise psutil.AccessDenied(pid=1)


def _lsof_output(*lines: str) -> SimpleNamespace:
    return SimpleNamespace(returncode=0, stdout="".join(f"{line}\n" for line in lines))


def test_collect_listening_ports_falls_back_to_lsof_when_the_table_is_denied(monkeypatch):
    import pkport.main as module

    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return _lsof_output("p123", "n*:3000", "p456", "n[::1]:8080")

    monkeypatch.setattr("pkport.main.psutil.net_connections", _table_refused)
    monkeypatch.setattr("pkport.main.subprocess.run", fake_run)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports()

    _check(
        [row.port for row in rows] == [3000, 8080],
        f"expected the lsof ports, got: {[row.port for row in rows]!r}",
    )
    _check(rows[0].pids == {123}, f"expected pid 123 on 3000, got: {rows[0].pids!r}")
    _check(rows[1].pids == {456}, f"expected pid 456 on 8080, got: {rows[1].pids!r}")
    _check(
        rows[0].names == {"proc-123"},
        f"expected the name read through psutil, got: {rows[0].names!r}",
    )
    _check(module._LAST_SCAN_PARTIAL is True, "expected a refused table to flag the scan")
    _check(len(calls) == 1, f"expected exactly one lsof call, got: {calls!r}")
    argv, kwargs = calls[0]
    # the command word is a literal, so a scanner can follow it and the spawn cannot be
    # steered by anything that got into the resolved path
    _check(argv[0] == "lsof", f"expected a literal argv[0], got: {argv!r}")
    # without -sTCP:LISTEN every established connection would arrive as a row
    _check("-sTCP:LISTEN" in argv, f"expected the listener filter, got: {argv!r}")
    _check("-nP" in argv, f"expected numeric addresses, got: {argv!r}")
    # the child gets a PATH with /usr/sbin on it, or a literal name cannot be found on a
    # host whose own PATH lacks it
    _check(
        "/usr/sbin" in kwargs.get("env", {}).get("PATH", ""),
        f"expected the spawn to inherit the extended PATH, got: {kwargs.get('env')!r}",
    )


def test_a_readable_table_is_not_flagged_partial_and_never_shells_out(monkeypatch):
    import pkport.main as module

    module._LAST_SCAN_PARTIAL = True  # left over from an earlier refusal; the scan clears it
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": [_conn(8080, 123)])
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    def refuse(*args, **kwargs):
        raise AssertionError("lsof must not run when the socket table reads")

    monkeypatch.setattr("pkport.main.subprocess.run", refuse)

    rows = collect_listening_ports()

    _check([row.port for row in rows] == [8080], f"expected the psutil row, got: {rows!r}")
    _check(module._LAST_SCAN_PARTIAL is False, "a readable table must clear the partial flag")


def test_a_denied_table_without_lsof_returns_an_empty_list(monkeypatch):
    import pkport.main as module

    monkeypatch.setattr("pkport.main.psutil.net_connections", _table_refused)

    def missing(argv, **kwargs):
        raise FileNotFoundError("lsof")

    monkeypatch.setattr("pkport.main.subprocess.run", missing)

    rows = collect_listening_ports()

    _check(rows == [], f"expected no rows, got: {rows!r}")
    _check(module._LAST_SCAN_PARTIAL is True, "expected the scan to stay flagged partial")


def test_a_broken_lsof_does_not_break_the_scan(monkeypatch):
    import pkport.main as module

    monkeypatch.setattr("pkport.main.psutil.net_connections", _table_refused)

    def timed_out(argv, **kwargs):
        # TimeoutError is an OSError; the handler catches both that and SubprocessError
        raise TimeoutError("lsof did not answer in time")

    monkeypatch.setattr("pkport.main.subprocess.run", timed_out)

    rows = collect_listening_ports()

    _check(rows == [], f"expected no rows, got: {rows!r}")
    _check(module._LAST_SCAN_PARTIAL is True, "a timed-out fallback is still a partial scan")


@pytest.mark.parametrize(
    ("returncode", "stdout"),
    [
        (1, ""),  # "no matching file": an answer, and an empty one
        (2, "p123\nn*:3000\n"),  # lsof's own error: never parsed
    ],
)
def test_lsof_returns_no_rows_from_a_non_zero_run(monkeypatch, returncode, stdout):
    monkeypatch.setattr("pkport.main.psutil.net_connections", _table_refused)
    monkeypatch.setattr(
        "pkport.main.subprocess.run",
        lambda argv, **kwargs: SimpleNamespace(returncode=returncode, stdout=stdout),
    )

    rows = collect_listening_ports()

    _check(rows == [], f"expected no rows for exit {returncode}, got: {rows!r}")


def test_parse_lsof_sockets_reads_every_address_form():
    stdout = "p123\nn*:8080\nn[::1]:443\nn127.0.0.1:3000\n"

    sockets = _parse_lsof_sockets(stdout)

    _check(
        sockets == [(8080, 123), (443, 123), (3000, 123)],
        f"expected all three addresses against pid 123, got: {sockets!r}",
    )


def test_parse_lsof_sockets_keeps_an_unattributed_socket():
    # a socket with no `p` block belongs to no process; anything not p or n is ignored
    stdout = "n*:9\ncnode\np42\nn*:1\nfx\n"

    sockets = _parse_lsof_sockets(stdout)

    _check(
        sockets == [(9, None), (1, 42)],
        f"expected an unattributed socket then an attributed one, got: {sockets!r}",
    )


def test_lsof_path_adds_the_standard_directories(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/local/bin")

    _check(
        _lsof_path().split(os.pathsep) == ["/usr/local/bin", "/usr/sbin", "/usr/bin"],
        f"expected the standard directories appended, got: {_lsof_path()!r}",
    )


def test_lsof_path_does_not_duplicate_a_directory_already_on_path(monkeypatch):
    original = os.pathsep.join(["/usr/sbin", "/opt/bin", "/usr/bin"])
    monkeypatch.setenv("PATH", original)

    _check(_lsof_path() == original, f"expected PATH unchanged, got: {_lsof_path()!r}")


def test_list_plain_warns_that_the_list_may_be_incomplete(monkeypatch):
    import pkport.main as module

    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **kwargs: [])
    monkeypatch.setattr(module, "_LAST_SCAN_PARTIAL", True)
    lines = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg, **kwargs: lines.append(msg))

    list_plain()

    _check(
        any(PARTIAL_SCAN_NOTE in line for line in lines),
        f"expected the partial-list warning, got: {lines!r}",
    )
    _check(
        not any("No TCP ports are being listened on" in line for line in lines),
        f"a refused table is not the same as an idle machine, got: {lines!r}",
    )


def test_list_plain_keeps_the_json_document_parseable(monkeypatch, capsys):
    import pkport.main as module

    rows = [PortRow(port=8080, pids={123}, names={"python"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **kwargs: rows)
    monkeypatch.setattr(module, "_LAST_SCAN_PARTIAL", True)

    list_plain(as_json=True)

    captured = capsys.readouterr()
    _check(
        json.loads(captured.out) == [row_payload(rows[0])],
        f"stdout must stay JSON: {captured.out!r}",
    )
    _check(
        PARTIAL_SCAN_NOTE in captured.err, f"expected the warning on stderr, got: {captured.err!r}"
    )


def test_list_plain_says_nothing_extra_when_the_table_reads(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"python"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **kwargs: rows)
    lines = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg, **kwargs: lines.append(msg))

    list_plain()

    _check(
        not any(PARTIAL_SCAN_NOTE in line for line in lines),
        f"expected no warning when the table reads, got: {lines!r}",
    )


@pytest.mark.parametrize(("partial", "expected"), [(True, True), (False, False)])
def test_the_picker_header_flags_a_partial_scan(monkeypatch, partial, expected):
    import pkport.main as module

    monkeypatch.setattr(module, "_LAST_SCAN_PARTIAL", partial)
    rows = [PortRow(port=8080, pids={123}, names={"python"}, users={"agniv"}, cpu=0.0)]

    _, choices = _drive_select_row(monkeypatch, "q", rows)

    _check(isinstance(choices[0], questionary.Separator), "expected the header to be first")
    header = _title(choices[0])
    _check(
        ("partial list" in header) is expected,
        f"expected partial={partial} to {'add' if expected else 'leave out'} the header "
        f"warning, got: {header!r}",
    )


def test_format_row_hides_paths_by_default():
    row = PortRow(port=8828, pids={29272}, names={"Code.exe"}, paths={"C:\\Code.exe"})

    label = format_row(row)

    _check(
        "8828" in label and "29272" in label and "Code.exe" in label, f"unexpected label: {label!r}"
    )
    _check("C:\\Code.exe" not in label, f"path should be hidden, got: {label!r}")


def test_format_row_shows_paths_when_enabled():
    row = PortRow(port=8828, pids={29272}, names={"Code.exe"}, paths={"C:\\Code.exe"})

    label = format_row(row, show_paths=True)

    _check("C:\\Code.exe" in label, f"expected path in label, got: {label!r}")
    head, _, _ = label.partition("C:\\Code.exe")
    _check(head.endswith(" "), f"expected a gap before the path, got: {label!r}")


def test_format_header_lists_every_column():
    header = format_header()

    for label in ("PORT", "PID", "PROCESS", "USER", "CPU"):
        _check(label in header, f"expected {label} in header, got: {header!r}")
    _check("PATH" not in header, f"path should be hidden, got: {header!r}")
    order = [header.index(label) for label in ("PORT", "PID", "PROCESS", "USER", "CPU")]
    _check(order == sorted(order), f"expected PORT PID PROCESS USER CPU order, got: {header!r}")


def test_format_header_grows_with_path_column():
    header = format_header(show_paths=True)

    _check(header.endswith("PATH"), f"expected PATH as the last column, got: {header!r}")


def test_format_header_aligns_with_rows():
    row = PortRow(port=8828, pids={29272}, names={"Code.exe"}, users={"agniv"}, cpu=1.0)

    header = format_header()
    line = format_row(row)

    _check(len(header) == len(line), f"expected equal widths, got header={header!r} row={line!r}")
    _check(
        header.index("USER") == line.index("agniv"),
        f"expected USER header above the value, got header={header!r} row={line!r}",
    )
    _check(header.endswith("CPU"), f"expected CPU as the last column, got: {header!r}")
    _check(line.endswith("1.0%"), f"expected the CPU value last, got: {line!r}")


def test_format_row_unknown_user_and_cpu():
    row = PortRow(port=8828, pids={29272}, names={"Code.exe"})

    line = format_row(row)

    _check(line.count("?") == 2, f"expected '?' for both user and CPU, got: {line!r}")


def test_format_row_renders_zero_cpu_as_zero():
    row = PortRow(port=8828, pids={29272}, names={"Code.exe"}, users={"agniv"}, cpu=0.0)

    line = format_row(row)

    _check("0.0%" in line, f"expected an explicit 0.0%, got: {line!r}")
    _check("?" not in line, f"0.0 CPU is known, not unknown, got: {line!r}")


# A clipboard write and a title set - the two effects a hostile process name aims for.
OSC = "\x1b]52;c;Zm9v\x07"


def test_format_row_strips_control_characters_from_every_field():
    row = PortRow(
        port=8080,
        pids={123},
        names={f"node{OSC}"},
        users={"agniv\x1b[31m"},
        paths={"/srv/\x1b[2Jrun"},
        containers={f"web{OSC}"},
        cpu=0.0,
    )

    line = format_row(row, show_paths=True)

    _check("\x1b" not in line and "\x07" not in line, f"control bytes reached the row: {line!r}")
    _check("node" in line and "web" in line, f"expected the names to survive: {line!r}")
    _check("/srv/" in line, f"expected the path to survive: {line!r}")


def test_a_control_character_costs_exactly_one_column():
    dirty = PortRow(port=8080, pids={1}, names={"ab\x1bcd"}, users={"u"}, cpu=0.0)
    clean = PortRow(port=8080, pids={1}, names={"ab?cd"}, users={"u"}, cpu=0.0)

    _check(
        format_row(dirty) == format_row(clean),
        f"a replaced byte must hold its column: {format_row(dirty)!r} vs {format_row(clean)!r}",
    )


def test_system_warning_strips_control_characters():
    row = PortRow(port=8080, pids={4}, names={"systemd", f"evil{OSC}"})

    warning = system_warning(row)

    _check(
        "\x1b" not in warning and "\x07" not in warning, f"control bytes reached it: {warning!r}"
    )
    _check("systemd" in warning, f"expected the system name to survive: {warning!r}")


def test_kill_row_message_strips_control_characters(monkeypatch):
    row = PortRow(port=8080, pids={123}, names={f"node{OSC}"})
    proc = _FakeProcess(123)
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda procs, timeout=2: ([proc], []))

    result = kill_row(row)

    _check("Killed" in result.message, f"expected a kill message, got: {result.message!r}")
    _check("\x1b" not in result.message, f"control bytes reached the message: {result.message!r}")


def test_the_picker_shows_the_sanitised_name(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={f"node{OSC}"}, users={"agniv"}, cpu=0.0)]

    _, choices = _drive_select_row(monkeypatch, "q", rows)

    titles = [_title(choice) for choice in _rows_of(choices)]
    _check(titles, "expected a row choice")
    _check(
        all("\x1b" not in title for title in titles),
        f"control bytes reached the picker: {titles!r}",
    )


def test_json_keeps_the_raw_name():
    """Only the terminal is escaped for: `--json` is not a terminal."""
    row = PortRow(port=8080, pids={123}, names={f"node{OSC}"})

    _check(
        row_payload(row)["names"] == [f"node{OSC}"],
        f"expected the raw name in the payload, got: {row_payload(row)['names']!r}",
    )


def test_is_system_process_low_pid_is_system_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    row = PortRow(port=8080, pids={4}, names={"myapp"})

    _check(is_system_process(row), "expected PID 4 to be system-level on Windows")


def test_is_system_process_low_pid_not_system_on_non_windows(monkeypatch):
    # low PIDs (even 1) are not system-owned outside Windows, e.g. a container's PID 1
    monkeypatch.setattr(sys, "platform", "linux")
    row = PortRow(port=8080, pids={1}, names={"myapp"})

    _check(not is_system_process(row), "expected PID 1 to be safe on non-Windows")


def test_validate_port():
    _check(validate_port("8080") is True, "expected a valid port to pass")
    _check(validate_port("1") is True, "expected port 1 to pass")
    _check(validate_port("65535") is True, "expected port 65535 to pass")
    _check(isinstance(validate_port("abc"), str), "expected non-numeric to fail")
    _check(isinstance(validate_port("0"), str), "expected port 0 to fail")
    _check(isinstance(validate_port("65536"), str), "expected port 65536 to fail")
    _check(isinstance(validate_port(""), str), "expected empty input to fail")


def test_validate_port_unicode_digit_does_not_crash():
    # "²".isdigit() is True but int("²") raises ValueError
    _check(
        isinstance(validate_port("\u00b2"), str), "expected superscript digit to fail gracefully"
    )
    # int() parses full-width digits, but only ASCII base-10 digits are accepted
    _check(isinstance(validate_port("\uff11\uff12"), str), "expected full-width digits to fail")


def _record_echo(monkeypatch):
    messages = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg, **kwargs: messages.append(msg))
    return messages


def test_resolve_port_found():
    rows = [PortRow(port=8080, pids={123}, names={"python"})]

    row = resolve_port(rows, 8080)

    _check(row is rows[0], f"expected the matching row, got: {row!r}")


def test_resolve_port_not_listening(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"python"})]
    messages = _record_echo(monkeypatch)

    row = resolve_port(rows, 9999)

    _check(row is None, f"expected None, got: {row!r}")
    _check(
        any("no TCP process is listening" in m for m in messages),
        f"expected a warning, got: {messages!r}",
    )


def test_resolve_port_no_pid(monkeypatch):
    rows = [PortRow(port=8080)]
    messages = _record_echo(monkeypatch)

    row = resolve_port(rows, 8080)

    _check(row is None, f"expected None, got: {row!r}")
    _check(
        any("no process could be identified" in m for m in messages),
        f"expected a warning, got: {messages!r}",
    )


def test_list_plain_with_paths(monkeypatch):
    rows = [
        PortRow(port=3000, pids={456}, names={"node"}, paths={r"C:\node.exe"}),
        PortRow(port=8080, pids={123}, names={"python"}, paths={r"C:\python.exe"}),
    ]
    _stub_collector(monkeypatch, rows)
    lines = _capture_echo(monkeypatch)

    list_plain(show_paths=True)

    _check(any("PATH" in m for m in lines), f"expected a PATH header, got: {lines!r}")
    _check(
        any(r"C:\node.exe" in m for m in lines) and any(r"C:\python.exe" in m for m in lines),
        f"expected paths in output, got: {lines!r}",
    )


def test_list_plain_prints_header_before_rows(monkeypatch):
    rows = [
        PortRow(port=3000, pids={456}, names={"node"}, users={"agniv"}, cpu=1.5),
    ]
    _stub_collector(monkeypatch, rows)
    lines = _capture_echo(monkeypatch)

    list_plain()

    _check(len(lines) == 2, f"expected a header and one row, got: {lines!r}")
    header = lines[0]
    for label in ("PORT", "PID", "USER", "PROCESS", "CPU"):
        _check(label in header, f"expected {label} in the header, got: {header!r}")
    _check("1.5%" in lines[1], f"expected the CPU value in the row, got: {lines[1]!r}")


def test_list_plain_header_matches_row_width(monkeypatch):
    rows = [PortRow(port=3000, pids={456}, names={"node"}, users={"agniv"}, cpu=99.9)]
    _stub_collector(monkeypatch, rows)
    lines = _capture_echo(monkeypatch)

    list_plain()

    header, row = click.unstyle(lines[0]), lines[1]
    _check(len(header) == len(row), f"header and row widths differ: {header!r} vs {row!r}")


def _spy_on_select(monkeypatch, captured):
    """Wrap questionary.select so the run's InquirerControl (and Question) land in `captured`."""
    real_select = questionary.select

    def spy(message, choices, **kwargs):
        question = real_select(message, choices=choices, **kwargs)
        captured["ic"] = next(
            window.content
            for window in question.application.layout.find_all_windows()
            if isinstance(window.content, InquirerControl)
        )
        captured["question"] = question
        return question

    monkeypatch.setattr("pkport.main.questionary.select", spy)


def _drive_select_row(
    monkeypatch,
    keys,
    rows,
    rescan=None,
    project=None,
    capture=None,
    show_paths=False,
    sort="port",
):
    """Run the picker headlessly, feeding `keys`; return (result, live choices).

    The choices are read from the control after the run, because the `p` and `g`
    toggles replace the list rather than mutating the titles passed in. Pass `capture`
    to also receive the questionary Question in `capture["question"]`.
    """
    captured = capture if capture is not None else {}
    _spy_on_select(monkeypatch, captured)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text(keys)
        result = select_row(
            rows,
            rescan=rescan or (lambda show_paths: rows),
            project=project,
            show_paths=show_paths,
            sort=sort,
        )
    return result, captured["ic"].choices


def _picked(result):
    """Narrow select_row's result to the rows it picked."""
    if not isinstance(result, list):
        raise AssertionError(f"expected picked rows, got: {result!r}")
    return result


def _rows_of(choices):
    """The selectable row choices, with the header and hint separators filtered out."""
    return [
        choice
        for choice in choices
        if isinstance(choice, questionary.Choice) and not isinstance(choice, questionary.Separator)
    ]


def test_select_row_header_is_first_and_skipped_by_the_pointer(monkeypatch):
    rows = [
        PortRow(port=3000, pids={456}, names={"node"}, users={"agniv"}, cpu=1.5),
        PortRow(port=8080, pids={123}, names={"python"}, users={"root"}, cpu=0.0),
    ]

    result, choices = _drive_select_row(monkeypatch, "\r", rows)

    _check(isinstance(choices[0], questionary.Separator), "expected the header to be first")
    header = choices[0].title
    for label in ("PORT", "PID", "USER", "PROCESS", "CPU"):
        _check(label in header, f"expected {label} in the TUI header, got: {header!r}")
    _check(choices[-1].title == HINT, f"expected the hint last, got: {choices[-1].title!r}")
    _check(result == [rows[0]], f"Enter on open should pick the first row, got: {result!r}")


def test_select_row_path_toggle_updates_header_and_rows(monkeypatch):
    rows = [
        PortRow(
            port=3000,
            pids={456},
            names={"node"},
            users={"agniv"},
            cpu=1.5,
            paths={r"C:\node.exe"},
        )
    ]

    _, choices = _drive_select_row(monkeypatch, "pq", rows)

    header = choices[0].title
    _check(header.endswith("PATH"), f"expected PATH in the header after 'p', got: {header!r}")
    _check(
        r"C:\node.exe" in choices[1].title,
        f"expected the path in the row after 'p', got: {choices[1].title!r}",
    )


def test_kill_row_success(monkeypatch):
    row = PortRow(port=8080, pids={123}, names={"node"})
    _stub_kill_row_process(monkeypatch)

    msg = kill_row(row)

    _check("Killed" in msg.message, f"expected 'Killed' in message, got: {msg.message!r}")
    _check("8080" in msg.message, f"expected port 8080 in message, got: {msg.message!r}")
    _check("123" in msg.message, f"expected pid 123 in message, got: {msg.message!r}")
    _check(msg.killed == [123], f"expected pid 123 killed, got: {msg.killed!r}")
    _check(msg.exit_code == EXIT_OK, f"expected EXIT_OK, got: {msg.exit_code}")


def test_kill_row_access_denied(monkeypatch):
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _FakeProcess(123, terminate_raises=psutil.AccessDenied(pid=123))
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    msg = kill_row(row)

    _check(
        "permission denied" in msg.message,
        f"expected 'permission denied' in message, got: {msg.message!r}",
    )
    _check(msg.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {msg.exit_code}")


def test_kill_row_no_such_process(monkeypatch):
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _FakeProcess(123, terminate_raises=psutil.NoSuchProcess(pid=123))
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    msg = kill_row(row)

    _check(
        "already gone" in msg.message, f"expected 'already gone' in message, got: {msg.message!r}"
    )
    _check(msg.exit_code == EXIT_NOTHING, f"expected EXIT_NOTHING, got: {msg.exit_code}")


def test_kill_row_refuses_recycled_system_pid(monkeypatch):
    # the scan said "node", but the PID was recycled by a protected process
    # before termination -> kill_row must revalidate and refuse
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _TrackingProcess(123, name="svchost.exe")
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    msg = kill_row(row)

    _check("refused" in msg.message, f"expected a refusal, got: {msg.message!r}")
    _check(proc.terminated == 0, f"expected no terminate call, got: {proc.terminated} calls")
    _check(msg.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {msg.exit_code}")


def test_kill_row_fails_closed_on_unknown_identity(monkeypatch):
    # live identity cannot be verified (AccessDenied on name) -> fail closed
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _TrackingProcess(123, name=psutil.AccessDenied(pid=123))
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    msg = kill_row(row)

    _check("refused" in msg.message, f"expected a refusal, got: {msg.message!r}")
    _check(proc.terminated == 0, f"expected no terminate call, got: {proc.terminated} calls")
    _check(msg.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {msg.exit_code}")


def test_kill_row_reports_a_process_that_survives_terminate(monkeypatch):
    # wait_procs timing out means the process is still alive -- not "already gone"
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _stub_kill_row_process(monkeypatch, survives=True)

    result = kill_row(row)

    _check(
        "still running" in result.message, f"expected a stalled message, got: {result.message!r}"
    )
    _check(
        "already gone" not in result.message, f"must not claim it is gone, got: {result.message!r}"
    )
    _check(result.stalled == 1, f"expected stalled 1, got: {result.stalled!r}")
    _check(result.killed == [], f"expected nothing killed, got: {result.killed!r}")
    _check(result.escalated == 0, f"expected nothing escalated, got: {result.escalated!r}")
    _check(proc.kill_calls == 0, f"expected no kill() without --force, got {proc.kill_calls}")
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_row_force_escalates_a_process_that_ignores_terminate(monkeypatch):
    row = PortRow(port=8080, pids={123}, names={"node"})
    tracking = _TrackingProcess(123)
    proc = _stub_survivor_process(monkeypatch, tracking)

    result = kill_row(row, force=True)

    _check(tracking.terminated == 1, f"expected terminate() first, got {tracking.terminated} calls")
    _check(proc.kill_calls == 1, f"expected one kill() call, got {proc.kill_calls}")
    _check("Killed" in result.message, f"expected a kill message, got: {result.message!r}")
    _check(
        "killed after escalation" in result.message,
        f"expected the escalation named, got: {result.message!r}",
    )
    _check("still running" not in result.message, f"nothing survived: {result.message!r}")
    _check(result.killed == [123], f"expected pid 123 killed, got: {result.killed!r}")
    _check(result.escalated == 1, f"expected escalated 1, got: {result.escalated!r}")
    _check(result.stalled == 0, f"expected stalled 0, got: {result.stalled!r}")
    _check(result.exit_code == EXIT_OK, f"expected EXIT_OK, got: {result.exit_code}")
    _check(result.color == "green", f"expected green for an escalated kill, got: {result.color!r}")


def test_kill_row_force_still_refuses_a_system_level_row(monkeypatch):
    # --force is not a way around the guard: a protected row is refused before terminate()
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _TrackingProcess(123, name="svchost.exe")
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    result = kill_row(row, force=True)

    _check(proc.terminated == 0, f"expected no terminate call, got {proc.terminated} calls")
    _check(proc.kill_calls == 0, f"expected no kill call, got {proc.kill_calls}")
    _check("refused" in result.message, f"expected a refusal, got: {result.message!r}")
    _check(result.killed == [], f"expected nothing killed, got: {result.killed!r}")
    _check(result.refused == 1, f"expected refused 1, got: {result.refused!r}")
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_row_escalation_rechecks_the_system_guard_before_kill(monkeypatch):
    # the PID was recycled between terminate() and kill(): the second attempt must refuse
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _stub_survivor_process(monkeypatch, _RecycledProcess(123, ["node", "svchost.exe"]))

    result = kill_row(row, force=True)

    _check(proc.kill_calls == 0, f"expected no kill call, got {proc.kill_calls}")
    _check(result.refused == 1, f"expected refused 1, got: {result.refused!r}")
    _check(result.escalated == 0, f"expected nothing escalated, got: {result.escalated!r}")
    _check(result.killed == [], f"expected nothing killed, got: {result.killed!r}")
    _check(
        "still running after escalation" in result.message and "system-level" in result.message,
        f"expected the refusal beside the survival, got: {result.message!r}",
    )
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_row_escalation_rechecks_the_config_guard_before_kill(monkeypatch, tmp_path):
    _write_config(tmp_path, 'protect_processes = ["postgres"]\n')

    # "node" at the first guard (so terminate() runs), "postgres" at the second
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _stub_survivor_process(
        monkeypatch, _RecycledProcess(123, ["node", "node", "postgres", "postgres"])
    )

    result = kill_row(row, force=True)

    _check(proc.kill_calls == 0, f"expected no kill call, got {proc.kill_calls}")
    _check(result.user_refused == 1, f"expected a config refusal: {result!r}")
    _check(result.refused == 0, "a config refusal must not be counted as system-level")
    _check(
        "protected by your config" in result.message and "Killed" not in result.message,
        f"expected the config wording only: {result.message!r}",
    )
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_row_force_reports_a_process_that_survives_the_escalation(monkeypatch):
    # kill() was sent but the process is still there (uninterruptible, or denied)
    row = PortRow(port=8080, pids={123}, names={"node"})

    def wait_procs(procs, timeout=2):
        return [], list(procs)

    proc = _FakeProcess(123)
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", wait_procs)

    result = kill_row(row, force=True)

    _check(proc.kill_calls == 1, f"expected the escalation attempted, got {proc.kill_calls}")
    _check(result.escalated == 0, f"expected nothing escalated, got: {result.escalated!r}")
    _check(result.stalled == 1, f"expected stalled 1, got: {result.stalled!r}")
    _check(
        "still running after escalation" in result.message,
        f"expected the escalation named in the stall, got: {result.message!r}",
    )
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_row_force_reports_a_denied_escalation(monkeypatch):
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _stub_survivor_process(
        monkeypatch, _FakeProcess(123, kill_raises=psutil.AccessDenied(123))
    )

    result = kill_row(row, force=True)

    _check(proc.kill_calls == 1, f"expected kill() attempted, got {proc.kill_calls}")
    _check(result.denied == 1, f"expected denied 1, got: {result.denied!r}")
    _check(
        "permission denied" in result.message,
        f"expected the permission wording, got: {result.message!r}",
    )
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_result_colors_failures_as_warnings():
    killed = KillResult(message="Killed PID 1 (node) on port 1", killed=[1])
    denied = KillResult(message="permission denied", denied=1)
    gone = KillResult(message="already gone")
    stalled = KillResult(message="still running", stalled=1)

    _check(killed.color == "green", f"expected green for a kill, got: {killed.color!r}")
    for result in (denied, gone, stalled):
        _check(
            result.color == "yellow",
            f"expected yellow for {result.message!r}, got: {result.color!r}",
        )


def test_version_option_matches_pyproject(monkeypatch):
    import tomllib
    from pathlib import Path

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]

    def boom(*args, **kwargs):
        raise AssertionError("--version must not scan ports")

    monkeypatch.setattr("pkport.main.collect_listening_ports", boom)

    result = CliRunner().invoke(main, ["--version"])

    _check(result.exit_code == 0, f"expected exit code 0, got: {result.exit_code}")
    _check(expected in result.output, f"expected {expected!r} in output, got: {result.output!r}")


def test_version_falls_back_when_metadata_is_missing(monkeypatch):
    import importlib.metadata as md

    def missing(name):
        raise md.PackageNotFoundError(name)

    monkeypatch.setattr("pkport.main.metadata.version", missing)

    _check(_version() == "unknown", f"expected the fallback, got: {_version()!r}")


def test_cli_bare_non_tty(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    _stub_collector(monkeypatch, [])

    result = CliRunner().invoke(main, [])

    _check(result.exit_code == 0, f"expected exit code 0, got: {result.exit_code}")
    _check(result.exception is None, f"expected no exception, got: {result.exception!r}")


def test_cli_list_flag(monkeypatch):
    rows = [
        PortRow(port=3000, pids={456}, names={"node"}),
        PortRow(port=8080, pids={123}, names={"python"}),
    ]
    _stub_collector(monkeypatch, rows)

    result = CliRunner().invoke(main, ["--list"])

    _check(result.exit_code == 0, f"expected exit code 0, got: {result.exit_code}")
    _check("PORT" in result.output, f"expected 'PORT' header in output, got: {result.output!r}")


def test_cli_kill_nonexistent_port(monkeypatch):
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: [])

    result = CliRunner().invoke(main, ["--kill", "9999", "-y"])

    _check(result.exit_code == EXIT_NOTHING, f"expected EXIT_NOTHING, got: {result.exit_code}")
    _check(
        "no TCP process is listening" in result.output,
        f"expected 'no TCP process is listening' in output, got: {result.output!r}",
    )


def test_cli_kill_system_port_refuses(monkeypatch):
    rows = [PortRow(port=135, pids={1684}, names={"svchost.exe"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)

    result = CliRunner().invoke(main, ["--kill", "135", "-y"])

    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")
    _check(
        "system-level process" in result.output,
        f"expected a refusal in output, got: {result.output!r}",
    )
    _check("Killed" not in result.output, f"expected no kill, got: {result.output!r}")


def test_cli_kill_success_exits_zero(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"node"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    monkeypatch.setattr(
        "pkport.main.kill_row",
        lambda row, **_: KillResult(message="Killed PID 123 (node) on port 8080", killed=[123]),
    )

    result = CliRunner().invoke(main, ["--kill", "8080", "-y"])

    _check(result.exit_code == EXIT_OK, f"expected EXIT_OK, got: {result.exit_code}")
    _check("Killed" in result.output, f"expected the result message, got: {result.output!r}")


def test_cli_kill_blocked_still_exits_nonzero(monkeypatch):
    # permission denied must not look like success to a script
    rows = [PortRow(port=8080, pids={123}, names={"node"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    monkeypatch.setattr(
        "pkport.main.kill_row",
        lambda row, **_: KillResult(
            message="Port 8080: permission denied, 1 process(es) not killed", denied=1
        ),
    )

    result = CliRunner().invoke(main, ["--kill", "8080", "-y"])

    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_cli_kill_without_tty_and_without_yes_exits_nonzero(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"node"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)

    result = CliRunner().invoke(main, ["--kill", "8080"])

    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")
    _check(
        "confirmation needs a terminal" in result.output,
        f"expected the terminal warning, got: {result.output!r}",
    )


def test_cli_kill_reports_a_stubborn_process_as_stalled_without_force(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"node"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    proc = _stub_survivor_process(monkeypatch)

    result = CliRunner().invoke(main, ["--kill", "8080", "-y"])

    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")
    _check("still running" in result.output, f"expected the stall, got: {result.output!r}")
    _check(proc.kill_calls == 0, f"expected no kill() without --force, got {proc.kill_calls}")


def test_cli_kill_with_force_escalates_a_stubborn_process(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"node"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    proc = _stub_survivor_process(monkeypatch)

    result = CliRunner().invoke(main, ["--kill", "8080", "-y", "--force"])

    _check(result.exit_code == EXIT_OK, f"expected EXIT_OK, got: {result.exit_code}")
    _check(
        "killed after escalation" in result.output,
        f"expected the escalation named, got: {result.output!r}",
    )
    _check(proc.kill_calls == 1, f"expected one kill() call, got {proc.kill_calls}")


def test_cli_force_without_a_kill_target_is_a_usage_error(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"node"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)

    for args in (["--list", "--force"], ["--json", "--force"], ["--wait", "8080", "--force"]):
        result = CliRunner().invoke(main, args)
        _check(result.exit_code == 2, f"expected a usage error for {args}, got {result.exit_code}")
        _check(
            "only applies to killing" in result.output,
            f"expected the usage wording for {args}, got: {result.output!r}",
        )


def test_cli_forwards_force_to_the_picker(monkeypatch):
    seen = {}
    monkeypatch.setattr("pkport.main.run", lambda *args, **kwargs: seen.update(kwargs))

    result = CliRunner().invoke(main, ["--force"])

    _check(result.exit_code == 0, f"expected a clean exit, got: {result.exit_code}")
    _check(seen.get("force") is True, f"expected force forwarded to run(), got: {seen!r}")


def test_collect_reuses_process_objects_across_scans(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    created = []

    def factory(pid):
        proc = _FakeProcess(pid, cpu=0.0)
        created.append(proc)
        return proc

    monkeypatch.setattr("pkport.main.psutil.Process", factory)
    sleeps = []
    monkeypatch.setattr("pkport.main.sleep", lambda seconds: sleeps.append(seconds))

    cache = ProcCache()
    collect_listening_ports(cache=cache)
    created[0]._cpu = 42.0  # time passed and the process got busy
    rows = collect_listening_ports(cache=cache)

    _check(len(created) == 1, f"expected one Process object reused, got {len(created)}")
    _check(len(sleeps) == 1, f"expected priming only on the first scan, got: {sleeps!r}")
    _check(rows[0].cpu == 42.0, f"expected the second sample, got: {rows[0].cpu!r}")


def test_collect_prunes_processes_that_stopped_listening(monkeypatch):
    conns = [_conn(8080, 123)]
    monkeypatch.setattr("pkport.main.psutil.net_connections", lambda kind="tcp": conns)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)
    monkeypatch.setattr("pkport.main.sleep", lambda seconds: None)

    cache = ProcCache()
    collect_listening_ports(cache=cache)
    _check(123 in cache.procs, "expected the pid to be cached")

    monkeypatch.setattr(
        "pkport.main.psutil.net_connections", lambda kind="tcp": [_conn(8080, None)]
    )
    collect_listening_ports(cache=cache)

    _check(123 not in cache.procs, f"expected the dead pid to be evicted, got: {cache.procs!r}")


def test_denied_cpu_keeps_the_entry_so_it_can_recover(monkeypatch):
    """A denial is not death: the pid stays cached and the row reads '?' until it clears."""
    monkeypatch.setattr("pkport.main.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _FakeProcess(pid, cpu=psutil.AccessDenied(pid=pid)),
    )
    cache = ProcCache()
    cache.get(4242)

    samples = _sample_cpu(cache)

    _check(samples == {}, f"expected no sample while denied, got: {samples!r}")
    _check(4242 in cache.procs, "expected the pid to stay cached so a later tick can retry")
    _check(4242 not in cache.primed, "expected the pid to stay unprimed")


def test_vanished_process_is_evicted(monkeypatch):
    monkeypatch.setattr("pkport.main.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _FakeProcess(pid, cpu=psutil.NoSuchProcess(pid=pid)),
    )
    cache = ProcCache()
    cache.get(4242)

    _sample_cpu(cache)

    _check(4242 not in cache.procs, "expected a dead pid to be evicted")


def test_sampling_waits_for_a_rescan_in_flight(monkeypatch):
    """The tick thread and the p-toggle rescan share one cache; they must not overlap."""
    monkeypatch.setattr("pkport.main.sleep", lambda seconds: None)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)
    cache = ProcCache()
    cache.get(4242)
    holding = threading.Event()
    released = threading.Event()

    def hold_the_cache():
        with cache.lock:
            holding.set()
            time.sleep(0.3)
            released.set()

    worker = threading.Thread(target=hold_the_cache)
    worker.start()
    holding.wait(timeout=2)

    _sample_cpu(cache)
    # sampled before the holder finished => the lock was not honoured
    finished_first = released.is_set()
    worker.join(timeout=2)

    _check(finished_first, "_sample_cpu returned while a rescan still held the cache")


def test_apply_cpu_update_refreshes_titles_in_place():
    row = PortRow(port=8080, pids={123}, names={"node"}, users={"agniv"}, cpu=1.0)
    choice = questionary.Choice(title=format_row(row), value=row)

    apply_cpu_update([choice], {123: 99.5}, format_row)

    _check("99.5%" in _title(choice), f"expected the new CPU in the title, got: {_title(choice)!r}")
    _check(row.cpu == 99.5, f"expected the row to carry the sample, got: {row.cpu!r}")
    _check(choice.value is row, "expected the row identity to be untouched")


def test_apply_cpu_update_never_reorders_or_replaces_rows():
    rows = [
        PortRow(port=3000, pids={1}, names={"a"}, cpu=1.0),
        PortRow(port=8080, pids={2}, names={"b"}, cpu=2.0),
    ]
    choices = [questionary.Choice(title=format_row(row), value=row) for row in rows]

    apply_cpu_update(choices, {1: 50.0, 2: 0.0}, format_row)

    values = [choice.value for choice in choices]
    _check(
        [v.port for v in values if isinstance(v, PortRow)] == [3000, 8080],
        "expected row order preserved",
    )
    _check(choices[0].value is rows[0], "expected row identity preserved")
    _check("50.0%" in _title(choices[0]), f"expected the new value, got: {_title(choices[0])!r}")
    _check(
        "0.0%" in _title(choices[1]),
        f"expected a zero sample to render, got: {_title(choices[1])!r}",
    )


def test_apply_cpu_update_marks_an_evicted_process_unknown():
    # a process that died between ticks has no sample; the row must not keep a stale number
    row = PortRow(port=8080, pids={123}, names={"node"}, cpu=42.0)
    choice = questionary.Choice(title=format_row(row), value=row)

    apply_cpu_update([choice], {}, format_row)

    _check(row.cpu is None, f"expected the CPU to become unknown, got: {row.cpu!r}")
    _check("?" in _title(choice), f"expected '?' in the title, got: {_title(choice)!r}")


def test_select_row_refreshes_cpu_while_open(monkeypatch):
    monkeypatch.setattr("pkport.main.REFRESH_INTERVAL", 0.05)
    rows = [PortRow(port=8080, pids={123}, names={"node"}, users={"agniv"}, cpu=1.0)]
    renders = []
    real = InquirerControl._get_choice_tokens

    def spy(self):
        tokens = real(self)
        renders.append("".join(text for _, text in tokens))
        return tokens

    monkeypatch.setattr(InquirerControl, "_get_choice_tokens", spy)

    def refresh_cpu():
        return {123: 88.8}

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):

        def feeder():
            time.sleep(0.1)
            pipe.send_text(" ")  # mark the row: the repaint must keep the marker
            time.sleep(0.6)
            pipe.send_text("q")

        threading.Thread(target=feeder, daemon=True).start()
        select_row(rows, refresh_cpu=refresh_cpu)

    _check(
        any("88.8%" in render for render in renders),
        f"expected the live CPU value to be rendered, got: {renders[-2:]!r}",
    )
    _check(
        any("[x] " in render and "88.8%" in render for render in renders),
        f"expected the tick to keep the selection gutter, got: {renders[-2:]!r}",
    )


def test_interactive_tui_without_resolvable_pids_does_not_crash(monkeypatch):
    # regression: questionary raises AttributeError when every choice is disabled
    rows = [
        PortRow(port=3000, names=set()),
        PortRow(port=8080, names=set()),
    ]
    _stub_collector(monkeypatch, rows)
    lines = _capture_echo(monkeypatch)

    def boom(*args, **kwargs):
        raise AssertionError("select_row must not be reached with no selectable row")

    monkeypatch.setattr("pkport.main.select_row", boom)

    interactive_tui("Discover and kill dev server ports")

    output = "\n".join(str(line) for line in lines)
    _check(
        "none could be attributed to a process" in output,
        f"expected an explanation, got: {output!r}",
    )
    _check("3000" in output and "8080" in output, f"expected the table, got: {output!r}")


def test_path_toggle_rescans_and_drops_ports_that_vanished(monkeypatch):
    rows = [
        PortRow(port=3000, pids={111}, names={"node"}),
        PortRow(port=8080, pids={222}, names={"python"}),
    ]
    refreshed = [
        PortRow(port=5000, pids={333}, names={"newproc"}, paths={r"C:\new.exe"}),
        PortRow(port=8080, pids={999}, names={"python"}, paths={r"C:\python.exe"}),
    ]

    _, choices = _drive_select_row(monkeypatch, "pq", rows, rescan=lambda show_paths: refreshed)

    titles = " | ".join(_title(choice) for choice in _rows_of(choices))
    _check("3000" not in titles, f"expected the vanished port gone, got: {titles!r}")
    _check("5000" in titles, f"expected the new port present, got: {titles!r}")
    _check("999" in titles, f"expected the refreshed pid, got: {titles!r}")
    _check(
        _title(choices[0]).endswith("PATH"),
        f"expected PATH in the header, got: {_title(choices[0])!r}",
    )


def _capture_renders(monkeypatch):
    renders = []
    real = InquirerControl._get_choice_tokens

    def spy(self):
        tokens = real(self)
        renders.append("".join(text for _, text in tokens))
        return tokens

    monkeypatch.setattr(InquirerControl, "_get_choice_tokens", spy)
    return renders


def _run_with_timer(monkeypatch, initial, rescan, *, steps, refresh_cpu=None):
    """Run select_row headlessly while a timer thread types `steps` as (delay, text) pairs.

    Returns every render the picker made, in order.
    """
    renders = _capture_renders(monkeypatch)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):

        def feeder():
            for delay, text in steps:
                time.sleep(delay)
                pipe.send_text(text)

        threading.Thread(target=feeder, daemon=True).start()
        select_row(initial, rescan=rescan, refresh_cpu=refresh_cpu)

    return renders


def _state(rows, selected=None):
    return {"rows": list(rows), "selected": dict(selected or {})}


def test_unforced_refresh_is_dropped_once_something_is_marked():
    """The tick checked for marks before scanning; a mark made during the scan must win too."""
    old = [PortRow(port=3000, pids={111}, names={"node"})]
    fresh = [PortRow(port=8080, pids={222}, names={"python"})]
    state = _state(old)
    state["selected"][3000] = frozenset({111})  # marked while the scan was running

    installed = _install_refresh(state, fresh, force=False)

    _check(not installed, "an unforced refresh must not move rows under a selection")
    _check(state["rows"] is not fresh, f"expected the old rows kept, got: {state['rows']!r}")


def test_forced_refresh_applies_even_when_rows_are_marked():
    old = [PortRow(port=3000, pids={111}, names={"node"})]
    fresh = [
        PortRow(port=3000, pids={111}, names={"node"}),
        PortRow(port=8080, pids={222}, names={"python"}),
    ]
    state = _state(old, {3000: frozenset({111})})

    installed = _install_refresh(state, fresh, force=True)

    _check(installed, "r must be able to force a refresh")
    _check(state["rows"] == fresh, "expected the new rows installed")
    _check(state["selected"] == {3000: frozenset({111})}, "a mark that still applies is kept")


def test_refresh_drops_a_mark_whose_port_is_held_by_another_process():
    old = [PortRow(port=3000, pids={111}, names={"node"})]
    rebound = [PortRow(port=3000, pids={999}, names={"imposter"})]  # same port, new process
    state = _state(old, {3000: frozenset({111})})

    _install_refresh(state, rebound, force=True)

    _check(state["selected"] == {}, f"expected the mark dropped, got: {state['selected']!r}")


def test_refresh_will_not_install_an_unpickable_list():
    old = [PortRow(port=3000, pids={111}, names={"node"})]
    unpickable = [PortRow(port=8080)]  # listening, but no pid to kill
    state = _state(old)

    installed = _install_refresh(state, unpickable, force=True)

    _check(not installed, "expected the unpickable list refused")
    _check(state["rows"] == old, "expected the usable list kept")


def test_refresh_gives_up_only_after_three_consecutive_failures():
    state = {"failures": 0, "stale": False}

    for expected in (False, False, True):
        gave_up = _record_refresh_failure(state)
        _check(gave_up is expected, f"expected stale={expected}, got: {state!r}")

    state["failures"] = 0  # a successful scan resets the count
    state["stale"] = False
    _check(not _record_refresh_failure(state), "expected the counter to restart")
    _check(state["failures"] == 1, f"expected one failure, got: {state!r}")


def test_repeated_failures_stop_the_timer_and_flag_the_header(monkeypatch):
    """A refresher that keeps failing must stop and say so, not spin silently."""
    monkeypatch.setattr("pkport.main.REFRESH_INTERVAL", 0.05)
    initial = [PortRow(port=3000, pids={111}, names={"node"})]
    calls = {"n": 0}

    def rescan(show_paths):
        calls["n"] += 1
        raise RuntimeError("net_connections is broken")

    renders = _run_with_timer(monkeypatch, initial, rescan, steps=[(0.8, "q")])

    _check(
        any("auto-refresh stopped" in render for render in renders),
        f"expected the header to say it gave up, got: {renders[-1]!r}",
    )
    _check(
        calls["n"] <= 4,
        f"expected the timer to stop after {3} failures, got {calls['n']} scans",
    )


def test_manual_refresh_survives_a_failing_scan(monkeypatch):
    """`r` is the fallback, so it must not propagate a scan failure into the picker."""
    initial = [PortRow(port=3000, pids={111}, names={"node"})]

    def rescan(show_paths):
        raise OSError("boom")

    result, choices = _drive_select_row(monkeypatch, "rq", initial, rescan=rescan)

    _check(result is None, f"expected a clean quit, got: {result!r}")
    rows_left = _rows_of(choices)
    _check(len(rows_left) == 1, "expected the original row kept")
    _check(
        _title(rows_left[0]).endswith("node                     ?                          ?"),
        f"expected the list untouched by the failed scan, got: {_title(rows_left[0])!r}",
    )


def test_the_tick_survives_a_failing_scan(monkeypatch):
    monkeypatch.setattr("pkport.main.REFRESH_INTERVAL", 0.05)
    initial = [PortRow(port=3000, pids={111}, names={"node"})]
    fresh = [PortRow(port=8080, pids={222}, names={"python"})]
    calls = {"n": 0}

    def rescan(show_paths):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("net_connections blew up")
        return fresh

    renders = _run_with_timer(monkeypatch, initial, rescan, steps=[(0.6, "q")])

    _check(calls["n"] >= 2, f"expected the refresher to keep going, got {calls['n']} scans")
    _check(
        any("8080" in render for render in renders),
        f"expected the later scan to land, got: {renders[-1]!r}",
    )


def test_auto_refresh_updates_the_list_without_the_r_key(monkeypatch):
    monkeypatch.setattr("pkport.main.REFRESH_INTERVAL", 0.05)
    initial = [PortRow(port=3000, pids={111}, names={"node"})]
    fresh = [PortRow(port=8080, pids={222}, names={"python"})]

    renders = _run_with_timer(monkeypatch, initial, lambda show_paths: fresh, steps=[(0.6, "q")])

    _check(
        any("8080" in render for render in renders),
        f"expected the new port to appear on its own, got: {renders[-1]!r}",
    )


def test_auto_refresh_is_paused_while_rows_are_marked(monkeypatch):
    """Values keep ticking, but the rows must not move under a deliberate selection."""
    # interval long enough that the mark is in place before the first tick
    monkeypatch.setattr("pkport.main.REFRESH_INTERVAL", 0.2)
    initial = [PortRow(port=3000, pids={111}, names={"node"}, cpu=1.0)]
    fresh = [PortRow(port=8080, pids={222}, names={"python"})]

    renders = _run_with_timer(
        monkeypatch,
        initial,
        lambda show_paths: fresh,
        # mark the row before any tick fires, then let a few ticks pass
        steps=[(0.05, " "), (0.75, "q")],
        refresh_cpu=lambda: {111: 42.0},
    )

    last = renders[-1]
    _check("3000" in last, f"expected the marked row kept, got: {last!r}")
    _check("8080" not in last, f"expected no row churn while marked, got: {last!r}")
    _check("42.0%" in last, f"expected the CPU to keep updating, got: {last!r}")


def test_r_refreshes_the_list_in_place(monkeypatch):
    """A port that appeared shows up, a port that vanished goes, without leaving the picker."""
    rows = [
        PortRow(port=3000, pids={111}, names={"node"}),
        PortRow(port=8080, pids={222}, names={"python"}),
    ]
    refreshed = [
        PortRow(port=8080, pids={222}, names={"python"}),  # survived
        PortRow(port=9999, pids={333}, names={"newproc"}),  # appeared
    ]

    _, choices = _drive_select_row(monkeypatch, "rq", rows, rescan=lambda show_paths: refreshed)

    titles = " | ".join(_title(choice) for choice in _rows_of(choices))
    _check("3000" not in titles, f"expected the vanished port gone, got: {titles!r}")
    _check("8080" in titles, f"expected the surviving port kept, got: {titles!r}")
    _check("9999" in titles, f"expected the new port to appear, got: {titles!r}")


def test_r_keeps_the_pointer_on_the_same_port(monkeypatch):
    rows = [
        PortRow(port=3000, pids={111}, names={"a"}),
        PortRow(port=8080, pids={222}, names={"b"}),
    ]
    refreshed = [
        PortRow(port=1111, pids={333}, names={"new"}),  # appears ahead of the pointed row
        PortRow(port=8080, pids={222}, names={"b"}),
    ]

    result, _ = _drive_select_row(monkeypatch, "\x0er\r", rows, rescan=lambda show_paths: refreshed)

    # down -> 8080, refresh, Enter: the pointer must still be on 8080 even though 1111 sorts first
    _check([row_ports(row) for row in _picked(result)] == [[8080]], f"got: {result!r}")


def test_rescan_is_asked_for_the_columns_currently_shown(monkeypatch):
    rows = [PortRow(port=3000, pids={111}, names={"a"}, paths={r"C:\a.exe"})]
    asked = []

    def rescan(show_paths):
        asked.append(show_paths)
        return rows

    # r with paths off, then p turns them on, then r again, then quit
    _drive_select_row(monkeypatch, "rprq", rows, rescan=rescan)

    _check(asked == [False, True, True], f"expected [False, True, True], got: {asked!r}")


def test_r_drops_a_mark_whose_port_stops_listening(monkeypatch):
    """A mark must not silently re-arm if that port later comes back under another process."""
    rows = [
        PortRow(port=3000, pids={111}, names={"a"}),
        PortRow(port=8080, pids={222}, names={"b"}),
    ]
    scans = [
        [PortRow(port=8080, pids={222}, names={"b"})],  # 3000 goes away
        [
            PortRow(port=3000, pids={999}, names={"imposter"}),  # ...and comes back
            PortRow(port=8080, pids={222}, names={"b"}),
        ],
    ]

    def rescan(show_paths):
        return scans.pop(0) if scans else rows

    result, choices = _drive_select_row(monkeypatch, " rr\r", rows, rescan=rescan)

    _check(
        all(not _title(choice).startswith("[x] ") for choice in _rows_of(choices)),
        f"expected the stale mark dropped, got: {[_title(c) for c in _rows_of(choices)]!r}",
    )
    _check([row_ports(row) for row in _picked(result)] == [[8080]], f"got: {result!r}")


def test_group_by_process_collapses_one_process_holding_many_ports():
    rows = [
        PortRow(port=3000, pids={111}, names={"Code.exe"}, users={"agniv"}, cpu=1.5),
        PortRow(port=3001, pids={111}, names={"Code.exe"}, users={"agniv"}, cpu=1.5),
        PortRow(port=8080, pids={222}, names={"node"}, users={"agniv"}, cpu=4.0),
    ]

    groups = group_by_process(rows)

    _check(len(groups) == 2, f"expected 2 groups, got {len(groups)}")
    _check(
        groups[0].ports == {3000, 3001}, f"expected both ports together, got: {groups[0].ports!r}"
    )
    _check(groups[0].pids == {111}, f"expected the shared pid, got: {groups[0].pids!r}")
    # both rows describe one process, so both carry the same sample -- adding them
    # would report 1.5% as 3.0% purely because the process holds two ports
    _check(groups[0].cpu == 1.5, f"expected the per-process CPU, got: {groups[0].cpu!r}")
    _check(
        groups[1].ports == {8080}, f"expected the second process alone, got: {groups[1].ports!r}"
    )


def test_group_by_process_keeps_unresolved_ports():
    rows = [
        PortRow(port=3000),  # no pid, no sample
        PortRow(port=8080, pids={222}, names={"node"}),
    ]

    groups = group_by_process(rows)

    _check(len(groups) == 2, f"expected both rows kept, got {len(groups)}")
    _check(groups[0].pids == set(), "expected the unresolved group to carry no pid")
    _check(groups[0].ports == {3000}, f"expected its port kept, got: {groups[0].ports!r}")
    _check(groups[0].cpu is None, f"expected unknown CPU, got: {groups[0].cpu!r}")


def test_grouped_view_renders_a_ports_column():
    row = ProcessRow(pids={111}, ports={3000, 3001}, names={"Code.exe"}, users={"agniv"}, cpu=3.0)

    header = format_header(grouped=True)
    line = format_row(row)

    _check(header.startswith("PORTS"), f"expected a PORTS header, got: {header!r}")
    _check("3000, 3001" in line, f"expected both ports in the row, got: {line!r}")
    _check(
        len(header) == len(line), f"grouped header and row widths differ: {header!r} vs {line!r}"
    )


def test_ports_cell_never_exceeds_its_column():
    # four 4-digit ports would be 22 chars, wider than the 20-char PORTS column
    for ports in (range(3000, 3004), range(30000, 30010), [8080]):
        row = ProcessRow(pids={111}, ports=set(ports), names={"node"})

        line = format_row(row)

        _check(
            len(line) == len(format_header(grouped=True)),
            f"row {ports!r} goes out of line: {line!r}",
        )
        _check(line[:20].strip() != "", "expected a non-empty ports cell")

    wide = ProcessRow(pids={111}, ports=set(range(3000, 3004)), names={"node"})
    _check("+1" in format_row(wide), f"expected the overflow count, got: {format_row(wide)!r}")


def test_live_tick_keeps_the_per_process_cpu_definition():
    """The tick recomputes from pid samples; that must not contradict the initial total."""
    group = ProcessRow(pids={111}, ports={3000, 3001, 3002}, names={"Code.exe"}, cpu=1.5)
    choice = questionary.Choice(title=format_row(group), value=group)

    apply_cpu_update([choice], {111: 1.5}, format_row)

    _check(group.cpu == 1.5, f"expected 1.5% to stay 1.5%, got: {group.cpu!r}")
    _check("1.5%" in _title(choice), f"expected the steady value, got: {_title(choice)!r}")


def test_grouped_kill_message_names_every_port(monkeypatch):
    row = ProcessRow(pids={111}, ports={3000, 3001}, names={"node"})
    proc = _FakeProcess(111)
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda procs, timeout=2: ([proc], []))

    result = kill_row(row)

    _check(
        "ports 3000, 3001" in result.message, f"expected both ports named, got: {result.message!r}"
    )
    _check(result.killed == [111], f"expected the pid killed, got: {result.killed!r}")


def test_resolve_port_finds_a_port_inside_a_grouped_row():
    group = ProcessRow(pids={111}, ports={3000, 3001}, names={"node"})

    row = resolve_port([group], 3001)

    _check(row is group, f"expected the grouped row, got: {row!r}")


def test_custom_port_resolves_against_a_fresh_scan(monkeypatch):
    """`p` rescans inside the picker, so `a` must not resolve against the loop's old rows."""
    initial = [PortRow(port=3000, pids={111}, names={"node"})]
    fresh = initial + [PortRow(port=9999, pids={222}, names={"newproc"})]
    scans = {"n": 0}

    def fake_collect(collect_paths=False, cache=None, protocol="tcp"):
        scans["n"] += 1
        return initial if scans["n"] == 1 else fresh

    picks = {"n": 0}

    def fake_select(
        rows,
        rescan=None,
        refresh_cpu=None,
        project=None,
        show_paths=False,
        sort="port",
        show_protocol=False,
    ):
        picks["n"] += 1
        return CUSTOM_PORT_REQUEST if picks["n"] == 1 else None

    captured = {}

    def fake_resolve(rows, port, protocol="tcp"):
        captured["rows"] = rows
        return None

    monkeypatch.setattr("pkport.main.collect_listening_ports", fake_collect)
    monkeypatch.setattr("pkport.main.select_row", fake_select)
    monkeypatch.setattr("pkport.main.prompt_custom_port", lambda: 9999)
    monkeypatch.setattr("pkport.main.resolve_port", fake_resolve)
    monkeypatch.setattr("pkport.main.click.clear", lambda: None)
    monkeypatch.setattr("pkport.main.click.echo", lambda msg="", **kwargs: None)

    interactive_tui("test")

    _check("rows" in captured, "expected resolve_port to be called")
    _check(
        captured["rows"] is fresh,
        "expected the typed port to be resolved against a current scan",
    )


def test_space_marks_a_row_and_enter_picks_the_marked_set(monkeypatch):
    rows = [
        PortRow(port=3000, pids={1}, names={"a"}),
        PortRow(port=3001, pids={2}, names={"b"}),
        PortRow(port=8080, pids={3}, names={"c"}),
    ]

    result, choices = _drive_select_row(monkeypatch, " \x1b[B \r", rows)

    body = _rows_of(choices)
    _check(_title(body[0]).startswith("[x] "), f"expected row 1 marked, got: {_title(body[0])!r}")
    _check(_title(body[2]).startswith("    "), f"expected row 3 unmarked, got: {_title(body[2])!r}")
    picked = _picked(result)
    _check(len(picked) == 2, f"expected 2 marked rows, got: {picked!r}")
    _check([row_ports(row) for row in picked] == [[3000], [3001]], f"got: {picked!r}")


def test_space_again_unmarks_a_row(monkeypatch):
    rows = [PortRow(port=3000, pids={1}, names={"a"})]

    result, choices = _drive_select_row(monkeypatch, "  \r", rows)

    _check(_title(_rows_of(choices)[0]).startswith("    "), "expected the mark to be cleared")
    picked = _picked(result)
    _check(len(picked) == 1, "Enter should fall back to the pointed row")
    _check(row_ports(picked[0]) == [3000], f"expected the pointed row, got: {picked!r}")


def test_enter_without_marks_still_picks_the_pointed_row(monkeypatch):
    rows = [
        PortRow(port=3000, pids={1}, names={"a"}),
        PortRow(port=8080, pids={2}, names={"b"}),
    ]

    result, _ = _drive_select_row(monkeypatch, "\x1b[B\r", rows)

    _check([row_ports(row) for row in _picked(result)] == [[8080]], f"got: {result!r}")


def test_mark_survives_a_path_toggle(monkeypatch):
    rows = [
        PortRow(port=3000, pids={1}, names={"a"}, paths={r"C:\a.exe"}),
        PortRow(port=8080, pids={2}, names={"b"}, paths={r"C:\b.exe"}),
    ]

    _, choices = _drive_select_row(monkeypatch, " p\r", rows, rescan=lambda show_paths: rows)

    body = _rows_of(choices)
    _check(_title(body[0]).startswith("[x] "), f"expected the mark kept, got: {_title(body[0])!r}")
    _check("PATH" in _title(choices[0]), f"expected the path column, got: {_title(choices[0])!r}")


def test_switching_grouping_clears_the_marks(monkeypatch):
    # regrouping changes what one row covers, so a port-level mark stops meaning "this row"
    rows = [
        PortRow(port=3000, pids={1}, names={"a"}),
        PortRow(port=3001, pids={1}, names={"a"}),
    ]

    # mark both rows, so the mark covers the whole group and only clearing removes it
    result, choices = _drive_select_row(monkeypatch, " \x1b[B g\r", rows)

    _check(
        all(not _title(choice).startswith("[x] ") for choice in _rows_of(choices)),
        "expected the marks to be dropped when the view is regrouped",
    )
    _check(len(_picked(result)) == 1, f"expected a single pick, got: {result!r}")


def test_kill_rows_reports_the_whole_batch(monkeypatch):
    rows = [
        PortRow(port=3000, pids={111}, names={"a"}),
        PortRow(port=8080, pids={222}, names={"b"}),
    ]
    procs = {111: _FakeProcess(111), 222: _FakeProcess(222)}
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: procs[pid])
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda ps, timeout=2: (list(ps), []))

    result = kill_rows(rows)

    _check(result.killed == [111, 222], f"expected both pids killed, got: {result.killed!r}")
    _check("2 process(es)" in result.message, f"expected a batch message, got: {result.message!r}")
    _check("3000, 8080" in result.message, f"expected both ports, got: {result.message!r}")
    _check(result.exit_code == EXIT_OK, f"expected EXIT_OK, got: {result.exit_code}")


def test_kill_rows_refuses_the_whole_batch_when_one_row_is_protected(monkeypatch):
    """All-or-nothing: nothing dies if any row turns out to be protected."""
    terminated = []

    class Proc:
        def __init__(self, pid, name):
            self.pid, self._name = pid, name

        def name(self):
            return self._name

        def terminate(self):
            terminated.append(self.pid)

    procs = {111: Proc(111, "node"), 222: Proc(222, "svchost.exe")}
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: procs[pid])
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda ps, timeout=2: (list(ps), []))

    result = kill_rows(
        [
            PortRow(port=3000, pids={111}, names={"node"}),
            PortRow(port=8080, pids={222}, names={"node"}),  # recycled / now protected
        ]
    )

    _check(terminated == [], f"expected nothing terminated, got: {terminated!r}")
    _check(result.killed == [], f"expected no kills, got: {result.killed!r}")
    _check("nothing killed" in result.message, f"expected a refusal, got: {result.message!r}")
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_rows_treats_an_unreadable_process_as_blocked(monkeypatch):
    def factory(pid):
        if pid == 222:
            raise psutil.AccessDenied(pid=pid)
        return _FakeProcess(pid)

    monkeypatch.setattr("pkport.main.psutil.Process", factory)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda ps, timeout=2: (list(ps), []))

    result = kill_rows(
        [
            PortRow(port=3000, pids={111}, names={"node"}),
            PortRow(port=8080, pids={222}, names={"node"}),
        ]
    )

    _check(result.killed == [], f"expected no kills, got: {result.killed!r}")
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {result.exit_code}")


def test_kill_rows_ignores_a_process_that_already_died(monkeypatch):
    """Gone is not blocked: the rest of the batch should still be killed."""

    def factory(pid):
        if pid == 222:
            raise psutil.NoSuchProcess(pid=pid)
        return _FakeProcess(pid)

    monkeypatch.setattr("pkport.main.psutil.Process", factory)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda ps, timeout=2: (list(ps), []))

    result = kill_rows(
        [
            PortRow(port=3000, pids={111}, names={"node"}),
            PortRow(port=8080, pids={222}, names={"node"}),
        ]
    )

    _check(result.killed == [111], f"expected 111 killed, got: {result.killed!r}")


def test_kill_rows_passes_a_single_row_result_through(monkeypatch):
    row = PortRow(port=8080, pids={111}, names={"node"})
    proc = _FakeProcess(111)
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)
    monkeypatch.setattr("pkport.main.psutil.wait_procs", lambda ps, timeout=2: ([proc], []))

    result = kill_rows([row])

    _check(
        "Killed PID 111" in result.message,
        f"expected the single-row wording, got: {result.message!r}",
    )


def test_kill_rows_force_escalates_every_stubborn_row(monkeypatch):
    rows = [
        PortRow(port=3000, pids={111}, names={"node"}),
        PortRow(port=8080, pids={222}, names={"python"}),
    ]
    procs = {111: _FakeProcess(111), 222: _FakeProcess(222)}

    def wait_procs(ps, timeout=2):
        gone = [p for p in ps if p.kill_calls]
        return gone, [p for p in ps if not p.kill_calls]

    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: procs[pid])
    monkeypatch.setattr("pkport.main.psutil.wait_procs", wait_procs)

    result = kill_rows(rows, force=True)

    _check(result.killed == [111, 222], f"expected both pids killed, got: {result.killed!r}")
    _check(result.escalated == 2, f"expected escalated 2, got: {result.escalated!r}")
    _check(
        "Killed 2 process(es) on ports 3000, 8080" in result.message
        and "2 process(es) killed after escalation" in result.message,
        f"expected the batch escalation wording, got: {result.message!r}",
    )
    _check(result.exit_code == EXIT_OK, f"expected EXIT_OK, got: {result.exit_code}")
    _check(result.color == "green", f"expected green, got: {result.color!r}")


def test_picker_passes_force_through_to_the_batch_kill(monkeypatch):
    rows = [PortRow(port=8080, pids={123}, names={"node"})]
    picks = {"n": 0}
    seen = {}

    def fake_select(*args, **kwargs):
        picks["n"] += 1
        return rows if picks["n"] == 1 else None

    def fake_kill_rows(picked, **kwargs):
        seen.update(kwargs)
        return KillResult(message="Killed PID 123 (node) on port 8080", killed=[123])

    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    monkeypatch.setattr("pkport.main.select_row", fake_select)
    monkeypatch.setattr("pkport.main.confirm_kill", lambda picked: True)
    monkeypatch.setattr("pkport.main.kill_rows", fake_kill_rows)
    monkeypatch.setattr("pkport.main.click.clear", lambda: None)
    monkeypatch.setattr("pkport.main.click.echo", lambda msg="", **kwargs: None)

    interactive_tui("test", force=True)

    _check(seen.get("force") is True, f"expected force forwarded to kill_rows(), got: {seen!r}")


def test_group_toggle_collapses_duplicate_listeners(monkeypatch):
    rows = [
        PortRow(port=3000, pids={111}, names={"Code.exe"}, cpu=1.0),
        PortRow(port=3001, pids={111}, names={"Code.exe"}, cpu=1.0),
        PortRow(port=8080, pids={222}, names={"node"}, cpu=2.0),
    ]

    result, choices = _drive_select_row(monkeypatch, "g\r", rows)

    body = _rows_of(choices)
    _check(len(body) == 2, f"expected the duplicates to collapse, got {len(body)} rows")
    _check(
        "PORTS" in _title(choices[0]), f"expected the grouped header, got: {_title(choices[0])!r}"
    )
    picked = _picked(result)
    if not picked or not isinstance(picked[0], ProcessRow):
        raise AssertionError(f"expected a ProcessRow pick, got: {picked!r}")
    _check(
        picked[0].ports == {3000, 3001},
        f"expected both ports on the pick, got: {picked[0].ports!r}",
    )


def _docker_run(monkeypatch, *, stdout="", returncode=0, raises=None):
    """Point the Docker probe at a canned answer and record every invocation."""
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if raises is not None:
            raise raises
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")

    monkeypatch.setattr("pkport.main.shutil.which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr("pkport.main.subprocess.run", fake_run)
    return calls


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("0.0.0.0:5432->5432/tcp", {5432}),
        ("[::]:5432->5432/tcp", {5432}),
        # the host port is the left-hand side, not the container port
        ("0.0.0.0:80->8080/tcp", {80}),
        ("0.0.0.0:5432->5432/tcp, [::]:5432->5432/tcp", {5432}),
        ("0.0.0.0:80->80/tcp, 0.0.0.0:443->443/tcp", {80, 443}),
        ("8000-8010->8000-8010/tcp", set(range(8000, 8011))),
        ("", set()),
        ("5432/tcp", set()),  # exposed, never published
        ("0.0.0.0:5432->5432/udp", set()),  # a tcp scan can't own a udp mapping
        ("0.0.0.0:abc->abc/tcp", set()),
        ("8000-7999->8000-7999/tcp", set()),  # inverted range
    ],
)
def test_published_ports_parses_a_docker_port_field(field, expected):
    got = _published_ports(field)
    _check(got == expected, f"{field!r} -> {got!r}, expected {expected!r}")


def test_parse_docker_ps_maps_host_ports_to_names():
    stdout = "web\t0.0.0.0:3000->3000/tcp\n\ndb\t0.0.0.0:5432->5432/tcp, [::]:5432->5432/tcp\n"
    mapping = _parse_docker_ps(stdout)
    _check(mapping == {3000: "web", 5432: "db"}, f"unexpected mapping {mapping!r}")


def test_parse_docker_ps_ignores_blank_and_nameless_lines():
    mapping = _parse_docker_ps("\n\t0.0.0.0:80->80/tcp\n")
    _check(mapping == {}, f"expected no mapping, got {mapping!r}")


def test_docker_containers_absent_cli_returns_empty(monkeypatch):
    monkeypatch.setattr("pkport.main.shutil.which", lambda name: None)
    _check(docker_containers() == {}, "expected {} when the docker CLI is absent")


def test_docker_containers_daemon_down_returns_empty(monkeypatch):
    _docker_run(monkeypatch, returncode=1)
    _check(docker_containers() == {}, "expected {} when the daemon is not running")


def test_docker_containers_timeout_returns_empty(monkeypatch):
    _docker_run(monkeypatch, raises=subprocess.TimeoutExpired("docker ps", 2))
    _check(docker_containers() == {}, "expected {} on a timed-out query")


def test_docker_containers_oserror_returns_empty(monkeypatch):
    _docker_run(monkeypatch, raises=OSError("no such binary"))
    _check(docker_containers() == {}, "expected {} when the probe cannot start")


def test_docker_containers_caches_within_ttl(monkeypatch):
    calls = _docker_run(monkeypatch, stdout="web\t0.0.0.0:3000->3000/tcp\n")
    first = docker_containers()
    second = docker_containers()
    _check(first == second == {3000: "web"}, f"unexpected mapping {first!r}")
    _check(len(calls) == 1, f"expected one docker call, got {len(calls)}")


def test_docker_containers_caches_a_failure_too(monkeypatch):
    """A stopped daemon must not be re-shelled on every 2s refresh tick."""
    calls = _docker_run(monkeypatch, returncode=1)
    docker_containers()
    docker_containers()
    _check(len(calls) == 1, f"expected the failure to be cached, got {len(calls)} calls")


def test_docker_containers_refetches_when_cache_is_bypassed(monkeypatch):
    calls = _docker_run(monkeypatch, stdout="web\t0.0.0.0:3000->3000/tcp\n")
    docker_containers()
    docker_containers(use_cache=False)
    _check(len(calls) == 2, f"expected a second docker call, got {len(calls)}")
    _check(DOCKER_CACHE_TTL > 0, "the container cache needs a positive TTL")


def test_annotate_containers_does_not_ask_docker_without_a_proxy(monkeypatch):
    calls = _docker_run(monkeypatch, stdout="web\t0.0.0.0:3000->3000/tcp\n")
    rows = [PortRow(port=3000, pids={111}, names={"node"})]
    annotate_containers(rows)
    _check(calls == [], f"docker must not run for a plain process, got {calls!r}")
    _check(rows[0].containers == set(), f"expected no container, got {rows[0].containers!r}")


def test_annotate_containers_names_the_container(monkeypatch):
    _docker_run(monkeypatch, stdout="web\t0.0.0.0:3000->3000/tcp\n")
    rows = [PortRow(port=3000, pids={111}, names={"com.docker.backend"})]
    annotate_containers(rows)
    _check(rows[0].containers == {"web"}, f"expected web, got {rows[0].containers!r}")


def test_annotate_containers_leaves_unmapped_ports_alone(monkeypatch):
    _docker_run(monkeypatch, stdout="web\t0.0.0.0:3000->3000/tcp\n")
    rows = [PortRow(port=9999, pids={111}, names={"docker-proxy"})]
    annotate_containers(rows)
    _check(rows[0].containers == set(), f"expected nothing, got {rows[0].containers!r}")


def test_scan_ports_annotates_whatever_the_scan_produced(monkeypatch):
    produced = [PortRow(port=3000, pids={111}, names={"com.docker.backend"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **kwargs: produced)
    _docker_run(monkeypatch, stdout="web\t0.0.0.0:3000->3000/tcp\n")
    rows = scan_ports()
    _check(rows is produced, "expected the scan result to be returned as-is")
    _check(produced[0].containers == {"web"}, f"expected web, got {produced[0].containers!r}")


def test_format_row_shows_the_container_beside_the_process():
    row = PortRow(port=3000, pids={111}, names={"com.docker.backend"}, containers={"web"})
    line = format_row(row)
    _check("com.docker.backend (web)" in line, f"expected the container annotation, got: {line!r}")


def test_format_row_without_a_container_is_unchanged():
    line = format_row(PortRow(port=3000, pids={111}, names={"node"}))
    _check("node" in line and "(" not in line, f"expected no annotation, got: {line!r}")


def test_group_by_process_carries_the_container():
    rows = [
        PortRow(port=3000, pids={111}, names={"com.docker.backend"}, containers={"web"}),
        PortRow(port=3001, pids={111}, names={"com.docker.backend"}, containers={"web"}),
    ]
    groups = group_by_process(rows)
    _check(len(groups) == 1, f"expected one group, got {len(groups)}")
    _check(groups[0].containers == {"web"}, f"expected web, got {groups[0].containers!r}")


def _fake_proc(*, cwd=None, exe=None):
    """A process stand-in whose cwd()/exe() can be a value or a raised exception."""

    class Fake:
        def cwd(self):
            if isinstance(cwd, Exception):
                raise cwd
            return cwd

        def exe(self):
            if isinstance(exe, Exception):
                raise exe
            return exe

    return Fake()


def _project_fixture(tmp_path):
    """Two listeners: pid 111 inside the project, pid 222 in somebody else's."""
    return tmp_path.resolve(), [
        PortRow(port=3000, pids={111}, names={"node"}),
        PortRow(port=5432, pids={222}, names={"postgres"}),
    ]


def test_project_root_finds_the_repository_root(tmp_path):
    (tmp_path / ".git").mkdir()
    nested = tmp_path / "src" / "pkg"
    nested.mkdir(parents=True)
    found = project_root(nested)
    _check(found == tmp_path.resolve(), f"expected {tmp_path}, got {found}")


def test_project_root_falls_back_to_the_start_directory(tmp_path):
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    found = project_root(nested)
    _check(found == nested.resolve(), f"expected the start directory, got {found}")


@pytest.mark.parametrize(
    ("cwd_rel", "exe_rel", "denied", "expected"),
    [
        ("server", None, None, True),  # cwd inside the project
        (None, ".venv/bin/python", None, True),  # interpreter inside the project
        (None, "node_modules/.bin/vite", "cwd", True),  # cwd denied, exe still matches
        ("../elsewhere", None, None, False),  # outside the project
        (None, None, "both", False),  # neither leg readable
    ],
    ids=["cwd", "exe", "cwd-denied", "outside", "both-denied"],
)
def test_belongs_to_project(monkeypatch, tmp_path, cwd_rel, exe_rel, denied, expected):
    """Either leg inside the project is enough: cwd is the true signal, exe the fallback."""
    root = tmp_path.resolve()
    cwd = str(root / cwd_rel) if cwd_rel else None
    exe = str(root / exe_rel) if exe_rel else None
    if denied in ("cwd", "both"):
        cwd = psutil.AccessDenied(111)
    if denied == "both":
        exe = psutil.NoSuchProcess(111)
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: _fake_proc(cwd=cwd, exe=exe))

    got = _belongs_to_project(111, root)

    _check(got is expected, f"cwd={cwd!r} exe={exe!r} -> {got!r}, expected {expected!r}")


def test_in_project_reads_each_process_once(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    calls = []

    def fake_process(pid):
        calls.append(pid)
        return _fake_proc(cwd=str(root))

    monkeypatch.setattr("pkport.main.psutil.Process", fake_process)
    row = PortRow(port=3000, pids={111, 222})
    _check(in_project(row, root), "expected the row to match")
    after_first = len(calls)
    _check(after_first == 1, f"any() should stop at the first match, got {after_first} reads")
    _check(in_project(row, root), "expected the cached answer to match")
    _check(len(calls) == after_first, f"expected no re-read, got {len(calls)} reads")


def _run_project_listing(monkeypatch, root, rows, inside_pids=()):
    """Run `pkport -l --filter-cwd` headlessly; return (joined output, raw lines).

    Pids listed in `inside_pids` report a working directory inside `root`; every other pid
    reports none, which is the Windows case the filter has to survive.
    """
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _fake_proc(cwd=str(root) if pid in inside_pids else None),
    )
    messages = _record_echo(monkeypatch)

    list_plain(project=root)

    return " ".join(messages), messages


def test_list_plain_narrows_to_the_project(monkeypatch, tmp_path):
    root, rows = _project_fixture(tmp_path)

    body, _ = _run_project_listing(monkeypatch, root, rows, inside_pids={111})

    _check("3000" in body, f"expected the project's port, got: {body!r}")
    _check("5432" not in body, f"expected the other project's port hidden, got: {body!r}")


def test_list_plain_fails_open_when_nothing_matches(monkeypatch, tmp_path):
    rows = [PortRow(port=5432, pids={222}, names={"postgres"})]

    body, _ = _run_project_listing(monkeypatch, tmp_path.resolve(), rows)

    _check("showing all ports" in body, f"expected the fallback note, got: {body!r}")
    _check("5432" in body, f"expected the row to survive the fallback, got: {body!r}")


def test_list_plain_marks_the_project_filter(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    rows = [PortRow(port=3000, pids={111}, names={"node"})]

    _, lines = _run_project_listing(monkeypatch, root, rows, inside_pids={111})

    _check(
        "[project]" in lines[0],
        f"expected the marker on the header line, got: {lines[0]!r}",
    )


def test_list_plain_has_no_marker_without_a_project(monkeypatch):
    monkeypatch.setattr(
        "pkport.main.collect_listening_ports",
        lambda **_: [PortRow(port=3000, pids={111}, names={"node"})],
    )
    messages = _record_echo(monkeypatch)

    list_plain()

    _check(
        "[project]" not in messages[0],
        f"expected no marker on the header line, got: {messages[0]!r}",
    )


def _drive_project_picker(monkeypatch, root, rows):
    """Press f then q in the picker; return the header title and the visible row titles."""
    _, choices = _drive_select_row(monkeypatch, "fq", rows, project=root)
    return _title(choices[0]), [_title(choice) for choice in _rows_of(choices)]


def test_select_row_project_filter_narrows_the_list(monkeypatch, tmp_path):
    root, rows = _project_fixture(tmp_path)
    monkeypatch.setattr(
        "pkport.main.psutil.Process",
        lambda pid: _fake_proc(cwd=str(root) if pid == 111 else None),
    )

    header, titles = _drive_project_picker(monkeypatch, root, rows)

    _check(len(titles) == 1, f"expected only the project's row, got {len(titles)}")
    _check("3000" in titles[0], f"expected port 3000, got: {titles[0]!r}")
    _check("[project]" in header, f"expected the marker, got: {header!r}")


def test_select_row_project_filter_fails_open(monkeypatch, tmp_path):
    root = tmp_path.resolve()
    rows = [PortRow(port=5432, pids={222}, names={"postgres"})]
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: _fake_proc(cwd=None, exe=None))

    header, titles = _drive_project_picker(monkeypatch, root, rows)

    _check(len(titles) == 1, f"expected the row to survive the fallback, got {len(titles)}")
    _check("showing all" in header, f"expected the fallback note in the header, got: {header!r}")


def test_select_row_project_key_is_a_no_op_without_a_project(monkeypatch):
    rows = [PortRow(port=3000, pids={111}, names={"node"})]

    _, choices = _drive_select_row(monkeypatch, "fq", rows)

    body = _rows_of(choices)
    _check(len(body) == 1, f"expected the list unchanged, got {len(body)}")
    _check("[project]" not in _title(choices[0]), "expected no marker without a project")


def _query_rows():
    return [
        PortRow(port=3000, pids={111}, names={"node"}),
        PortRow(port=5432, pids={222}, names={"postgres"}),
        PortRow(port=8080, pids={333}, names={"python"}),
    ]


def _drive_paused(monkeypatch, chunks, rows, project=None):
    """Drive the picker, sending each chunk after a pause.

    Escape has to arrive on its own: the parser waits for the following key to decide whether
    it is Alt-something, so `\\x1bq` sent as one string is read as a single Alt+q.
    """
    captured = {}
    _spy_on_select(monkeypatch, captured)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):

        def feeder():
            for chunk in chunks:
                time.sleep(0.1)
                pipe.send_text(chunk)

        threading.Thread(target=feeder, daemon=True).start()
        result = select_row(rows, rescan=lambda show_paths: rows, project=project or None)
    return result, captured["ic"].choices


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("8080", True),  # port
        ("80", True),  # port substring
        ("node", True),  # process name
        ("NODE", True),  # case-insensitive
        ("agniv", True),  # user
        ("web", True),  # container
        ("999", False),  # the PID is not a search field
        ("42.0", False),  # nor is the rendered CPU
    ],
)
def test_matches_query_is_scoped_to_searchable_fields(query, expected):
    row = PortRow(
        port=8080,
        pids={999},
        names={"node"},
        users={"agniv"},
        containers={"web"},
        cpu=42.0,
    )
    got = _matches_query(row, query)
    _check(got is expected, f"{query!r} -> {got!r}, expected {expected!r}")


def test_typing_a_query_narrows_the_list(monkeypatch):
    _, choices = _drive_select_row(monkeypatch, "/post\rq", _query_rows())

    titles = [_title(choice) for choice in _rows_of(choices)]
    _check(len(titles) == 1, f"expected one matching row, got: {titles!r}")
    _check("5432" in titles[0], f"expected postgres, got: {titles!r}")


def test_filtering_keeps_the_header_and_hint(monkeypatch):
    _, choices = _drive_select_row(monkeypatch, "/post\rq", _query_rows())

    _check(isinstance(choices[0], questionary.Separator), "expected the header first")
    _check("PORT" in _title(choices[0]), f"expected the columns, got: {_title(choices[0])!r}")
    _check(choices[-1].title == HINT, f"expected the hint last, got: {choices[-1].title!r}")


def test_letters_type_into_the_query_instead_of_running_commands(monkeypatch):
    # 'p' is the PATH toggle, so a filter that bound every printable key could never find
    # "postgres"; the command must be inert while the operator is typing.
    _, choices = _drive_select_row(monkeypatch, "/po\rq", _query_rows())

    header = _title(choices[0])
    titles = [_title(choice) for choice in _rows_of(choices)]
    _check(len(titles) == 1 and "5432" in titles[0], f"'p' should have been typed, got: {titles!r}")
    _check("PATH" not in header, f"'p' must not have toggled paths, got: {header!r}")


def test_commands_work_again_once_the_query_is_committed(monkeypatch):
    _, choices = _drive_select_row(monkeypatch, "/post\rpq", _query_rows())

    header = _title(choices[0])
    _check("PATH" in header, f"'p' should toggle paths when not typing, got: {header!r}")


def test_enter_while_typing_commits_the_query_instead_of_killing(monkeypatch):
    result, _ = _drive_select_row(monkeypatch, "/post\rq", _query_rows())

    _check(result is None, f"Enter must not pick while typing, got: {result!r}")


def test_backspace_edits_the_query(monkeypatch):
    _, choices = _drive_select_row(monkeypatch, "/postx\x7f\rq", _query_rows())

    titles = [_title(choice) for choice in _rows_of(choices)]
    _check(len(titles) == 1 and "5432" in titles[0], f"expected postgres only, got: {titles!r}")


def test_escape_clears_the_query(monkeypatch):
    _, choices = _drive_paused(monkeypatch, ["/post", "\x1b", "q"], _query_rows())

    titles = [_title(choice) for choice in _rows_of(choices)]
    _check(len(titles) == 3, f"expected every row back, got: {titles!r}")


def test_a_query_that_matches_nothing_shows_every_row(monkeypatch):
    # the box reports the miss (see the token tests); the list must not go dead
    _, choices = _drive_select_row(monkeypatch, "/zzz\rq", _query_rows())

    titles = [_title(choice) for choice in _rows_of(choices)]
    _check(len(titles) == 3, f"expected a fail-open rather than a dead list, got: {titles!r}")


@pytest.mark.parametrize(
    ("state", "expected_style", "expected_text"),
    [
        (
            {"query": "", "filtering": False, "query_missed": False},
            "class:searchbox-idle",
            "type to filter",
        ),
        (
            {"query": "po", "filtering": True, "query_missed": False},
            "class:searchbox-active",
            "/ po▏",
        ),
        (
            {"query": "po", "filtering": False, "query_missed": False},
            "class:searchbox",
            "/ po",
        ),
        (
            {"query": "zzz", "filtering": True, "query_missed": True},
            "class:searchbox-miss",
            "no match",
        ),
    ],
    ids=["idle", "typing", "committed", "miss"],
)
def test_search_box_tokens(state, expected_style, expected_text):
    tokens = _search_box_tokens(state)

    _check(tokens[0][0] == expected_style, f"expected {expected_style}, got: {tokens!r}")
    _check(
        any(expected_text in token[1] for token in tokens),
        f"expected {expected_text!r}, got: {tokens!r}",
    )


def test_the_search_box_sits_above_the_rows(monkeypatch):
    captured = {}
    _drive_select_row(monkeypatch, "q", _query_rows(), capture=captured)
    question = captured["question"]

    kinds = []
    for window in question.application.layout.find_all_windows():
        if window.style == "class:searchbox-window":
            kinds.append("box")
        elif isinstance(window.content, InquirerControl):
            kinds.append("rows")
        else:
            kinds.append("other")

    _check("box" in kinds, f"expected the search box in the layout, got: {kinds!r}")
    _check("rows" in kinds, f"expected the choice list in the layout, got: {kinds!r}")
    _check(
        kinds.index("box") < kinds.index("rows"),
        f"the search box must come before the rows, got: {kinds!r}",
    )


def test_the_search_box_renders_bordered_and_titled():
    rows = _query_rows()
    buffer = io.StringIO()

    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=PlainTextOutput(buffer)),
    ):
        pipe.send_text("/post\rq")
        select_row(rows, rescan=lambda show_paths: rows)

    text = buffer.getvalue()
    _check("| filter |" in text, f"expected the box title, got: {text[-300:]!r}")
    _check("/ post" in text, f"expected the query inside the box, got: {text[-300:]!r}")
    _check("┌" in text and "└" in text, f"expected a drawn border, got: {text[-300:]!r}")


def test_row_payload_has_the_documented_shape():
    row = PortRow(port=3000, pids={111, 222}, names={"node"}, users={"agniv"}, cpu=1.5)

    payload = row_payload(row)

    _check(
        payload
        == {
            "port": 3000,
            "pids": [111, 222],
            "names": ["node"],
            "users": ["agniv"],
            "cpu": 1.5,
        },
        f"unexpected payload: {payload!r}",
    )


def test_row_payload_keeps_an_unknown_cpu_as_null():
    payload = row_payload(PortRow(port=3000, pids={111}, names={"node"}))

    _check(payload["cpu"] is None, f"expected null style cpu, got: {payload['cpu']!r}")


def test_row_payload_uses_empty_lists_not_null_for_unreadable_sets():
    # a process genuinely named "?" must stay distinguishable from a denied one
    payload = row_payload(PortRow(port=3000))

    _check(payload["pids"] == [], f"expected an empty pids list, got: {payload['pids']!r}")
    _check(payload["names"] == [], f"expected an empty names list, got: {payload['names']!r}")
    _check(payload["users"] == [], f"expected an empty users list, got: {payload['users']!r}")


def test_row_payload_includes_paths_only_when_requested():
    row = PortRow(port=3000, pids={111}, names={"node"}, paths={r"C:\node.exe"})

    _check("paths" not in row_payload(row), "paths must be opt-in")

    payload = row_payload(row, show_paths=True)
    _check(payload["paths"] == [r"C:\node.exe"], f"unexpected paths: {payload['paths']!r}")


def test_row_payload_does_not_leak_presentation():
    # the warning marker and the column padding belong to format_row, not to JSON
    dumped = json.dumps(
        row_payload(PortRow(port=135, pids={4}, names={"System"})), ensure_ascii=False
    )

    _check(dumped.isascii(), f"presentation must not leak into JSON, got: {dumped!r}")


def test_list_plain_json_is_parseable(monkeypatch):
    rows = [PortRow(port=3000, pids={111}, names={"node"}, users={"agniv"}, cpu=1.5)]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    messages = _record_echo(monkeypatch)

    list_plain(as_json=True)

    payload = json.loads("".join(messages))
    _check(len(payload) == 1 and payload[0]["port"] == 3000, f"unexpected payload: {payload!r}")


def test_list_plain_json_prints_an_empty_array(monkeypatch):
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: [])
    messages = _record_echo(monkeypatch)

    list_plain(as_json=True)

    _check(json.loads("".join(messages)) == [], f"expected [], got: {messages!r}")


def test_list_plain_json_keeps_the_fallback_note_off_stdout(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "pkport.main.collect_listening_ports",
        lambda **_: [PortRow(port=5432, pids={222}, names={"postgres"})],
    )
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: _fake_proc(cwd=None, exe=None))
    streams = {"out": [], "err": []}

    def echo(msg="", err=False, **kwargs):
        streams["err" if err else "out"].append(msg)

    monkeypatch.setattr("pkport.main.click.echo", echo)

    list_plain(project=tmp_path.resolve(), as_json=True)

    rows = json.loads("".join(streams["out"]))
    _check(len(rows) == 1, f"stdout must stay parseable, got: {streams['out']!r}")
    _check(
        any("showing all ports" in m for m in streams["err"]),
        f"expected the note on stderr, got: {streams['err']!r}",
    )


def test_cli_json_implies_the_listing(monkeypatch):
    rows = [PortRow(port=3000, pids={111}, names={"node"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)

    result = CliRunner().invoke(main, ["--json"])

    _check(result.exit_code == 0, f"expected exit 0, got: {result.exit_code}")
    payload = json.loads(result.output)
    _check(payload[0]["port"] == 3000, f"unexpected payload: {payload!r}")


def test_cli_json_prints_no_banner(monkeypatch):
    monkeypatch.setattr(
        "pkport.main.collect_listening_ports",
        lambda **_: [PortRow(port=3000, pids={111}, names={"node"})],
    )

    result = CliRunner().invoke(main, ["-l", "--json"])

    _check(
        result.output.lstrip().startswith("["), f"expected raw JSON, got: {result.output[:80]!r}"
    )


def test_cli_json_adds_paths_when_asked(monkeypatch):
    row = PortRow(port=3000, pids={111}, names={"node"}, paths={r"C:\node.exe"})
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: [row])

    result = CliRunner().invoke(main, ["-l", "--json", "--paths"])

    payload = json.loads(result.output)
    _check(payload[0]["paths"] == [r"C:\node.exe"], f"unexpected payload: {payload!r}")


def test_cli_json_refuses_to_describe_a_kill(monkeypatch):
    monkeypatch.setattr(
        "pkport.main.collect_listening_ports",
        lambda **_: [PortRow(port=8080, pids={123}, names={"node"})],
    )

    result = CliRunner().invoke(main, ["-k", "8080", "-y", "--json"])

    _check(result.exit_code == 2, f"expected a usage error, got: {result.exit_code}")
    _check("--json describes the listing" in result.output, f"got: {result.output!r}")


def test_select_row_can_start_with_the_path_column(monkeypatch):
    # `pkport --paths` on a TTY must seed the picker, not be a silent no-op
    rows = [PortRow(port=3000, pids={111}, names={"node"}, paths={r"C:\node.exe"})]

    _, choices = _drive_select_row(monkeypatch, "q", rows, show_paths=True)

    _check(
        _title(choices[0]).endswith("PATH"),
        f"expected the PATH column from the start, got: {_title(choices[0])!r}",
    )


def test_select_row_starts_without_the_path_column(monkeypatch):
    rows = [PortRow(port=3000, pids={111}, names={"node"}, paths={r"C:\node.exe"})]

    _, choices = _drive_select_row(monkeypatch, "q", rows)

    _check(
        not _title(choices[0]).endswith("PATH"),
        f"PATH must stay opt-in, got: {_title(choices[0])!r}",
    )


def _listing_output(monkeypatch, **kwargs):
    messages = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg="", **kw: messages.append(msg))
    rows = [
        PortRow(port=9000, pids={1}, names={"alpha"}, cpu=0.0),
        PortRow(port=3000, pids={2}, names={"zulu"}, cpu=9.0),
    ]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    list_plain(**kwargs)
    return messages


def test_sort_rows_by_cpu_is_descending_with_unknowns_last():
    rows = [
        PortRow(port=3000, cpu=None),
        PortRow(port=8080, cpu=0.0),
        PortRow(port=5000, cpu=42.0),
    ]

    ordered = [row.port for row in sort_rows(rows, "cpu")]

    # an unreadable sample must not masquerade as idle
    _check(ordered == [5000, 8080, 3000], f"got: {ordered!r}")


def test_sort_rows_by_cpu_breaks_ties_by_port():
    rows = [PortRow(port=port, cpu=2.0) for port in (9000, 3000, 6000)]

    ordered = [row.port for row in sort_rows(rows, "cpu")]

    _check(ordered == [3000, 6000, 9000], f"expected port ascending on ties, got: {ordered!r}")


def test_sort_rows_by_cpu_breaks_unknown_ties_by_port():
    rows = [PortRow(port=port, cpu=None) for port in (9000, 3000)]

    ordered = [row.port for row in sort_rows(rows, "cpu")]

    _check(ordered == [3000, 9000], f"got: {ordered!r}")


def test_sort_rows_by_name():
    rows = [
        PortRow(port=3000, names={"node"}),
        PortRow(port=8080, names={"Code.exe"}),
        PortRow(port=5000, names={"python"}),
    ]

    ordered = [row.port for row in sort_rows(rows, "name")]

    # case-insensitive: Code.exe, node, python
    _check(ordered == [8080, 3000, 5000], f"got: {ordered!r}")


def test_sort_rows_defaults_to_port():
    rows = [PortRow(port=port) for port in (9000, 3000)]

    _check([row.port for row in sort_rows(rows)] == [3000, 9000], "default must be port")


def test_sorts_a_grouped_row_by_its_lowest_port():
    group = ProcessRow(pids={111}, ports={5000, 3000}, names={"node"})

    _check([row for row in sort_rows([group], "port")] == [group], "a lone group sorts stably")
    _check(min(row_ports(sort_rows([group], "port")[0])) == 3000, "expected the lowest port")


def test_default_listing_order_matches_an_explicit_port_sort(monkeypatch):
    default = _listing_output(monkeypatch)
    explicit = _listing_output(monkeypatch, sort="port")

    _check(default == explicit, f"default must equal --sort port, got: {default!r} vs {explicit!r}")
    _check("3000" in default[1], f"expected 3000 first, got: {default!r}")


def test_list_plain_sorts_by_cpu(monkeypatch):
    messages = _listing_output(monkeypatch, sort="cpu")

    _check("3000" in messages[1], f"expected the busier port first, got: {messages!r}")


def test_cli_sort_cpu_orders_the_table(monkeypatch):
    rows = [
        PortRow(port=3000, pids={1}, names={"alpha"}, cpu=0.0),
        PortRow(port=8080, pids={2}, names={"beta"}, cpu=9.9),
    ]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)

    result = CliRunner().invoke(main, ["-l", "--sort", "cpu"])

    _check(result.exit_code == 0, f"expected exit 0, got: {result.exit_code}")
    _check(
        result.output.index("8080") < result.output.index("3000"),
        f"expected 8080 before 3000, got: {result.output!r}",
    )


def test_cli_sort_rejects_an_unknown_key(monkeypatch):
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: [])

    result = CliRunner().invoke(main, ["-l", "--sort", "memory"])

    _check(result.exit_code == 2, f"expected a usage error, got: {result.exit_code}")


def test_select_row_starts_sorted_by_cpu(monkeypatch):
    rows = [
        PortRow(port=3000, pids={111}, names={"alpha"}, cpu=0.0),
        PortRow(port=8080, pids={222}, names={"beta"}, cpu=9.9),
    ]

    _, choices = _drive_select_row(monkeypatch, "q", rows, sort="cpu")

    titles = [_title(choice) for choice in _rows_of(choices)]
    _check("8080" in titles[0], f"expected 8080 first, got: {titles!r}")


def test_resorting_keeps_the_pointer_on_the_same_port(monkeypatch):
    # cpu samples move between scans, so the order changes; the pointer must follow the port
    rows = [
        PortRow(port=3000, pids={111}, names={"alpha"}, cpu=9.0),
        PortRow(port=8080, pids={222}, names={"beta"}, cpu=1.0),
    ]
    refreshed = [
        PortRow(port=3000, pids={111}, names={"alpha"}, cpu=0.1),
        PortRow(port=8080, pids={222}, names={"beta"}, cpu=5.0),
    ]

    result, _ = _drive_select_row(
        monkeypatch, "\x0er\r", rows, rescan=lambda show_paths: refreshed, sort="cpu"
    )

    # down was on 8080 while it sorted second; after the refresh it sorts first
    _check([row_ports(row) for row in _picked(result)] == [[8080]], f"got: {result!r}")


def _listener():
    """A real listening socket on an ephemeral loopback port; the caller closes it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock


def test_wait_has_its_own_exit_code():
    codes = {EXIT_OK, EXIT_NOTHING, EXIT_BLOCKED, EXIT_TIMEOUT}

    _check(len(codes) == 4, f"a timeout must not collide with the kill codes, got: {codes!r}")


def test_port_is_listening_tracks_a_real_listener():
    sock = _listener()
    port = sock.getsockname()[1]
    try:
        _check(_port_is_listening(port), "expected the bound socket to be visible")
    finally:
        sock.close()

    _check(not _port_is_listening(port), "expected the port to read clear after the close")


def test_wait_returns_immediately_when_the_port_is_free():
    sock = _listener()
    port = sock.getsockname()[1]
    sock.close()

    started = time.monotonic()
    code = wait_for_port(port, timeout=5)

    _check(code == EXIT_OK, f"expected EXIT_OK, got: {code}")
    _check(time.monotonic() - started < 1.0, "an already free port must not be waited on")


def test_wait_returns_as_soon_as_the_port_frees():
    sock = _listener()
    port = sock.getsockname()[1]
    threading.Timer(0.4, sock.close).start()

    started = time.monotonic()
    code = wait_for_port(port, timeout=10)
    elapsed = time.monotonic() - started

    _check(code == EXIT_OK, f"expected EXIT_OK, got: {code}")
    _check(elapsed < 5, f"expected a prompt return, took {elapsed:.2f}s")


def test_wait_times_out_while_the_listener_stays():
    sock = _listener()
    port = sock.getsockname()[1]
    try:
        started = time.monotonic()
        code = wait_for_port(port, timeout=0.3)
        elapsed = time.monotonic() - started
    finally:
        sock.close()

    _check(code == EXIT_TIMEOUT, f"expected EXIT_TIMEOUT, got: {code}")
    _check(elapsed >= 0.3, f"returned before the deadline, took {elapsed:.2f}s")


def test_wait_kills_the_holder_before_waiting(monkeypatch):
    sock = _listener()
    port = sock.getsockname()[1]
    killed = []

    def fake_kill_row(row, **_):
        killed.append(row.port)
        sock.close()
        return KillResult(message="Killed PID 111 (node)", killed=[111])

    monkeypatch.setattr(
        "pkport.main.scan_ports",
        lambda **_: [PortRow(port=port, pids={111}, names={"node"})],
    )
    monkeypatch.setattr("pkport.main.kill_row", fake_kill_row)

    code = wait_for_port(port, timeout=5, kill=True)

    _check(code == EXIT_OK, f"expected EXIT_OK, got: {code}")
    _check(killed == [port], f"expected the holder killed first, got: {killed!r}")


def test_wait_passes_force_to_the_kill_it_runs(monkeypatch):
    sock = _listener()
    port = sock.getsockname()[1]
    seen = {}

    def fake_kill_row(row, **kwargs):
        seen.update(kwargs)
        sock.close()
        return KillResult(message="Killed PID 111 (node)", killed=[111])

    monkeypatch.setattr(
        "pkport.main.scan_ports",
        lambda **_: [PortRow(port=port, pids={111}, names={"node"})],
    )
    monkeypatch.setattr("pkport.main.kill_row", fake_kill_row)

    code = wait_for_port(port, timeout=5, kill=True, force=True)

    _check(code == EXIT_OK, f"expected EXIT_OK, got: {code}")
    _check(seen.get("force") is True, f"expected force forwarded to kill_row(), got: {seen!r}")


def test_wait_gives_up_when_the_holder_cannot_be_killed(monkeypatch):
    sock = _listener()
    port = sock.getsockname()[1]
    try:
        monkeypatch.setattr(
            "pkport.main.scan_ports",
            lambda **_: [PortRow(port=port, pids={111}, names={"node"})],
        )
        monkeypatch.setattr(
            "pkport.main.kill_row", lambda row, **_: KillResult(message="refused", refused=1)
        )

        started = time.monotonic()
        code = wait_for_port(port, timeout=5, kill=True)
        elapsed = time.monotonic() - started
    finally:
        sock.close()

    _check(code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got: {code}")
    _check(elapsed < 2, f"a protected holder must not be waited on, took {elapsed:.2f}s")


def test_wait_draws_progress_only_on_a_terminal(monkeypatch):
    sock = _listener()
    port = sock.getsockname()[1]
    threading.Timer(0.4, sock.close).start()
    messages = []
    monkeypatch.setattr(
        "pkport.main.sys",
        SimpleNamespace(stdout=SimpleNamespace(isatty=lambda: True)),
    )
    monkeypatch.setattr("pkport.main.click.echo", lambda msg="", **kw: messages.append(msg))

    code = wait_for_port(port, timeout=5)

    _check(code == EXIT_OK, f"expected EXIT_OK, got: {code}")
    _check(
        any("waiting for port" in message for message in messages),
        f"expected a spinner line, got: {messages!r}",
    )


def test_cli_wait_is_silent_in_a_pipe():
    sock = _listener()
    port = sock.getsockname()[1]
    sock.close()

    result = CliRunner().invoke(main, ["--wait", str(port), "--timeout", "2"])

    _check(result.exit_code == EXIT_OK, f"expected EXIT_OK, got: {result.exit_code}")
    _check(result.output == "", f"a pipe must capture nothing, got: {result.output!r}")


def test_cli_wait_times_out_with_its_own_code():
    sock = _listener()
    port = sock.getsockname()[1]
    try:
        result = CliRunner().invoke(main, ["--wait", str(port), "--timeout", "0.3"])
    finally:
        sock.close()

    _check(result.exit_code == EXIT_TIMEOUT, f"expected exit 3, got: {result.exit_code}")


def test_cli_timeout_requires_wait():
    result = CliRunner().invoke(main, ["--timeout", "5"])

    _check(result.exit_code == 2, f"expected a usage error, got: {result.exit_code}")
    _check("--timeout only applies" in result.output, f"got: {result.output!r}")


def test_cli_wait_does_not_combine_with_the_listing():
    result = CliRunner().invoke(main, ["--wait", "3000", "-l"])

    _check(result.exit_code == 2, f"expected a usage error, got: {result.exit_code}")
    _check("does not combine" in result.output, f"got: {result.output!r}")


def _deny_socket_table(monkeypatch):
    """Make psutil refuse net_connections() the way macOS does for an unprivileged process."""

    def denied(kind="tcp"):
        raise psutil.AccessDenied(1)

    monkeypatch.setattr("pkport.main.psutil.net_connections", denied)


def test_port_check_falls_back_when_the_socket_table_is_denied(monkeypatch):
    sock = _listener()
    port = sock.getsockname()[1]
    _deny_socket_table(monkeypatch)
    try:
        _check(_port_is_listening(port), "expected the connect fallback to see the listener")
    finally:
        sock.close()

    _check(not _port_is_listening(port), "expected the fallback to read it free after the close")


def test_wait_works_when_the_socket_table_is_denied(monkeypatch):
    # the macOS CI leg: net_connections() raises AccessDenied, so --wait must still work
    sock = _listener()
    port = sock.getsockname()[1]
    _deny_socket_table(monkeypatch)
    threading.Timer(0.4, sock.close).start()

    started = time.monotonic()
    code = wait_for_port(port, timeout=10)
    elapsed = time.monotonic() - started

    _check(code == EXIT_OK, f"expected EXIT_OK through the fallback, got: {code}")
    _check(elapsed < 5, f"expected a prompt return, took {elapsed:.2f}s")


def test_wait_times_out_when_the_socket_table_is_denied(monkeypatch):
    sock = _listener()
    port = sock.getsockname()[1]
    _deny_socket_table(monkeypatch)
    try:
        code = wait_for_port(port, timeout=0.4)
    finally:
        sock.close()

    _check(code == EXIT_TIMEOUT, f"expected EXIT_TIMEOUT through the fallback, got: {code}")


# --- UDP and --protocol ---


def test_default_scan_asks_for_tcp_only(monkeypatch):
    kinds = []

    def net_connections(kind="tcp"):
        kinds.append(kind)
        return [_conn(8080, 123)]

    monkeypatch.setattr("pkport.main.psutil.net_connections", net_connections)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports()

    _check(kinds == ["tcp"], f"expected one tcp lookup, got: {kinds!r}")
    _check([row.protocol for row in rows] == ["tcp"], f"expected a tcp row, got: {rows!r}")


def test_protocol_udp_lists_unconnected_udp_sockets(monkeypatch):
    def net_connections(kind="tcp"):
        if kind == "udp":
            return [_udp_conn(5353, 77)]
        return [_conn(8080, 123)]  # a TCP listener must not leak into a udp scan

    monkeypatch.setattr("pkport.main.psutil.net_connections", net_connections)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports(protocol="udp")

    _check(
        [(row.protocol, row.port) for row in rows] == [("udp", 5353)],
        f"expected one udp row on 5353, got: {rows!r}",
    )
    _check(rows[0].pids == {77}, f"expected pid 77, got: {rows[0].pids!r}")
    _check(rows[0].names == {"proc-77"}, f"expected the name read through psutil: {rows[0]!r}")


def test_connected_udp_sockets_are_clients_not_listeners(monkeypatch):
    def net_connections(kind="tcp"):
        return [
            _udp_conn(5353, 77),
            _udp_conn(51000, 88, raddr=("1.1.1.1", 53)),
        ]

    monkeypatch.setattr("pkport.main.psutil.net_connections", net_connections)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports(protocol="udp")

    _check(
        [row.port for row in rows] == [5353],
        f"a UDP socket with a peer is a client on an ephemeral port, got: {rows!r}",
    )


def test_protocol_all_keeps_a_collision_as_two_rows(monkeypatch):
    def net_connections(kind="tcp"):
        if kind == "udp":
            return [_udp_conn(8080, 456)]
        return [_conn(8080, 123)]

    monkeypatch.setattr("pkport.main.psutil.net_connections", net_connections)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports(protocol="all")

    _check(
        [(row.protocol, row.port) for row in rows] == [("tcp", 8080), ("udp", 8080)],
        f"expected tcp then udp on 8080, got: {[(r.protocol, r.port) for r in rows]!r}",
    )
    _check(
        rows[0].pids == {123} and rows[1].pids == {456},
        f"the two owners must not merge: {[r.pids for r in rows]!r}",
    )


def test_the_proto_column_appears_only_when_both_protocols_are_scanned():
    plain = format_header()
    _check("PROTO" not in plain, f"a tcp-only header must not grow a column: {plain!r}")

    header = click.unstyle(format_header(show_protocol=True))
    _check("PROTO" in header, f"expected a PROTO column, got: {header!r}")
    row = PortRow(port=8080, pids={123}, names={"node"}, users={"agniv"}, cpu=0.0)
    line = format_row(row, show_protocol=True)
    _check(len(header) == len(line), f"header and row widths differ: {header!r} vs {line!r}")


def test_the_proto_cell_shows_the_rows_protocol():
    tcp_row = PortRow(port=8080, pids={1}, names={"a"}, users={"u"}, cpu=0.0)
    udp_row = PortRow(port=8080, protocol="udp", pids={2}, names={"b"}, users={"u"}, cpu=0.0)

    _check(format_row(tcp_row, show_protocol=True).split()[1] == "tcp", "expected tcp in PROTO")
    _check(format_row(udp_row, show_protocol=True).split()[1] == "udp", "expected udp in PROTO")


def test_json_carries_protocol_only_when_both_protocols_are_scanned():
    row = PortRow(port=8080, protocol="udp", pids={1})

    _check(
        "protocol" not in row_payload(row),
        "a tcp-only or udp-only listing has no collision to disambiguate",
    )
    _check(
        row_payload(row, show_protocol=True)["protocol"] == "udp",
        f"expected protocol in the mixed listing payload: {row_payload(row, show_protocol=True)!r}",
    )


def test_group_by_process_keeps_protocols_apart():
    rows = [
        PortRow(port=8080, protocol="tcp", pids={1}, names={"node"}),
        PortRow(port=8080, protocol="udp", pids={1}, names={"node"}),
    ]

    grouped = group_by_process(rows)

    _check(
        [(group.protocol, sorted(group.ports)) for group in grouped]
        == [("tcp", [8080]), ("udp", [8080])],
        f"a grouped row lists port numbers, so the protocols stay two rows: {grouped!r}",
    )


def test_sort_ties_break_tcp_before_udp():
    rows = [
        PortRow(port=8080, protocol="udp", pids={2}),
        PortRow(port=8080, protocol="tcp", pids={1}),
    ]

    ordered = sort_rows(rows, "port")

    _check(
        [row.protocol for row in ordered] == ["tcp", "udp"],
        f"expected tcp before udp on one port number, got: {[r.protocol for r in ordered]!r}",
    )


def test_matches_query_finds_the_protocol():
    tcp_row = PortRow(port=8080, pids={1}, names={"node"})
    udp_row = PortRow(port=5353, protocol="udp", pids={2}, names={"node"})

    _check(_matches_query(udp_row, "udp") is True, "expected 'udp' to find a udp row")
    _check(_matches_query(tcp_row, "udp") is False, "expected 'udp' not to find a tcp row")


def test_lsof_asks_udp_without_the_tcp_listen_filter(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="p55\nn*:5353\n")

    monkeypatch.setattr("pkport.main.psutil.net_connections", _table_refused)
    monkeypatch.setattr("pkport.main.subprocess.run", fake_run)
    monkeypatch.setattr("pkport.main.psutil.Process", _FakeProcess)

    rows = collect_listening_ports(protocol="udp")

    _check(len(calls) == 1, f"expected one lsof call, got: {calls!r}")
    _check(
        calls[0][:3] == ["lsof", "-nP", "-iUDP"],
        f"expected the UDP selector, got: {calls[0]!r}",
    )
    _check(
        "-sTCP:LISTEN" not in calls[0],
        f"the TCP listener filter does not apply to UDP, got: {calls[0]!r}",
    )
    _check(
        [(row.protocol, row.port, row.pids) for row in rows] == [("udp", 5353, {55})],
        f"expected one udp row, got: {rows!r}",
    )


def test_lsof_all_runs_once_per_protocol(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr("pkport.main.psutil.net_connections", _table_refused)
    monkeypatch.setattr("pkport.main.subprocess.run", fake_run)

    collect_listening_ports(protocol="all")

    _check(len(calls) == 2, f"expected one call per protocol, got: {calls!r}")
    _check("-iTCP" in calls[0] and "-iUDP" in calls[1], f"expected tcp then udp: {calls!r}")


def test_parse_lsof_sockets_skips_a_connected_udp_socket():
    stdout = "p55\nn*:5353\nn*:51000->1.1.1.1:53\n"

    sockets = _parse_lsof_sockets(stdout, "udp")

    _check(sockets == [(5353, 55)], f"expected only the unconnected socket, got: {sockets!r}")


def test_containers_are_not_annotated_onto_a_udp_row(monkeypatch):
    rows = [
        PortRow(port=5432, protocol="tcp", pids={1}, names={"com.docker.backend"}),
        PortRow(port=5432, protocol="udp", pids={2}, names={"com.docker.backend"}),
    ]
    monkeypatch.setattr("pkport.main.docker_containers", lambda: {5432: "db"})

    annotate_containers(rows)

    _check(rows[0].containers == {"db"}, f"expected the tcp row annotated: {rows[0]!r}")
    _check(
        rows[1].containers == set(),
        "Docker publishes TCP ports; the same number on UDP is someone else",
    )


def test_port_is_listening_reads_udp_when_asked(monkeypatch):
    seen = []

    def net_connections(kind="tcp"):
        seen.append(kind)
        return [_udp_conn(5353, 77)] if kind == "udp" else []

    monkeypatch.setattr("pkport.main.psutil.net_connections", net_connections)

    _check(_port_is_listening(5353, "udp") is True, "expected the udp listener to be seen")
    _check(_port_is_listening(5353, "tcp") is False, "expected no tcp listener on the port")
    _check(seen == ["udp", "tcp"], f"expected one lookup per protocol, got: {seen!r}")


def test_wait_polls_the_selected_protocol(monkeypatch):
    seen = []

    def is_listening(port, protocol="tcp"):
        seen.append((port, protocol))
        return False

    monkeypatch.setattr("pkport.main._port_is_listening", is_listening)

    code = wait_for_port(5353, protocol="udp")

    _check(code == EXIT_OK, f"expected EXIT_OK, got: {code}")
    _check(seen == [(5353, "udp")], f"expected the udp poll, got: {seen!r}")


def test_resolve_port_names_the_protocol_it_looked_for(monkeypatch):
    messages = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg, **kwargs: messages.append(msg))

    row = resolve_port([], 5353, "udp")

    _check(row is None, "expected no row")
    _check(
        any("no UDP process is listening" in message for message in messages),
        f"expected the udp wording, got: {messages!r}",
    )


@pytest.mark.parametrize(
    ("protocol", "expected"),
    [
        ("tcp", "No TCP ports are being listened on."),
        ("udp", "No UDP ports are being listened on."),
        ("all", "No TCP and UDP ports are being listened on."),
    ],
)
def test_the_empty_message_names_the_protocol(protocol, expected):
    _check(
        _empty_scan_message(protocol) == expected,
        f"{protocol!r} -> {_empty_scan_message(protocol)!r}, expected {expected!r}",
    )


def test_list_plain_udp_keeps_the_same_columns(monkeypatch):
    rows = [PortRow(port=5353, protocol="udp", pids={7}, names={"dns"}, users={"u"}, cpu=0.0)]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **kwargs: rows)
    lines = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg, **kwargs: lines.append(msg))

    list_plain(protocol="udp")

    header = click.unstyle(lines[0])
    _check("PROTO" not in header, f"the udp listing keeps the tcp columns: {header!r}")
    _check("5353" in lines[1], f"expected the udp row, got: {lines!r}")


def test_list_plain_json_for_all_protocol_includes_protocol(monkeypatch, capsys):
    rows = [
        PortRow(port=8080, protocol="tcp", pids={1}, names={"a"}, users={"u"}, cpu=0.0),
        PortRow(port=8080, protocol="udp", pids={2}, names={"b"}, users={"u"}, cpu=0.0),
    ]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **kwargs: rows)

    list_plain(as_json=True, protocol="all")

    payload = json.loads(capsys.readouterr().out)
    _check(
        [(item["port"], item["protocol"]) for item in payload] == [(8080, "tcp"), (8080, "udp")],
        f"expected both protocols on the wire, got: {payload!r}",
    )


def test_cli_protocol_udp_is_passed_to_the_scan(monkeypatch):
    seen = {}

    def fake_collect(collect_paths=False, cache=None, protocol="tcp"):
        seen["protocol"] = protocol
        return []

    monkeypatch.setattr("pkport.main.collect_listening_ports", fake_collect)

    result = CliRunner().invoke(main, ["-l", "--protocol", "udp"])

    _check(result.exit_code == 0, f"expected exit 0, got: {result.exit_code} {result.output!r}")
    _check(seen.get("protocol") == "udp", f"expected a udp scan, got: {seen!r}")
    _check("Listening UDP ports" in result.output, f"expected the udp banner: {result.output!r}")


@pytest.mark.parametrize(
    "args", [["-k", "8080", "--protocol", "all"], ["--wait", "8080", "--protocol", "all"]]
)
def test_cli_rejects_protocol_all_where_one_protocol_is_needed(args):
    result = CliRunner().invoke(main, args)

    _check(result.exit_code == 2, f"expected a usage error, got {result.exit_code}")
    _check("one protocol" in result.output, f"expected an explanation, got: {result.output!r}")


# --- user-defined protection (#31) ---


def test_no_config_file_protects_nothing():
    rule = protection()

    _check(rule.ports == frozenset(), f"expected no port rules, got: {rule.ports!r}")
    _check(rule.processes == frozenset(), f"expected no process rules, got: {rule.processes!r}")
    row = PortRow(port=5432, pids={999}, names={"postgres"})
    _check(is_user_protected(row) is False, "an absent config must protect nothing")
    _check(
        protection_warnings(row) == [], f"expected no warnings, got: {protection_warnings(row)!r}"
    )


def test_protect_ports_refuses_the_row_with_a_config_message(tmp_path):
    path = _write_config(tmp_path, "protect_ports = [5432]\n")
    row = PortRow(port=5432, pids={999}, names={"postgres"})

    _check(is_user_protected(row) is True, "expected the port rule to hit")
    _check(is_protected_row(row) is True, "expected the row to count as protected")
    warning = config_warning(row) or ""
    _check(bool(warning), "expected a config warning")
    _check("protected by your config" in warning, f"expected the config wording: {warning!r}")
    _check(
        "protect_ports" in warning and "5432" in warning,
        f"expected the rule and the matched port named: {warning!r}",
    )
    _check(str(path) in warning, f"expected the config path to lift it: {warning!r}")
    _check(
        "crash or destabilize" not in warning,
        f"the system-process wording must not be reused: {warning!r}",
    )


def test_protect_processes_matches_case_insensitively(tmp_path):
    _write_config(tmp_path, 'protect_processes = ["Postgres", "Ollama App.exe"]\n')
    row = PortRow(port=8080, pids={999}, names={"postgres"})

    _check(is_user_protected(row) is True, "expected the name rule to hit, case-insensitively")
    warning = config_warning(row) or ""
    _check(bool(warning), "expected a config warning")
    _check(
        "protect_processes" in warning and "postgres" in warning,
        f"expected the rule and the matched name: {warning!r}",
    )


def test_config_only_protects_the_rows_it_names(tmp_path):
    _write_config(tmp_path, 'protect_ports = [5432]\nprotect_processes = ["postgres"]\n')
    other = PortRow(port=3000, pids={2}, names={"node"})

    _check(is_user_protected(other) is False, "expected an unrelated row to be unprotected")
    _check(config_warning(other) is None, "expected no config warning for it")


def test_malformed_config_warns_on_stderr_and_protects_nothing(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(
        "pkport.main.click.echo", lambda msg="", **kwargs: calls.append((msg, kwargs))
    )
    path = _write_config(tmp_path, "protect_ports = [5432\n")

    rule = protection()

    _check(rule.ports == frozenset(), "a broken config must protect nothing")
    _check(
        not is_user_protected(PortRow(port=5432, pids={999}, names={"postgres"})),
        "a broken config degrades to today's behaviour",
    )
    _check(
        any("ignoring" in msg and str(path) in msg for msg, _ in calls),
        f"expected a warning naming the file, got: {calls!r}",
    )
    _check(all(kwargs.get("err") for _, kwargs in calls), "the warning belongs on stderr")


def test_config_with_wrong_types_warns_and_protects_nothing(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("pkport.main.click.echo", lambda msg="", **kwargs: calls.append(msg))
    _write_config(tmp_path, 'protect_ports = ["5432"]\n')

    _check(protection().ports == frozenset(), "a port list of strings must be refused")
    _check(
        any("protect_ports must be" in msg for msg in calls), f"expected an explanation: {calls!r}"
    )


def test_system_only_row_keeps_the_unchanged_message():
    row = PortRow(port=135, pids={1}, names={"svchost.exe"})

    _check(
        protection_warnings(row) == [system_warning(row)],
        f"expected exactly today's system warning, got: {protection_warnings(row)!r}",
    )


def test_a_row_protected_by_both_rules_reports_both(tmp_path):
    _write_config(tmp_path, 'protect_ports = [135]\nprotect_processes = ["svchost.exe"]\n')
    row = PortRow(port=135, pids={1}, names={"svchost.exe"})

    warnings = protection_warnings(row)

    _check(len(warnings) == 2, f"expected both reasons, got: {warnings!r}")
    _check(warnings[0] == system_warning(row), "the system reason is unchanged")
    _check(
        "protected by your config" in warnings[1]
        and "protect_ports" in warnings[1]
        and "protect_processes" in warnings[1],
        f"expected the config reason naming both rules: {warnings[1]!r}",
    )


def test_a_config_protected_row_renders_with_the_warning_marker(tmp_path):
    _write_config(tmp_path, "protect_ports = [5432]\n")
    posted = PortRow(port=5432, pids={999}, names={"postgres"}, users={"u"}, cpu=0.0)
    plain = PortRow(port=3000, pids={999}, names={"node"}, users={"u"}, cpu=0.0)

    _check("⚠" in format_row(posted), f"expected the protection marker: {format_row(posted)!r}")
    _check(
        "⚠" not in format_row(plain), f"an ordinary row carries no marker: {format_row(plain)!r}"
    )


def test_kill_row_refuses_a_config_protected_port(monkeypatch, tmp_path):
    _write_config(tmp_path, "protect_ports = [5432]\n")
    row = PortRow(port=5432, pids={123}, names={"postgres"})
    proc = _TrackingProcess(123, name="postgres")
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    result = kill_row(row)

    _check(proc.terminated == 0, f"expected no terminate call, got: {proc.terminated}")
    _check(result.user_refused == 1, f"expected a config refusal, got: {result!r}")
    _check(result.refused == 0, "a config refusal must not be counted as system-level")
    _check(
        "protected by your config" in result.message and "system-level" not in result.message,
        f"expected the config wording only: {result.message!r}",
    )
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got {result.exit_code}")


def test_kill_row_refuses_a_config_protected_name_on_the_live_process(monkeypatch, tmp_path):
    _write_config(tmp_path, 'protect_processes = ["postgres"]\n')
    # the scan said "node", but by kill time the PID is a protected name
    row = PortRow(port=8080, pids={123}, names={"node"})
    proc = _TrackingProcess(123, name="postgres")
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    result = kill_row(row)

    _check(proc.terminated == 0, f"expected no terminate call, got: {proc.terminated}")
    _check(
        result.user_refused == 1 and result.refused == 0, f"expected a config refusal: {result!r}"
    )


def test_kill_rows_preflight_stops_on_a_config_protected_row(monkeypatch, tmp_path):
    _write_config(tmp_path, "protect_ports = [5432]\n")
    rows = [
        PortRow(port=5432, pids={123}, names={"postgres"}),
        PortRow(port=3000, pids={456}, names={"node"}),
    ]
    proc = _FakeProcess(123, name="postgres")
    monkeypatch.setattr("pkport.main.psutil.Process", lambda pid: proc)

    result = kill_rows(rows)

    _check(result.killed == [], f"expected nothing killed, got: {result.killed!r}")
    _check("nothing killed" in result.message, f"expected the batch refusal: {result.message!r}")
    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got {result.exit_code}")


def test_cli_kill_refuses_a_config_protected_port_even_with_yes(monkeypatch, tmp_path):
    _write_config(tmp_path, "protect_ports = [5432]\n")
    rows = [PortRow(port=5432, pids={123}, names={"postgres"})]
    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    killed = []
    monkeypatch.setattr("pkport.main.kill_row", lambda row, **_: killed.append(row))

    result = CliRunner().invoke(main, ["--kill", "5432", "-y"])

    _check(result.exit_code == EXIT_BLOCKED, f"expected EXIT_BLOCKED, got {result.exit_code}")
    _check(killed == [], "-y must not bypass the protection")
    _check(
        "protected by your config" in result.output,
        f"expected the config reason: {result.output!r}",
    )
    _check(
        "refusing to kill a process protected by your config" in result.output,
        f"expected the config refusal: {result.output!r}",
    )
    _check("Killed" not in result.output, f"expected no kill: {result.output!r}")


def test_tui_refuses_a_config_protected_row(monkeypatch, tmp_path):
    _write_config(tmp_path, "protect_ports = [5432]\n")
    rows = [PortRow(port=5432, pids={123}, names={"postgres"})]
    picks = {"n": 0}
    echoed = []

    def fake_select(*args, **kwargs):
        picks["n"] += 1
        return rows if picks["n"] == 1 else None

    monkeypatch.setattr("pkport.main.collect_listening_ports", lambda **_: rows)
    monkeypatch.setattr("pkport.main.select_row", fake_select)
    monkeypatch.setattr("pkport.main.confirm_exit_to_interactive", lambda: None)
    monkeypatch.setattr(
        "pkport.main.confirm_kill",
        lambda picked: pytest.fail("a protected row must not reach the confirm prompt"),
    )
    monkeypatch.setattr(
        "pkport.main.kill_rows",
        lambda picked, **_: pytest.fail("a protected row must not be killed"),
    )
    monkeypatch.setattr("pkport.main.click.clear", lambda: None)
    monkeypatch.setattr("pkport.main.click.echo", lambda msg="", **kwargs: echoed.append(msg))

    interactive_tui("test")

    joined = "\n".join(echoed)
    _check("protected by your config" in joined, f"expected the config warning: {joined!r}")
    _check("protect_ports lists 5432" in joined, f"expected the matched rule: {joined!r}")
