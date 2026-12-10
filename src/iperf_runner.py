"""SSH into the lab iperf client (VM-B), run iperf3 against a school's WAN IP, and parse the output live.

Path: lab -> internet -> school Palo Alto WAN port (reflects the traffic straight back out)
      -> internet -> lab iperf3 server (VM-A)
"""

from __future__ import annotations

import re
import shlex
import socket
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import paramiko

# Only allow plain IPs / hostnames as the target so nothing can be injected into the remote shell.
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]+$")

# Traffic is reflected by the school's Palo Alto (WAN in -> WAN out), so every flow crosses the
# school's WAN link in BOTH directions. "Forward"/"Reverse" is just which lab VM sends.
# Reverse is the default: VM-B is the receiver, so it reports real per-second results live.
UDP_WIRE_OVERHEAD = 42        # IP 20 + UDP 8 + Ethernet 14 bytes per packet
UDP_DEFAULT_PAYLOAD = 1448    # what iperf3 normally picks when -l is left out (1500-byte MTU)
TCP_MSS = 1448
TCP_WIRE_OVERHEAD = 66        # IP 20 + TCP 32 (with timestamps) + Ethernet 14

DIRECTIONS = {
    "Reverse (VM-A → school → VM-B, -R)": "reverse",
    "Forward (VM-B → school → VM-A)": "forward",
    "Both at once (--bidir, doubles load)": "both",
}
SERIES = ("Forward", "Reverse")


@dataclass
class TestConfig:
    # SSH to the lab's iperf client (VM-B). Filled in from src/data/lab.json, which isn't in git.
    ssh_host: str = ""
    ssh_port: int = 22
    ssh_user: str = ""
    ssh_password: str = ""
    # Target
    target: str = ""
    school_name: str = ""
    # iperf3 options
    protocol: str = "UDP"           # "UDP" or "TCP"
    duration: int = 15              # -t
    bandwidth: float = 100.0        # -b, PER STREAM
    bw_unit: str = "M"              # K / M / G
    streams: int = 8                # -P
    length: int | None = 1400       # -l (UDP only)
    direction: str = "reverse"      # reverse / forward / both
    port: int = 5201                # -p  school WAN port; the school's Palo Alto reflects it back to the lab
    interval: int = 1               # -i
    # The school's plan (contracted) speed in Mbps, if known. Used for the verdict, not by iperf3.
    plan_down: float | None = None
    plan_up: float | None = None

    def per_stream_mbps(self) -> float:
        factor = {"K": 0.001, "M": 1.0, "G": 1000.0}[self.bw_unit]
        return self.bandwidth * factor

    def wire_factor(self) -> float:
        """Multiply an iperf3 (payload-only) rate by this to get the on-the-wire rate the firewall counts.

        UDP: each datagram adds 20 IP + 8 UDP + 14 Ethernet = 42 bytes (checked against the
        real firewall counters: 500-byte payloads were counted as 542 bytes each).
        TCP: a 1448-byte segment adds 20 IP + 32 TCP (with timestamps) + 14 Ethernet = 66 bytes.
        """
        if self.protocol == "UDP":
            payload = self.length or UDP_DEFAULT_PAYLOAD
            return (payload + UDP_WIRE_OVERHEAD) / payload
        return (TCP_MSS + TCP_WIRE_OVERHEAD) / TCP_MSS

    def total_mbps(self) -> float:
        return self.per_stream_mbps() * self.streams

    def validate(self) -> None:
        if not self.target or not HOST_RE.match(self.target):
            raise ValueError("School IP is missing or contains invalid characters.")
        if not self.ssh_host:
            raise ValueError("The iperf server address isn't set (src/data/lab.json).")
        if not HOST_RE.match(self.ssh_host):
            raise ValueError("The iperf server address in src/data/lab.json contains invalid characters.")
        if not self.ssh_password:
            raise ValueError("Enter the SSH password.")
        if self.duration < 1:
            raise ValueError("Duration must be at least 1 second.")
        if self.streams < 1 or self.streams > 128:
            raise ValueError("Streams must be between 1 and 128.")
        if self.protocol == "UDP" and self.bandwidth <= 0:
            raise ValueError("UDP tests need a bandwidth greater than 0.")

    def build_command(self) -> str:
        args = ["iperf3", "-c", self.target, "-p", str(self.port), "-t", str(self.duration),
                "-P", str(self.streams), "-i", str(self.interval), "-f", "m"]
        if self.protocol == "UDP":
            args.append("-u")
            if self.length:
                args += ["-l", str(self.length)]
        if self.bandwidth > 0:
            bw = f"{self.bandwidth:g}{self.bw_unit}"
            args += ["-b", bw]
        if self.direction == "reverse":
            args.append("-R")
        elif self.direction == "both":
            args.append("--bidir")
        if self.direction != "reverse":
            # When VM-B is the sender, its per-second numbers are only what it SENT.
            # Ask the iperf3 server (VM-A) for what actually came back through the school.
            args.append("--get-server-output")
        return " ".join(shlex.quote(a) for a in args)


