"""Build a one-school PDF report from a TestResult."""

from __future__ import annotations

import io
import re
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle  # noqa: E402
from reportlab.lib.units import cm  # noqa: E402
from reportlab.platypus import (Image, Paragraph, Preformatted, SimpleDocTemplate,  # noqa: E402
                                Spacer, Table, TableStyle, PageBreak)

import brand  # noqa: E402
from version import __version__  # noqa: E402
from firewall_monitor import FwCapture, loss_breakdown, window_packets, window_stats  # noqa: E402
from iperf_runner import TestResult  # noqa: E402

from matplotlib import font_manager  # noqa: E402

_fonts = {f.name for f in font_manager.fontManager.ttflist}
matplotlib.rcParams["font.family"] = next((f for f in ("Open Sans", "Arial") if f in _fonts), "DejaVu Sans")

GREY_TEXT = "#77787b"   # N4L's grey for secondary headings and small print


def _verdict(result: TestResult):
    from verdict import make_verdict   # imported here: verdict.py imports this module's neighbours
    return None if result.error else make_verdict(result, *client_speeds(result))


def _verdict_box(result: TestResult, width: float, body_style):
    """A coloured box with the verdict headline and figures, or None when there's no plan to compare with."""
    v = _verdict(result)
    if not v:
        return None
    bg, border = brand.VERDICT[v.level]
    style = ParagraphStyle("verdict", parent=body_style, fontSize=11, leading=15, textColor=colors.black)
    box = Table([[Paragraph(f"<b>{v.headline}.</b> {v.detail}", style)]], colWidths=[width])
    box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(bg)),
        ("LINEBEFORE", (0, 0), (0, -1), 4, colors.HexColor(border)),
        ("LEFTPADDING", (0, 0), (-1, -1), 14), ("RIGHTPADDING", (0, 0), (-1, -1), 14),
        ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    return box



def _mbps_axis(ax, fg: str) -> None:
    from matplotlib.ticker import FuncFormatter, MaxNLocator
    ax.yaxis.set_major_formatter(FuncFormatter(
        lambda v, _p: f"{abs(v) / 1000:g} Gb/s" if abs(v) >= 1000 else f"{abs(v):g} Mb/s"))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6))
    ax.tick_params(colors=fg, labelsize=8)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.grid(color=brand.GREY_25, alpha=0.6, linewidth=0.6)


def upload_points(intervals, factor: float = 1.0) -> tuple[list[float], list[float], bool]:
    """Upload delivered to the lab, per report interval: (times, Mbps, average_only).

    `factor` converts iperf's payload-only rates to the on-the-wire rate (see TestConfig.wire_factor).

    Every test packet goes into the school and back out, so what reaches the lab is what the
    school's upload delivered. Flows (--bidir) are added together.
    """
    received = [i for i in intervals if i.kind == "received"]
    if not received:
        return [], [], False
    by_series = {}
    for i in received:
        by_series.setdefault(i.series, []).append(i)
    # A single row spanning the whole test = the receiver only reported an average (VM-A, Forward).
    if all(len(v) == 1 and v[0].end - v[0].start > 1.5 for v in by_series.values()):
        first = min(i.start for i in received)
        last = max(i.end for i in received)
        total = sum(i.mbps for i in received) * factor
        return [first, last], [total, total], True
    totals: dict[float, float] = {}
    for i in received:
        totals[round(i.end, 1)] = totals.get(round(i.end, 1), 0.0) + i.mbps
    xs = sorted(totals)
    return xs, [totals[x] * factor for x in xs], False


