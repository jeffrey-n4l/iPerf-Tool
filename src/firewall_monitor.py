"""Live WAN interface counters from the school's Palo Alto firewall (PAN-OS XML API).

The PAN-OS API code (login, interface list, counter reads) is adapted from the colleague's
panos_wan_bandwidth_monitor.py. Here it runs in a background thread while the iperf test runs,
so the app can show what the firewall itself saw on its WAN port:

    WAN in  (ibytes)  = traffic arriving from the internet  = the school's DOWNLOAD direction
    WAN out (obytes)  = traffic leaving to the internet      = the school's UPLOAD direction
"""

from __future__ import annotations

import ipaddress
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable

import requests
import urllib3

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 15
MIN_INTERVAL = 1.0
MAX_CONSECUTIVE_ERRORS = 5
WAN_ZONE_HINTS = ("untrust", "wan", "outside", "internet", "external", "isp")
IFNAME_RE = re.compile(r"^[A-Za-z0-9/._-]+$")
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]+$")


class PanApiError(Exception):
    pass


class PanAuthError(PanApiError):
    pass


@dataclass
class FwInterface:
    name: str
    zone: str = ""
    ip: str = ""
    speed_mbps: int | None = None

    @property
    def is_wan(self) -> bool:
        z = self.zone.lower()
        return any(h in z for h in WAN_ZONE_HINTS)

    def label(self) -> str:
        parts = [self.name, self.zone or "-", self.ip or "-"]
        if self.speed_mbps:
            parts.append(f"{self.speed_mbps} Mbps")
        return " · ".join(parts)


@dataclass
class FwReading:
    """Cumulative counters at one moment."""
    mono: float
    ibytes: int
    obytes: int
    ipackets: int
    opackets: int
    ierrors: int
    idrops: int


@dataclass
class FwSample:
    """Rates between two readings, stamped at the later reading."""
    mono: float
    dt: float
    in_mbps: float
    out_mbps: float
    in_pps: float
    out_pps: float
    in_errors: int
    in_drops: int


@dataclass
class FwCapture:
    host: str
    hostname: str
    interface: FwInterface
    interval: float
    readings: list[FwReading] = field(default_factory=list)
    samples: list[FwSample] = field(default_factory=list)
    error: str | None = None


# ---------------------------------------------------------------- API