@dataclass
class Interval:
    series: str        # "Forward" / "Reverse"
    start: float
    end: float
    mbps: float
    kind: str = "received"   # "sent" (rate pushed out) or "received" (rate that actually arrived)
    loss_pct: float | None = None


@dataclass
class Summary:
    series: str
    role: str          # "sender" / "receiver"
    mbps: float
    jitter_ms: float | None = None
    lost: int | None = None
    total: int | None = None
    loss_pct: float | None = None
    retransmits: int | None = None


@dataclass
class TestResult:
    config: TestConfig
    command: str
    started: datetime
    intervals: list[Interval] = field(default_factory=list)
    summaries: list[Summary] = field(default_factory=list)
    raw: list[str] = field(default_factory=list)
    error: str | None = None
    stopped: bool = False                    # the user pressed Stop
    iperf_start_mono: float | None = None   # time.monotonic() when test traffic started (chart time 0)
    firewall: object | None = None          # firewall_monitor.FwCapture, if the firewall was polled

    def received_mbps(self) -> float | None:
        """Throughput that arrived back at the lab, summed over all flows."""
        sums = [s for s in self.receiver_summaries() if s.role == "receiver"]
        return sum(s.mbps for s in sums) if sums else None

    def delivered_wire_mbps(self) -> float | None:
        """Received throughput converted to the on-the-wire rate, comparable with firewall counters."""
        mbps = self.received_mbps()
        return None if mbps is None else mbps * self.config.wire_factor()

    def udp_totals(self) -> tuple[int, int] | None:
        """(datagrams sent, datagrams received) over all flows, from the UDP receiver summaries."""
        sums = [s for s in self.receiver_summaries() if s.total is not None and s.lost is not None]
        if not sums:
            return None
        return sum(s.total for s in sums), sum(s.total - s.lost for s in sums)

    def receiver_summaries(self) -> list[Summary]:
        """One summary per direction, preferring the receiver's numbers (what actually arrived)."""
        out: dict[str, Summary] = {}
        for s in self.summaries:
            if s.series not in out or s.role == "receiver":
                out[s.series] = s
        return list(out.values())


# ---------------------------------------------------------------- parsing

LINE_RE = re.compile(
    r"^\[\s*(?P<id>SUM|\d+)\](?:\[(?P<tag>[TR]X-[CS])\])?\s+"
    r"(?P<start>[\d.]+)-(?P<end>[\d.]+)\s+sec\s+"
    r"[\d.]+\s+\w?Bytes\s+"
    r"(?P<rate>[\d.]+)\s+(?P<unit>[KMG]?)bits/sec"
    r"(?P<rest>.*)$"
)
UDP_LOSS_RE = re.compile(r"(?P<jitter>[\d.]+)\s+ms\s+(?P<lost>\d+)/(?P<total>\d+)\s+\((?P<pct>[\d.e+\-]+)%\)")
UNIT_TO_MBPS = {"": 1e-6, "K": 1e-3, "M": 1.0, "G": 1e3}