def aligned_series(intervals, cap: FwCapture | None, t0: float | None, duration: float, factor: float = 1.0):
    """Download and upload on one shared 1-second timeline from 0 to the end of the test.

    Upload comes from iperf (one value per second). Download comes from the firewall samples, which
    are taken every few seconds at their own times; they are interpolated onto the same seconds
    (each sample is placed at the middle of the period it covers). Both lines therefore start at 0
    and end at the same second.  Returns (down_x, down_y, up_x, up_y, up_average_only).
    """
    import numpy as np

    ux, uy, up_avg = upload_points(intervals, factor)
    if up_avg and ux:
        ux, uy = [0.0, float(duration)], [uy[0], uy[0]]
    elif ux:
        ux, uy = [0.0] + ux, [uy[0]] + uy          # first second's value from time 0
    dx, dy = [], []
    if cap and cap.samples and t0 is not None:
        mids = np.array([s.mono - t0 - s.dt / 2 for s in cap.samples])
        rates = np.array([s.in_mbps for s in cap.samples])
        covered_to = min(cap.samples[-1].mono - t0, float(duration))
        grid = [float(k) for k in range(1, int(duration) + 1) if k <= covered_to + 1e-6]
        if grid:
            dy = list(np.interp(grid, mids, rates))
            dx = [0.0] + grid
            dy = [dy[0]] + dy
    return dx, dy, ux, uy, up_avg


def draw_wan_chart(ax, intervals, cap: FwCapture | None, t0: float | None, duration: float,
                   fg: str = "#000000", bg: str = "#ffffff", factor: float = 1.0, client: bool = False) -> None:
    """School download (above zero, from the firewall) and upload (below zero, delivered to the lab).

    client=True: a clean version for client reports (no link-speed line, no technical labels).
    """
    ax.clear()
    ax.set_facecolor(bg)
    col = brand.CHART_DARK if bg.lower() not in ("#ffffff", "white") else brand.CHART
    if (t0 is not None or intervals) and not client:
        ax.axvspan(0, duration, color=brand.GREY_50, alpha=0.08, linewidth=0)

    dx, dy, ux, uy, up_avg = aligned_series(intervals, cap, t0, duration, factor)
    peak = 0.0
    if dx:
        ax.plot(dx, dy, color=col["down"], linewidth=1.8, label="Download")
        ax.fill_between(dx, dy, 0, color=col["down"], alpha=0.2, linewidth=0)
        peak = max(peak, max(dy))
    single = client and not dx   # client report without firewall data: one combined connection speed
    if ux and single:
        ax.plot(ux, uy, color=col["down"], linewidth=1.8)
        ax.fill_between(ux, uy, 0, color=col["down"], alpha=0.2, linewidth=0)
        peak = max(uy)
    elif ux:
        neg = [-y for y in uy]
        ax.plot(ux, neg, color=col["up"], linewidth=1.8,
                label="Upload (average only)" if up_avg and not client else "Upload")
        ax.fill_between(ux, neg, 0, color=col["up"], alpha=0.2, linewidth=0)
        peak = max(peak, max(uy))

    if not dx and not ux:
        msg = ("Waiting for data…" if (cap or intervals) else "Run a test to see download and upload")
        ax.text(0.5, 0.5, msg, transform=ax.transAxes, ha="center", va="center", color=brand.GREY_50, fontsize=9)
    elif not dx and not client:
        ax.text(0.5, 0.75, "Download needs the school firewall measurement", transform=ax.transAxes,
                ha="center", va="center", color=brand.GREY_50, fontsize=8)

    top = peak * 1.25 if peak > 0 else 10
    ax.set_ylim(0 if single else -top, top)
    ax.axhline(0, color=brand.GREY_50, linewidth=0.8)
    if not client:
        ax.text(0.003, 0.97, "▲ Download", transform=ax.transAxes, ha="left", va="top", fontsize=8,
                color=col["down"])
        ax.text(0.003, 0.03, "▼ Upload", transform=ax.transAxes, ha="left", va="bottom", fontsize=8,
                color=col["up"])

    ax.set_xlim(0, float(duration))
    ax.set_xlabel("Seconds" if client else "Time (s)", color=fg)
    _mbps_axis(ax, fg)