class PanFirewall:
    def __init__(self, host: str, verify_tls: bool = False):
        if not host or not HOST_RE.match(host):
            raise PanApiError("Firewall address is missing or invalid.")
        self.host = host
        self.key: str | None = None
        self.hostname = host
        self.session = requests.Session()
        self.session.verify = verify_tls
        if not verify_tls:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def _request(self, params: dict, use_key: bool = True) -> ET.Element:
        # POST + X-PAN-KEY header keep credentials and the API key out of URLs and web logs.
        headers = {"X-PAN-KEY": self.key} if (use_key and self.key) else {}
        try:
            resp = self.session.post(f"https://{self.host}/api/", data=params, headers=headers,
                                     timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        except requests.exceptions.SSLError:
            raise PanApiError("TLS error talking to the firewall's management interface.")
        except requests.exceptions.ConnectTimeout:
            raise PanApiError("Firewall management HTTPS unreachable (timeout). Check the address and VPN.")
        except requests.exceptions.ConnectionError:
            raise PanApiError("Firewall management HTTPS refused or unreachable.")
        except requests.exceptions.ReadTimeout:
            raise PanApiError("Firewall API timed out.")
        except requests.RequestException as exc:
            raise PanApiError(f"Connection failed ({type(exc).__name__}).")
        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError:
            raise PanApiError(f"HTTP {resp.status_code}: not a PAN-OS API response.")
        if root.tag != "response":
            raise PanApiError("Not a PAN-OS API response.")
        if root.get("status") == "success":
            return root
        msg = " ".join(t.strip() for t in root.itertext() if t.strip())[:200] or f"HTTP {resp.status_code}"
        if resp.status_code == 403 or root.get("code") == "403":
            raise PanAuthError(msg)
        raise PanApiError(msg)

    def _op(self, cmd: str) -> ET.Element:
        return self._request({"type": "op", "cmd": cmd})

    def login(self, username: str, password: str) -> None:
        if not username or not password:
            raise PanApiError("Enter the firewall API username and password.")
        try:
            root = self._request({"type": "keygen", "user": username, "password": password}, use_key=False)
        except PanAuthError:
            raise PanAuthError("Firewall login failed: wrong username or password.")
        key = root.findtext("./result/key")
        if not key:
            raise PanApiError("Firewall login returned no API key.")
        self.key = key
        try:
            info = self._op("<show><system><info></info></system></show>")
            self.hostname = info.findtext("./result/system/hostname", "") or self.host
        except PanApiError:
            self.hostname = self.host

    def interfaces(self) -> list[FwInterface]:
        root = self._op("<show><interface>all</interface></show>")
        speeds = {e.findtext("name", ""): _parse_speed(e.findtext("speed", ""))
                  for e in root.findall("./result/hw/entry")}
        out = []
        for e in root.findall("./result/ifnet/entry"):
            name = e.findtext("name", "")
            if not name or name.startswith(("loopback", "tunnel", "vlan")):
                continue
            out.append(FwInterface(name=name, zone=e.findtext("zone", "") or "",
                                   ip=e.findtext("ip", "") or "",
                                   speed_mbps=speeds.get(name) or speeds.get(name.split(".")[0])))
        return out

    def read(self, ifname: str) -> FwReading:
        if not IFNAME_RE.match(ifname):
            raise PanApiError(f"Invalid interface name: {ifname}")
        sent_at = time.monotonic()
        root = self._op(f"<show><counter><interface>{ifname}</interface></counter></show>")
        # The counters were read somewhere during the API call; the midpoint is the best estimate
        # and keeps uneven API response times from skewing the per-sample rates.
        now = (sent_at + time.monotonic()) / 2
        entry = None
        for path in ("./result/ifnet/ifnet/entry", "./result/ifnet/entry", "./result/hw/entry"):
            entry = next((e for e in root.findall(path) if e.findtext("name", "") == ifname), None)
            if entry is not None:
                break
        if entry is None:
            entry = root.find(".//entry[ibytes]")   # some versions return one unnamed entry
        if entry is None:
            raise PanApiError(f"No counters returned for {ifname}.")

        def num(tag: str) -> int:
            try:
                return int(entry.findtext(tag, "0") or 0)
            except ValueError:
                return 0

        return FwReading(now, num("ibytes"), num("obytes"), num("ipackets"), num("opackets"),
                         num("ierrors"), num("idrops"))

    def close(self) -> None:
        self.session.close()


def _parse_speed(text: str) -> int | None:
    m = re.match(r"\s*(\d+)", text or "")
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None


def interface_ipv4(iface: FwInterface) -> str | None:
    """First IPv4 address on the interface, without the prefix length ('203.0.113.32/31' -> '203.0.113.32')."""
    m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", iface.ip or "")
    return m.group(1) if m else None


def _is_public(ip: str | None) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    return addr.is_global and addr not in cgnat


def default_wan(interfaces: list[FwInterface]) -> FwInterface | None:
    """Best guess at the school's internet-facing interface.

    The school firewalls put the WAN in zone INTERNET, so that wins. Fallbacks, in order: a public
    IPv4 address, a zone named like WAN/untrust/outside, one of the usual WAN ports (ethernet1/1,
    ethernet1/9). Sub-interfaces and unnumbered ports score lower.
    """
    def score(i: FwInterface) -> tuple:
        ip = interface_ipv4(i)
        return (i.zone.strip().upper() == "INTERNET", _is_public(ip), i.is_wan,
                i.name in ("ethernet1/1", "ethernet1/9"), bool(ip), "." not in i.name)
    return max(interfaces, key=score) if interfaces else None


# ---------------------------------------------------------------- polling


class FirewallPoller(threading.Thread):
    """Reads the interface counters every `interval` seconds until stop() is called.

    Takes one reading immediately (baseline before the test starts) and one more right after
    stop() (so the window covers the end of the test).
    """

    def __init__(self, fw: PanFirewall, interface: FwInterface, interval: float,
                 on_sample: Callable[[FwSample], None], max_seconds: float = 3600):
        super().__init__(daemon=True)
        self.fw = fw
        self.capture = FwCapture(fw.host, fw.hostname, interface, max(MIN_INTERVAL, interval))
        self.on_sample = on_sample
        self.max_seconds = max_seconds
        self._stop_evt = threading.Event()

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        cap = self.capture
        start = next_t = time.monotonic()
        errors_in_row = 0
        while True:
            stop_requested = self._stop_evt.is_set()
            try:
                r = self.fw.read(cap.interface.name)
                errors_in_row = 0
            except PanAuthError as exc:
                cap.error = f"Firewall API key rejected: {exc}"
                return
            except PanApiError as exc:
                errors_in_row += 1
                if errors_in_row >= MAX_CONSECUTIVE_ERRORS:
                    cap.error = f"Firewall polling stopped after {errors_in_row} failed reads: {exc}"
                    return
                r = None
            if r is not None:
                if cap.readings:
                    s = _sample(cap.readings[-1], r)
                    if s is not None:
                        cap.samples.append(s)
                        self.on_sample(s)
                cap.readings.append(r)
            if stop_requested or time.monotonic() - start > self.max_seconds:
                return
            next_t += cap.interval
            self._stop_evt.wait(max(0.0, next_t - time.monotonic()))


def _sample(a: FwReading, b: FwReading) -> FwSample | None:
    dt = b.mono - a.mono
    if dt <= 0 or b.ibytes < a.ibytes or b.obytes < a.obytes:
        return None   # counters cleared
    return FwSample(
        mono=b.mono, dt=dt,
        in_mbps=(b.ibytes - a.ibytes) * 8 / dt / 1e6,
        out_mbps=(b.obytes - a.obytes) * 8 / dt / 1e6,
        in_pps=(b.ipackets - a.ipackets) / dt,
        out_pps=(b.opackets - a.opackets) / dt,
        in_errors=max(b.ierrors - a.ierrors, 0),
        in_drops=max(b.idrops - a.idrops, 0),
    )


# ---------------------------------------------------------------- analysis


@dataclass
class PacketWindow:
    in_packets: int
    out_packets: int
    in_bytes: int
    out_bytes: int
    seconds: float
    in_drops: int
    in_errors: int


def window_packets(cap: FwCapture, t0: float, duration: float) -> PacketWindow | None:
    """Counter totals on the WAN port from just before the test to just after it."""
    before = [r for r in cap.readings if r.mono <= t0]
    after = [r for r in cap.readings if r.mono >= t0 + duration]
    if not before or not after:
        return None
    # Prefer a reading a second past the end (catches the tail of the traffic); otherwise the final
    # reading, which is taken right after iperf3 has finished.
    a = before[-1]
    b = next((r for r in after if r.mono >= t0 + duration + 1.0), after[-1])
    return PacketWindow(b.ipackets - a.ipackets, b.opackets - a.opackets,
                        b.ibytes - a.ibytes, b.obytes - a.obytes, b.mono - a.mono,
                        b.idrops - a.idrops, b.ierrors - a.ierrors)


@dataclass
class WindowStats:
    in_avg: float
    in_peak: float
    out_avg: float
    out_peak: float
    samples: int
    from_totals: bool            # True: averages = all bytes in the window / test duration
    in_peak_artefact: bool       # peak above the link speed -> sample-timing artefact, not real
    out_peak_artefact: bool


def window_stats(cap: FwCapture, t0: float, duration: float) -> WindowStats | None:
    """Average and peak WAN rates during the iperf test.

    Average: total bytes counted from just before to just after the test, divided by the test
    duration. That ignores how the samples happen to line up with the test, so partly idle samples
    at the start and end no longer drag it down. Peak: the highest sample lying fully inside the test.
    """
    inside = [s for s in cap.samples if s.mono - s.dt >= t0 - 0.25 and s.mono <= t0 + duration + 0.75]
    if not inside:
        # Sample interval longer than the test: use whichever samples overlap it at all.
        inside = [s for s in cap.samples if s.mono >= t0 and s.mono - s.dt <= t0 + duration]
    pw = window_packets(cap, t0, duration)
    if pw and duration > 0:
        in_avg = pw.in_bytes * 8 / duration / 1e6
        out_avg = pw.out_bytes * 8 / duration / 1e6
    elif inside:
        total = sum(s.dt for s in inside)
        in_avg = sum(s.in_mbps * s.dt for s in inside) / total
        out_avg = sum(s.out_mbps * s.dt for s in inside) / total
    else:
        return None
    in_peak = max((s.in_mbps for s in inside), default=in_avg)
    out_peak = max((s.out_mbps for s in inside), default=out_avg)
    link = cap.interface.speed_mbps
    over = lambda v: bool(link) and v > link * 1.02  # noqa: E731
    return WindowStats(in_avg, in_peak, out_avg, out_peak, len(inside), bool(pw),
                       over(in_peak), over(out_peak))


@dataclass
class LossBreakdown:
    sent: int
    fw_in: int
    fw_out: int
    received: int
    verdict: str
    background_note: str | None

    def rows(self) -> list[tuple[str, int, float]]:
        pct = lambda n: n / self.sent * 100 if self.sent else 0.0  # noqa: E731
        return [
            ("Sent by the N4L lab (iperf3)", self.sent, 100.0),
            ("Received on the school firewall WAN (in)", self.fw_in, pct(self.fw_in)),
            ("Transmitted by the school firewall WAN (out)", self.fw_out, pct(self.fw_out)),
            ("Received back at the N4L lab (iperf3)", self.received, pct(self.received)),
        ]


def loss_breakdown(sent: int, received: int, pw: PacketWindow) -> LossBreakdown:
    """Work out where UDP test packets were lost: before, inside or after the school firewall."""
    fw_in, fw_out = pw.in_packets, pw.out_packets
    stages = [
        ("before the school's firewall, on the way in (the school's download, on the ISP side)",
         1 - min(fw_in, sent) / sent if sent else 0),
        ("inside the school's firewall (packets came in but didn't go out)",
         1 - min(fw_out, fw_in) / fw_in if fw_in else 0),
        ("after the school's firewall, on the way out (the school's upload, on the ISP side)",
         1 - min(received, fw_out) / fw_out if fw_out else 0),
    ]
    worst = max(stages, key=lambda s: s[1])
    if worst[1] < 0.02:
        verdict = "No significant loss at any point along the path."
    else:
        verdict = (f"Most loss happens {worst[0]}: about {worst[1] * 100:.0f}% of the packets that reach that "
                   f"point are lost there.")
    note = None
    if fw_in > sent * 1.05 or fw_out > sent * 1.05:
        note = ("The firewall counted noticeably more packets than iperf sent, so normal school traffic is "
                "included in these counts. Treat the firewall figures as approximate.")
    return LossBreakdown(sent, fw_in, fw_out, received, verdict, note)