class IperfParser:
    """Turns iperf3 text output into Interval / Summary objects, one line at a time."""

    def __init__(self, config: TestConfig):
        self.multi = config.streams > 1
        self.direction = config.direction
        self.in_server_output = False

    def _series_kind(self, tag: str | None) -> tuple[str, str]:
        """Map a row to (Forward/Reverse, sent/received).

        TX-C / RX-C: VM-B (client) sent / received. TX-S / RX-S: VM-A (server) sent / received.
        """
        if tag:
            forward = tag in ("TX-C", "RX-S")
            return ("Forward" if forward else "Reverse",
                    "received" if tag.startswith("RX") else "sent")
        if self.direction == "reverse":
            return "Reverse", "received"
        return "Forward", "received" if self.in_server_output else "sent"

    def feed(self, line: str) -> Interval | Summary | None:
        line = line.rstrip()
        if line.startswith("Server output:"):
            self.in_server_output = True
            return None
        m = LINE_RE.match(line)
        if not m:
            return None
        # With several streams only the [SUM] rows matter; with one stream use its own row.
        if self.multi != (m["id"] == "SUM"):
            return None
        mbps = float(m["rate"]) * UNIT_TO_MBPS[m["unit"]]
        series, kind = self._series_kind(m["tag"])
        rest = m["rest"]
        loss = UDP_LOSS_RE.search(rest)

        # Final summary rows end in "sender"/"receiver"; everything else is a per-second interval.
        tail = rest.strip()
        if not tail.endswith(("sender", "receiver")):
            if kind == "sent" and self.in_server_output:
                return None
            return Interval(series, float(m["start"]), float(m["end"]), mbps, kind,
                            float(loss["pct"]) if loss else None)
        if self.in_server_output:
            return None   # the client already printed the overall totals

        role = "receiver" if tail.endswith("receiver") else "sender"
        s = Summary(series, role, mbps)
        if loss:
            s.jitter_ms = float(loss["jitter"])
            s.lost, s.total = int(loss["lost"]), int(loss["total"])
            s.loss_pct = float(loss["pct"])
        else:
            retr = re.match(r"\s+(\d+)\s+sender", rest)
            if retr:
                s.retransmits = int(retr.group(1))
        return s


# ---------------------------------------------------------------- running

FRIENDLY_ERRORS = [
    ("unable to connect to server", "iperf3 could not complete the loop. Check that the reflection NAT and "
                                    "security rules are ENABLED on the school's Palo Alto "
                                    "and iperf3 -s is running on the lab server (VM-A)."),
    ("connection refused", "The connection was refused. Check the Palo Alto reflection rules are enabled "
                           "and iperf3 -s is running on the lab server (VM-A)."),
    ("the server is busy", "VM-A's iperf3 server is busy with another test. Try again shortly."),
    ("command not found", "iperf3 is not installed on the SSH server."),
    ("unrecognized option", "The iperf3 version on the SSH server doesn't support one of the options "
                            "(e.g. --bidir needs iperf3 3.7 or newer)."),
]


STALL_SECONDS = 20        # no output at all from iperf3 for this long = give up
END_GRACE_SECONDS = 45    # how long past the test duration the run may take in total (handshake, summary)

NO_REPLY_ERROR = ("The school didn't answer on port {port}, so the test never started. Check that the "
                  "reflection rules are turned on on the school's Palo Alto, and that iperf3 is running "
                  "on the lab server.")
STALLED_ERROR = "The lab server stopped sending results for {secs} s during the test, so it was stopped."
OVERRUN_ERROR = "The test ran {secs} s past its {duration} s duration without finishing, so it was stopped."


class _Abort(Exception):
    """Raised inside run_test to end the run with result.error already set."""


def run_test(config: TestConfig, on_line: Callable[[str], None],
             on_event: Callable[[Interval | Summary], None],
             on_start: Callable[[float], None] | None = None,
             cancel: threading.Event | None = None) -> TestResult:
    """Blocking. Call from a worker thread. Callbacks are invoked from that thread.

    Always returns a TestResult and never hangs: Stop (`cancel`), a stall with no output, or running
    far past the test duration all end the run with result.error (or result.stopped) set.
    """
    cancel = cancel or threading.Event()
    command = config.build_command()
    result = TestResult(config=config, command=command, started=datetime.now())
    try:
        config.validate()
    except ValueError as e:
        result.error = str(e)
        _emit(result, on_line, f"ERROR: {result.error}")
        return result
    try:
        _run(config, command, result, on_line, on_event, on_start, cancel)
    except Exception as e:                  # never let the worker thread die without a result
        traceback.print_exc()
        result.error = f"Unexpected error ({type(e).__name__}: {e}). See the raw output."
    if result.stopped:
        result.error = None
        _emit(result, on_line, "Test stopped.")
    elif result.error:
        _emit(result, on_line, f"ERROR: {result.error}")
    return result


def _emit(result: TestResult, on_line: Callable[[str], None], line: str) -> None:
    result.raw.append(line)
    on_line(line)