def chart_png(result: TestResult, width_in: float = 7.0, height_in: float = 3.4,
              client: bool = False) -> bytes:
    fig, ax = plt.subplots(figsize=(width_in, height_in), dpi=200)
    draw_wan_chart(ax, result.intervals, result.firewall, result.iperf_start_mono, result.config.duration,
                   factor=result.config.wire_factor(), client=client)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def _fmt(v, suffix="", digits=2):
    return "—" if v is None else f"{v:.{digits}f}{suffix}" if isinstance(v, float) else f"{v}{suffix}"


def default_filename(result: TestResult, technical: bool = False) -> str:
    name = result.config.school_name or result.config.target
    safe = re.sub(r"[^A-Za-z0-9._ -]+", "", name).strip() or "School"
    if technical:
        return f"N4L_iperf_{safe.replace(' ', '_')}_{result.started:%Y-%m-%d_%H%M}_technical.pdf"
    return f"N4L iPerf test results - {safe} - {result.started:%d %b %Y}.pdf"


# ---------------------------------------------------------------- client report

PLUM = colors.HexColor(brand.PLUM)
DOWN = colors.HexColor(brand.CHART["down"])
UP = colors.HexColor(brand.CHART["up"])
INK = colors.black
MUTED = colors.HexColor(GREY_TEXT)
LINE = colors.HexColor(brand.GREY_25)


def _logo(width: float):
    """N4L logo at the given width, or None if the file is missing."""
    if not brand.LOGO.exists():
        return None
    img = Image(str(brand.LOGO), width=width, height=width * 167 / 398)
    img.hAlign = "LEFT"
    return img


def _speed_text(mbps: float) -> tuple[str, str]:
    if mbps >= 1000:
        return f"{mbps / 1000:.2f}", "Gbps"
    return f"{mbps:,.0f}", "Mbps"


def client_speeds(result: TestResult) -> tuple[float | None, float | None]:
    """(download, upload) in on-the-wire Mbps, as shown to clients."""
    down = None
    cap = result.firewall
    if cap and result.iperf_start_mono is not None:
        ws = window_stats(cap, result.iperf_start_mono, result.config.duration)
        down = ws.in_avg if ws else None
    return down, result.delivered_wire_mbps()


