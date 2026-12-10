"""Simple-mode test settings, and the plain-language verdict shown at the top of every result.

Simple mode sends UDP at 105% of the school's download plan, so the ISP's speed limit (not our
setting) is what caps the test. Upload gets the same rate, because the traffic loops through the
school, so on a plan with a slower upload the extra is dropped on the way out. That loss is expected:
upload is judged against its own plan, not against what was sent.
"""

from __future__ import annotations

from dataclasses import dataclass

from firewall_monitor import window_packets
from iperf_runner import TestConfig, TestResult

SIMPLE_OVERSHOOT = 1.05
SIMPLE_STREAMS = 8
SIMPLE_DURATION = 15

MEETS = 0.80       # at or above: meets plan
BELOW = 0.60       # at or above (and under MEETS): below plan; under this: well below plan
LOSS_WORTH_NAMING = 0.05   # a stage losing at least this share of packets is worth pointing at


def simple_rate_per_stream(plan_down: float) -> float:
    """Mbps per stream for a simple-mode test on this download plan, rounded to 0.1 Mbps."""
    return round(plan_down * SIMPLE_OVERSHOOT / SIMPLE_STREAMS, 1)


def apply_simple_settings(cfg: TestConfig) -> None:
    """Fill in the iperf3 settings simple mode uses. Needs cfg.plan_down."""
    cfg.protocol = "UDP"
    cfg.streams = SIMPLE_STREAMS
    cfg.duration = SIMPLE_DURATION
    cfg.bw_unit = "M"
    cfg.bandwidth = simple_rate_per_stream(cfg.plan_down or 0)


@dataclass
class Verdict:
    level: str          # "ok", "warn" or "bad"
    headline: str       # e.g. "Meets plan", "Upload below plan"
    detail: str         # one or two sentences with the figures and where traffic was lost
    down_pct: float | None = None
    up_pct: float | None = None

    @property
    def icon(self) -> str:
        return {"ok": "✅", "warn": "⚠", "bad": "❌"}[self.level]

    @property
    def text(self) -> str:
        return f"{self.icon} {self.headline}. {self.detail}"


def _level(ratio: float) -> str:
    return "ok" if ratio >= MEETS else "warn" if ratio >= BELOW else "bad"


def _of(measured: float, plan: float) -> str:
    """'980 of 1,000 Mbps': both in Mbps so they're easy to compare."""
    return f"{measured:,.0f} of {plan:,.0f} Mbps"


def _loss_stages(result: TestResult) -> tuple[float, float, float] | None:
    """Share of packets lost (before the firewall, inside it, after it), for UDP tests with firewall data."""
    totals = result.udp_totals()
    cap, t0 = result.firewall, result.iperf_start_mono
    if not totals or not cap or t0 is None or totals[0] <= 0:
        return None
    pw = window_packets(cap, t0, result.config.duration)
    if not pw:
        return None
    sent, received = totals
    fw_in, fw_out = pw.in_packets, pw.out_packets
    before = 1 - min(fw_in, sent) / sent
    inside = 1 - min(fw_out, fw_in) / fw_in if fw_in else 0.0
    after = 1 - min(received, fw_out) / fw_out if fw_out else 0.0
    return before, inside, after


def make_verdict(result: TestResult, down: float | None, up: float | None) -> Verdict | None:
    """Compare the measured download/upload (on-the-wire Mbps) with the school's plan.

    Returns None when there's no plan to compare with, or nothing was measured.
    """
    cfg = result.config
    if not cfg.plan_down or not cfg.plan_up or (down is None and up is None):
        return None
    parts, levels, low = [], [], []     # low: (direction, level) for each direction under MEETS
    down_pct = up_pct = None
    if down is not None:
        down_pct = down / cfg.plan_down
        levels.append(_level(down_pct))
        parts.append(f"Download {_of(down, cfg.plan_down)} ({down_pct * 100:.0f}%)")
        if down_pct < MEETS:
            low.append(("download", _level(down_pct)))
    if up is not None:
        up_pct = up / cfg.plan_up
        levels.append(_level(up_pct))
        parts.append(f"upload {_of(up, cfg.plan_up)} ({up_pct * 100:.0f}%)")
        if up_pct < MEETS:
            low.append(("upload", _level(up_pct)))
    level = "bad" if "bad" in levels else "warn" if "warn" in levels else "ok"

    if not low:
        headline = "Meets plan"
    elif len(low) == 2 and low[0][1] == low[1][1]:
        headline = f"Download and upload {'well ' if level == 'bad' else ''}below plan"
    else:
        low.sort(key=lambda d: d[1] != "bad")      # the worse direction first
        headline = ", ".join(f"{d} {'well ' if lv == 'bad' else ''}below plan" for d, lv in low)
        headline = headline[0].upper() + headline[1:]
    low = [d for d, _ in low]
    detail = ", ".join(parts) + "."
    if parts and not parts[0].startswith("Download"):
        detail = detail[0].upper() + detail[1:]
    if down is None:
        detail += " Download couldn't be measured on the school's firewall."
    if up is None:
        detail += " Upload couldn't be measured."

    # Where the traffic was lost, for the direction(s) below plan.
    stages = _loss_stages(result)
    if stages and low:
        before, inside, after = stages
        if "download" in low and before >= LOSS_WORTH_NAMING:
            detail += (f" About {before * 100:.0f}% of the test traffic was lost before it reached the "
                       "school's firewall, on the ISP side of the download.")
        if inside >= LOSS_WORTH_NAMING:
            detail += f" The school's firewall didn't pass on about {inside * 100:.0f}% of the traffic it received."
        if "upload" in low and after >= LOSS_WORTH_NAMING:
            detail += (" The rest was lost after the school's firewall, on the ISP side of the upload."
                       if inside >= LOSS_WORTH_NAMING else
                       " Traffic is being lost after it leaves the school's firewall, on the ISP side of the upload.")
    return Verdict(level, headline, detail, down_pct, up_pct)