def _run(config: TestConfig, command: str, result: TestResult,
         on_line: Callable[[str], None], on_event: Callable[[Interval | Summary], None],
         on_start: Callable[[float], None] | None, cancel: threading.Event) -> None:
    parser = IperfParser(config)
    emit = lambda line: _emit(result, on_line, line)  # noqa: E731
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    # Watcher: some paramiko steps (pty and exec setup) wait with no time limit. Closing the client
    # from here wakes them up, so Stop and the overall time limit always work.
    finished = threading.Event()
    deadline = [None]   # set once the command is sent

    def watcher():
        while not finished.wait(0.5):
            if cancel.is_set() or (deadline[0] and time.monotonic() > deadline[0]):
                client.close()
                return
    threading.Thread(target=watcher, daemon=True).start()

    def check_cancel_and_deadline():
        if cancel.is_set():
            result.stopped = True
            raise _Abort
        if deadline[0] and time.monotonic() > deadline[0]:
            result.error = OVERRUN_ERROR.format(secs=END_GRACE_SECONDS, duration=config.duration)
            raise _Abort

    try:
        emit(f"Connecting to {config.ssh_user}@{config.ssh_host}:{config.ssh_port} ...")
        try:
            client.connect(config.ssh_host, port=config.ssh_port, username=config.ssh_user,
                           password=config.ssh_password, timeout=15, banner_timeout=15,
                           auth_timeout=15, look_for_keys=False, allow_agent=False)
        except paramiko.AuthenticationException:
            result.error = "SSH login failed: wrong username or password."
            raise _Abort
        except (paramiko.ssh_exception.NoValidConnectionsError, socket.timeout, OSError) as e:
            check_cancel_and_deadline()
            result.error = (f"Could not reach the lab server ({e}). It's only reachable from the N4L "
                            "VPN. Check the VPN is connected.")
            raise _Abort
        check_cancel_and_deadline()
        emit(f"$ {command}")
        sent = time.monotonic()
        deadline[0] = sent + config.duration + END_GRACE_SECONDS
        result.iperf_start_mono = sent
        if on_start:
            on_start(sent)
        # A pty makes iperf3 flush each line immediately so the chart updates live, and closing the
        # channel hangs up iperf3 on the lab server when a test is stopped.
        _, stdout, _ = client.exec_command(command, get_pty=True)
        chan = stdout.channel
        chan.settimeout(1.0)
        last_data = time.monotonic()
        buf = b""
        aligned = False

        def handle(line: str) -> None:
            nonlocal aligned
            emit(line)
            ev = parser.feed(line)
            if isinstance(ev, Interval):
                # The command starts a second or two before traffic flows (SSH exec, iperf handshake).
                # The first live report ("0.00-1.00 sec") arrives just after its interval ends, so it
                # pins down when the traffic really started; re-anchor time 0 there so the firewall
                # samples line up with iperf's own timeline.
                if not aligned and not parser.in_server_output and ev.end - ev.start <= 2.5:
                    result.iperf_start_mono = time.monotonic() - ev.end
                    aligned = True
                    if on_start:
                        on_start(result.iperf_start_mono)
                result.intervals.append(ev)
                on_event(ev)
            elif isinstance(ev, Summary):
                result.summaries.append(ev)
                on_event(ev)

        while True:
            check_cancel_and_deadline()
            try:
                data = chan.recv(4096)
            except socket.timeout:
                check_cancel_and_deadline()     # Stop wins over a stall that ends at the same moment
                if time.monotonic() - last_data > STALL_SECONDS:
                    # Nothing for a while. Before the first per-second report this means iperf3 is
                    # still waiting for the school to answer (reflection rules off, VM-A down).
                    result.error = (STALLED_ERROR.format(secs=STALL_SECONDS) if result.intervals
                                    else NO_REPLY_ERROR.format(port=config.port))
                    raise _Abort
                continue
            if not data:
                break
            last_data = time.monotonic()
            buf += data
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                handle(raw.decode("utf-8", "replace").rstrip("\r"))
        if buf.strip():
            handle(buf.decode("utf-8", "replace").rstrip("\r"))

        # iperf3 has closed its output; its exit status follows right after.
        end = time.monotonic() + 10
        while not chan.exit_status_ready() and time.monotonic() < end:
            check_cancel_and_deadline()
            time.sleep(0.1)
        exit_code = chan.recv_exit_status() if chan.exit_status_ready() else None
        if exit_code != 0:
            text = "\n".join(result.raw).lower()
            hint = next((msg for key, msg in FRIENDLY_ERRORS if key in text), None)
            result.error = hint or (f"iperf3 exited with code {exit_code}. See the raw output."
                                    if exit_code is not None else
                                    "iperf3 didn't report how it finished. See the raw output.")
    except _Abort:
        pass
    except (paramiko.SSHException, OSError, EOFError) as e:
        # Includes the errors raised when the watcher closes the connection.
        try:
            check_cancel_and_deadline()
            result.error = f"Lost the connection to the lab server ({e or type(e).__name__})."
        except _Abort:
            pass
    finally:
        finished.set()
        client.close()