def build_pdf(result: TestResult, path: str | Path) -> None:
    """Client-facing report: the school's download and upload speed, nothing technical."""
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.pdfbase.pdfmetrics import stringWidth

    cfg = result.config
    school = cfg.school_name or "School"
    fw_name = result.firewall.hostname if result.firewall else ""
    styles = getSampleStyleSheet()
    reg, bold = brand.pdf_fonts()
    ps = lambda name, **kw: ParagraphStyle(name, parent=styles["Normal"], **{"fontName": reg, **kw})  # noqa: E731
    title = ps("t", fontName=bold, fontSize=24, leading=28, textColor=PLUM)
    sub = ps("s", fontSize=11, leading=15, textColor=INK)
    label = ps("l", fontName=bold, fontSize=10, leading=12, textColor=MUTED, alignment=TA_CENTER)
    big = ps("b", fontName=bold, fontSize=40, leading=44, alignment=TA_CENTER)
    unit = ps("u", fontSize=14, leading=18, textColor=MUTED, alignment=TA_CENTER)
    small = ps("sm", fontSize=9, leading=12, textColor=MUTED, alignment=TA_CENTER)
    h2 = ps("h2", fontName=bold, fontSize=14, leading=17, textColor=PLUM, spaceBefore=6)
    body = ps("body", fontSize=9.5, leading=13.5, textColor=INK, alignment=TA_LEFT)

    width = A4[0] - 3.6 * cm
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            topMargin=1.5 * cm, bottomMargin=1.8 * cm,
                            title=f"{fw_name or school} – N4L iPerf test results")

    # Header: small "N4L iPerf test results" label, the report name as the title, then firewall name and date.
    named = school not in ("School", fw_name)
    heading = school if named else (fw_name or "N4L iPerf test results")
    title.fontSize = min(24.0, width / stringWidth(heading, bold, 1))
    title.leading = title.fontSize + 4
    eyebrow = ParagraphStyle("eyebrow", parent=sub, fontName=bold, fontSize=9, leading=12, textColor=MUTED)
    t = result.started   # N4L style: "Friday 11 December 2026, 10:30am"
    when = f"{t:%A} {t.day} {t:%B %Y}, {t.hour % 12 or 12}:{t:%M}{'am' if t.hour < 12 else 'pm'}"
    subtitle = f"{fw_name} &nbsp;·&nbsp; {when}" if (named and fw_name) else when
    # The N4L logo top left, with clear space below it the height of the logo.
    logo_w = 3.4 * cm
    logo = _logo(logo_w)
    header = Table([[Paragraph("N4L iPerf test results", eyebrow)], [Paragraph(heading, title)],
                    [Paragraph(subtitle, sub)]], colWidths=[width])
    header.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, -1), (-1, -1), 12),
        ("LINEBELOW", (0, -1), (-1, -1), 2, PLUM),
    ]))

    down, up = client_speeds(result)

    def of_plan(mbps: float | None, plan: float | None, caption: str) -> str:
        if mbps is None or not plan:
            return caption
        plan_text = f"{plan / 1000:g} Gbps" if plan >= 1000 else f"{plan:g} Mbps"
        return f"{mbps / plan * 100:.0f}% of the {plan_text} plan"

    def tile(name: str, mbps: float | None, colour, caption: str):
        colour = PLUM if colour == DOWN else INK   # numbers: plum or black; mint is only for the bar
        if mbps is None:
            value, u = "—", "not measured"
        else:
            value, u = _speed_text(mbps)
        return [Paragraph(name.upper(), label), Spacer(1, 4),
                Paragraph(f"<font color='{colour.hexval().replace('0x', '#')}'>{value}</font>", big),
                Paragraph(u, unit), Spacer(1, 6), Paragraph(caption, small)]

    pad = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
           ("TOPPADDING", (0, 0), (-1, -1), 16), ("BOTTOMPADDING", (0, 0), (-1, -1), 16)]
    if down is None and up is not None:
        # No firewall measurement: one combined figure for the connection.
        tiles = Table([[tile("Connection speed", up, DOWN, "Measured across the school's internet connection")]],
                      colWidths=[width])
        tiles.setStyle(TableStyle(pad + [("BOX", (0, 0), (0, 0), 0.8, LINE),
                                         ("LINEABOVE", (0, 0), (0, 0), 4, DOWN)]))
    else:
        half = width / 2 - 6
        tiles = Table([[tile("Download", down, DOWN, of_plan(down, cfg.plan_down, "Data coming into the school")), "",
                        tile("Upload", up, UP, of_plan(up, cfg.plan_up, "Data going out from the school"))]],
                      colWidths=[half, 12, half])
        tiles.setStyle(TableStyle(pad + [
            ("BOX", (0, 0), (0, 0), 0.8, LINE), ("BOX", (2, 0), (2, 0), 0.8, LINE),
            ("LINEABOVE", (0, 0), (0, 0), 4, DOWN), ("LINEABOVE", (2, 0), (2, 0), 4, UP),
        ]))

    story = ([logo, Spacer(1, logo_w * 167 / 398)] if logo else []) + [header, Spacer(1, 0.6 * cm)]
    box = _verdict_box(result, width, body)
    if box:
        story += [box, Spacer(1, 0.5 * cm)]
    story += [tiles, Spacer(1, 0.9 * cm)]

    if result.intervals or result.firewall:
        story += [Paragraph("Speed during the test", h2), Spacer(1, 4),
                  Image(io.BytesIO(chart_png(result, width_in=7.4, height_in=3.0, client=True)),
                        width=width, height=width * 3.0 / 7.4),
                  Spacer(1, 2)]
        if down is not None:
            story.append(Paragraph(f"<font color='{brand.CHART['down']}'>■</font> Download (above the line) "
                                   f"&nbsp;&nbsp; <font color='{brand.CHART['up']}'>■</font> Upload (below the line)",
                                   small))
        story.append(Spacer(1, 0.6 * cm))

    if result.error:
        story += [Spacer(1, 8), Paragraph(f"<font color='{brand.PLUM}'>Note: the test did not complete normally, so "
                                          "these figures may be incomplete.</font>", body)]

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.line(1.8 * cm, 1.3 * cm, A4[0] - 1.8 * cm, 1.3 * cm)
        canvas.setFont(reg, 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(1.8 * cm, 0.9 * cm, f"{fw_name or school} · N4L iPerf Tool {__version__}")
        canvas.drawRightString(A4[0] - 1.8 * cm, 0.9 * cm, f"{result.started:%d %B %Y}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)


# ---------------------------------------------------------------- technical report

def _branded_styles():
    """reportlab's sample styles in N4L fonts: plum title and main headings, grey sub-headings."""
    styles = getSampleStyleSheet()
    reg, bold = brand.pdf_fonts()
    for name in ("Normal", "BodyText"):
        styles[name].fontName = reg
    styles["Title"].fontName, styles["Title"].textColor = bold, PLUM
    styles["Title"].fontSize, styles["Title"].leading, styles["Title"].alignment = 22, 26, 0
    styles["Heading2"].fontName, styles["Heading2"].textColor, styles["Heading2"].fontSize = bold, PLUM, 14
    styles["Heading3"].fontName, styles["Heading3"].textColor = bold, colors.HexColor(GREY_TEXT)
    return styles


def _head_style(size: float) -> TableStyle:
    """Table with a plum header row."""
    reg, bold = brand.pdf_fonts()
    return TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), PLUM),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), reg),
        ("FONTNAME", (0, 0), (-1, 0), bold),
        ("FONTSIZE", (0, 0), (-1, -1), size),
    ])


def build_technical_pdf(result: TestResult, path: str | Path) -> None:
    cfg = result.config
    styles = _branded_styles()
    reg, bold = brand.pdf_fonts()
    mono = ParagraphStyle("mono", parent=styles["Code"], fontSize=7, leading=8.5)
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            topMargin=1.5 * cm, bottomMargin=1.5 * cm,
                            title=f"N4L iPerf technical report – {cfg.school_name or cfg.target}")
    grid = TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor(brand.LIGHT_GREY)),
        ("FONTNAME", (0, 0), (-1, -1), reg),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ])
    logo = _logo(3.0 * cm)
    story = ([logo, Spacer(1, 3.0 * cm * 167 / 398)] if logo else []) + [
        Paragraph("N4L iPerf Tool – technical report", styles["Title"]),
        Paragraph(f"<b>{cfg.school_name or 'School'}</b> &nbsp;·&nbsp; {cfg.target} &nbsp;·&nbsp; "
                  f"{result.started.day} {result.started:%B %Y}, {result.started:%H:%M}", styles["Normal"]),
        Spacer(1, 0.4 * cm),
    ]

    if result.error:
        story += [Paragraph(f"<font color='{brand.PLUM}'><b>Test error:</b> {result.error}</font>",
                            styles["Normal"]), Spacer(1, 0.3 * cm)]
    box = _verdict_box(result, 17 * cm, styles["Normal"])
    if box:
        story += [box, Spacer(1, 0.4 * cm)]

    if result.firewall:
        story += _firewall_section(result, styles)

    # Results
    story.append(Paragraph("iperf3 results" if result.firewall else "Results", styles["Heading2"]))
    header = ["Flow", "Loop throughput", "% of requested", "Packet loss", "Jitter", "TCP retransmits"]
    rows = [header]
    target = cfg.total_mbps()
    for s in result.receiver_summaries():
        pct = f"{s.mbps / target * 100:.0f}%" if target > 0 else "—"
        loss = (f"{s.loss_pct:g}% ({s.lost}/{s.total})" if s.loss_pct is not None else "—")
        rows.append([s.series, f"{s.mbps:.1f} Mbps", pct, loss, _fmt(s.jitter_ms, " ms", 3),
                     _fmt(s.retransmits)])
    if len(rows) == 1:
        rows.append(["No summary", "—", "—", "—", "—", "—"])
    t = Table(rows, hAlign="LEFT")
    t.setStyle(_head_style(9))
    note = ("Test traffic is reflected by the school's Palo Alto firewall (WAN in → WAN out), so each flow "
            "crosses the school's WAN link once inbound and once outbound. Throughput is therefore a combined "
            "loop figure (limited by the slower direction), not an independent download or upload result.")
    if cfg.direction == "both":
        note += " With --bidir, both flows share each direction of the link, so each flow shows roughly half."
    story += [t, Spacer(1, 0.2 * cm),
              Paragraph(f"<font size=8 color='{GREY_TEXT}'>{note}</font>", styles["Normal"]),
              Spacer(1, 0.4 * cm)]

    if result.intervals or result.firewall:
        height = 8.3 * cm
        story += [Paragraph("Download and upload over time", styles["Heading2"]),
                  Image(io.BytesIO(chart_png(result)), width=17 * cm, height=height)]

    # Parameters
    direction = {"forward": "Forward (VM-B → school → VM-A)", "reverse": "Reverse (VM-A → school → VM-B, -R)",
                 "both": "Both at once (--bidir)"}[cfg.direction]
    params = [
        ["Protocol", cfg.protocol],
        ["Direction", direction],
        ["Duration", f"{cfg.duration} s"],
        ["Bandwidth per stream", f"{cfg.bandwidth:g} {cfg.bw_unit}bps" if cfg.bandwidth > 0 else "unlimited"],
        ["Parallel streams", str(cfg.streams)],
        ["Requested total", f"{target:g} Mbps" if target > 0 else "unlimited"],
        ["School plan (down / up)", f"{cfg.plan_down:g} / {cfg.plan_up:g} Mbps" if cfg.plan_down and cfg.plan_up
         else "not given"],
        ["Packet length (-l)", f"{cfg.length} bytes" if cfg.protocol == "UDP" and cfg.length else "default"],
        ["iperf port", str(cfg.port)],
        ["Target (school WAN IP)", cfg.target],
        ["Test client", f"VM-B via {cfg.ssh_host}:{cfg.ssh_port}"],
        ["Tool version", f"N4L iPerf Tool {__version__}"],
    ]
    story += [Spacer(1, 0.3 * cm), Paragraph("Test parameters", styles["Heading2"])]
    pt = Table(params, colWidths=[5 * cm, 12 * cm], hAlign="LEFT")
    pt.setStyle(grid)
    story += [pt, Spacer(1, 0.3 * cm),
              Paragraph("Command", styles["Heading3"]), Preformatted(result.command, mono)]

    # Appendices
    if result.firewall and result.firewall.samples and result.iperf_start_mono is not None:
        cap, t0 = result.firewall, result.iperf_start_mono
        rows = [["Time (s)", "WAN in Mbps", "WAN out Mbps", "In pps", "Out pps", "In drops"]]
        rows += [[f"{s.mono - t0:.1f}", f"{s.in_mbps:.1f}", f"{s.out_mbps:.1f}",
                  f"{s.in_pps:,.0f}", f"{s.out_pps:,.0f}", str(s.in_drops)] for s in cap.samples]
        st = Table(rows, hAlign="LEFT", repeatRows=1)
        st.setStyle(TableStyle(list(_head_style(7.5).getCommands()) + [("ALIGN", (0, 0), (-1, -1), "RIGHT")]))
        story += [PageBreak(), Paragraph("Firewall samples (time 0 = iperf3 start)", styles["Heading2"]), st]
    story += [PageBreak(), Paragraph("Raw iperf3 output", styles["Heading2"]),
              Preformatted("\n".join(result.raw), mono)]
    doc.build(story)


def _firewall_section(result: TestResult, styles) -> list:
    cap: FwCapture = result.firewall
    t0, duration = result.iperf_start_mono, result.config.duration
    head = _head_style(9)
    iface = cap.interface
    out = [Paragraph("Measured on the school firewall", styles["Heading2"]),
           Paragraph(f"<font size=9>{cap.hostname} ({cap.host}) · interface <b>{iface.name}</b>"
                     f"{' · zone ' + iface.zone if iface.zone else ''}"
                     f"{' · link ' + str(iface.speed_mbps) + ' Mbps' if iface.speed_mbps else ''}"
                     f" · sampled every {cap.interval:g} s</font>", styles["Normal"]),
           Spacer(1, 0.2 * cm)]
    if cap.error:
        out += [Paragraph(f"<font color='{brand.PLUM}'><b>Firewall polling error:</b> {cap.error}</font>",
                          styles["Normal"]), Spacer(1, 0.2 * cm)]
    ws = window_stats(cap, t0, duration) if t0 is not None else None
    if ws:
        link = iface.speed_mbps
        peak = lambda v, bad: ("≈ link speed*" if bad else  # noqa: E731
                               f"{v:.1f} Mbps" + (f" ({v / link * 100:.0f}% of link)" if link else ""))
        delivered = result.delivered_wire_mbps()
        rows = [["", "Average during test", "Peak / note", "Source"],
                ["School download – arrived at the firewall", f"{ws.in_avg:.1f} Mbps",
                 peak(ws.in_peak, ws.in_peak_artefact), "Firewall WAN in"],
                ["Sent back out by the firewall", f"{ws.out_avg:.1f} Mbps",
                 peak(ws.out_peak, ws.out_peak_artefact), "Firewall WAN out"]]
        if delivered is not None:
            share = f"{min(delivered / ws.out_avg, 1) * 100:.0f}% of what the firewall sent" if ws.out_avg else "—"
            rows.append(["School upload – delivered to the lab", f"{delivered:.1f} Mbps", share,
                         f"iperf3 received ({result.received_mbps():.1f} payload)"])
        t = Table(rows, hAlign="LEFT")
        t.setStyle(head)
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5)]))   # fits the page width
        notes = ["Download is measured on the firewall's WAN port. The firewall can push traffic onto its port "
                 "faster than the ISP's upload limit; the excess is dropped after the firewall, so the upload "
                 "figure is what actually reached the lab."]
        if delivered is not None:
            notes.append(f"iperf3 counts only the data inside each packet, so the upload figure is converted to "
                         f"the on-the-wire rate (× {result.config.wire_factor():.3f} for IP, "
                         f"{result.config.protocol} and Ethernet headers), the same basis as the firewall counters.")
        if ws.from_totals:
            notes.append("Averages are total bytes counted across the test divided by the test duration, and "
                         "include any normal school traffic at the same time.")
        if ws.in_peak_artefact or ws.out_peak_artefact:
            notes.append("* A sample above the link speed is a timing artefact (uneven sample spacing), not a "
                         "real peak; use the average.")
        out += [t, Spacer(1, 0.15 * cm),
                Paragraph(f"<font size=8 color='{GREY_TEXT}'>{' '.join(notes)}</font>", styles["Normal"]),
                Spacer(1, 0.3 * cm)]
    else:
        out += [Paragraph("No firewall samples fell inside the test window.", styles["Normal"])]

    totals = result.udp_totals()
    pw = window_packets(cap, t0, duration) if t0 is not None else None
    if totals and pw and totals[0] > 0:
        lb = loss_breakdown(totals[0], totals[1], pw)
        rows = [["Point on the path", "Packets", "% of sent"]]
        rows += [[name, f"{n:,}", f"{p:.0f}%"] for name, n, p in lb.rows()]
        t = Table(rows, hAlign="LEFT")
        t.setStyle(head)
        out += [Paragraph("Where the test packets were lost", styles["Heading3"]), t, Spacer(1, 0.15 * cm),
                Paragraph(f"<b>{lb.verdict}</b>", styles["Normal"])]
        extra = f"Firewall WAN drops during the window: {pw.in_drops:,}, receive errors: {pw.in_errors:,}."
        if lb.background_note:
            extra += " " + lb.background_note
        out += [Paragraph(f"<font size=8 color='{GREY_TEXT}'>{extra}</font>", styles["Normal"]),
                Spacer(1, 0.4 * cm)]
    return out
