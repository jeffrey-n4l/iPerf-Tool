"""N4L iPerf Tool – GUI front end for running iperf3 through the SSH jump server.

Run:  python3 iperf_gui.py
"""

from __future__ import annotations

import queue
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk
import matplotlib
matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

import brand  # noqa: E402
from firewall_monitor import (FirewallPoller, FwSample, PanApiError, PanFirewall,  # noqa: E402
                              default_wan, interface_ipv4, loss_breakdown, window_packets, window_stats)
from iperf_runner import Interval, Summary, TestConfig, TestResult, run_test  # noqa: E402
from preflight import CHECKS, run_checks  # noqa: E402
from schools import (load_lab_settings, load_plan, load_report_names, load_schools,  # noqa: E402
                     load_setting, save_plan, save_report_name, save_setting)
from version import __version__, latest_release  # noqa: E402
from history import Saved, has_data, open_path, reports_root, save_test  # noqa: E402
from report import client_speeds, draw_wan_chart  # noqa: E402
from verdict import (MEETS, SIMPLE_DURATION, SIMPLE_OVERSHOOT, SIMPLE_STREAMS, apply_simple_settings,  # noqa: E402
                     make_verdict, simple_rate_per_stream)

APP_TITLE = "N4L iPerf Tool"
RUN_TEXT = "▶  Run test"
STOP_TEXT = "■  Stop test"
BACKSTOP_SECONDS = 120   # on top of the test duration: connect, handshake, final firewall reading
STOP_GRACE_SECONDS = 5   # after Stop, how long to wait for the test to wind down on its own
MAX_LISTED = 200       # school dropdown entries shown at once
HIGH_RATE_MBPS = 2000   # Low-level design: 2 Gbps+ can cause performance issues
# N4L colours, as (light mode, dark mode). Full plum is too dark to read on the dark background,
# so dark mode uses the 50% plum tint for text.
ATTENTION = (brand.PLUM_WEB, brand.PLUM_50)     # errors and warnings (always with ⚠ or a dialog too)
GOOD = ("gray10", brand.MINT)                   # e.g. "Connected"
NORMAL = ("gray10", "gray90")
PANEL = (brand.PLUM_TINT, brand.PLUM_WEB)       # info boxes: pale plum, or plum with white text


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        brand.apply_app_theme(self)
        self.title(APP_TITLE)
        self.geometry("1280x880")
        self.minsize(1100, 720)
        self.events: queue.Queue = queue.Queue()
        self.result: TestResult | None = None
        self.running = False
        self.fw: PanFirewall | None = None          # logged-in firewall session
        self.fw_wan = None                          # FwInterface picked as the school's WAN (zone INTERNET)
        self.poller: FirewallPoller | None = None
        self.pending: TestResult | None = None      # iperf finished, waiting for the last firewall read
        self.t0: float | None = None                # time.monotonic() of iperf start (chart time 0)
        self.run_id = 0                             # events from an older run are ignored
        self.cancel: threading.Event | None = None  # set to stop the running test
        self.worker: threading.Thread | None = None
        self.cfg: TestConfig | None = None          # settings of the running test
        self.deadline: float | None = None          # backstop: give up if no result by then
        self.stop_deadline: float | None = None     # after Stop: finish anyway if the worker is slow
        try:
            self.schools = load_schools()
            self.school_error = None
        except Exception as e:                      # bad file: keep going without a list
            self.schools, self.school_error = [], str(e)
        try:
            self.lab, self.lab_error = load_lab_settings(), None
        except ValueError as e:                     # no lab.json yet: explain when a test is started
            self.lab, self.lab_error = None, str(e)
        self.adv_widgets: list = []                 # shown only in Advanced mode
        self.simple_widgets: list = []              # shown only in Simple mode
        self.mode = ctk.StringVar(value=load_setting("mode", "Simple"))
        if self.mode.get() not in ("Simple", "Advanced"):
            self.mode.set("Simple")
        self.school_by_label = {s.display: s for s in self.schools}
        self.school_labels = list(self.school_by_label)

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self._build_header()
        self._build_form()
        self._build_advanced()
        self._build_results()
        self._update_total()
        self._update_preview()
        self._update_simple_summary()
        self._apply_mode()
        self.after(100, self._poll_events)
        threading.Thread(target=lambda: self.events.put(("update", latest_release(), None)),
                         daemon=True).start()

    # ------------------------------------------------------------ form

    def _logo_image(self, height: int):
        """The N4L logo as a CTkImage (plum in light mode, white in dark mode), or None if the files are missing."""
        if not (brand.LOGO.exists() and brand.LOGO_REVERSED.exists()):
            return None
        from PIL import Image
        # The two files differ in size: scale the white one to the plum one's width (keeping its shape)
        # and pad the plum one by the odd pixel, so both have the same size.
        light, dark = Image.open(brand.LOGO).convert("RGBA"), Image.open(brand.LOGO_REVERSED).convert("RGBA")
        dark = dark.resize((light.width, round(dark.height * light.width / dark.width)), Image.LANCZOS)
        pad = Image.new("RGBA", dark.size, (0, 0, 0, 0))
        pad.paste(light, (0, 0))
        return ctk.CTkImage(light_image=pad, dark_image=dark, size=(round(height * dark.width / dark.height), height))

    def _build_header(self):
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=18, pady=(14, 6))
        bar.grid_columnconfigure(1, weight=1)
        logo_h = 34
        logo = self._logo_image(logo_h)
        if logo:
            ctk.CTkLabel(bar, image=logo, text="").grid(row=0, column=0, sticky="w")
        # Clear space beside the logo at least its own height (N4L logo rule).
        title = ctk.CTkFrame(bar, fg_color="transparent")
        title.grid(row=0, column=1, sticky="w", padx=(logo_h if logo else 0, 0))
        ctk.CTkLabel(title, text="iPerf Tool", font=ctk.CTkFont(size=20, weight="bold")).grid(row=0, column=0)
        ctk.CTkLabel(title, text=f"v{__version__}", text_color="gray", font=ctk.CTkFont(size=14)).grid(
            row=0, column=1, padx=(8, 0), pady=(4, 0))
        # Filled in if GitHub has a newer release (checked once, in the background, at start-up).
        self.update_link = ctk.CTkLabel(title, text="", text_color=(brand.PLUM_WEB, brand.PLUM_50), cursor="hand2",
                                        font=ctk.CTkFont(size=13, underline=True))
        self.update_link.grid(row=0, column=2, padx=(18, 0), pady=(3, 0))
        self.update_link.grid_remove()
        ctk.CTkSegmentedButton(bar, values=["Simple", "Advanced"], variable=self.mode, width=200,
                               command=lambda _v: self._on_mode()).grid(row=0, column=2, sticky="e")

    def _build_form(self):
        left = ctk.CTkFrame(self, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(12, 6), pady=6)
        left.grid_rowconfigure(0, weight=1)
        left.grid_columnconfigure(0, weight=1)
        form = ctk.CTkScrollableFrame(left, width=330)
        form.grid(row=0, column=0, sticky="nsew")
        form.grid_columnconfigure(0, weight=1)
        self.form = form
        self._row = 0
        self.vars: dict[str, ctk.StringVar] = {}
        small = ctk.CTkFont(size=11)

        self._label(form, "School", top=4)
        self.vars["school_name"] = ctk.StringVar(value="")
        # Only MAX_LISTED entries go into the dropdown at once (building 2,500 menu items is slow);
        # typing filters the full list.
        self.school_box = ctk.CTkComboBox(form, values=self.school_labels[:MAX_LISTED] or ["(no school list loaded)"],
                                          variable=self.vars["school_name"], command=self._on_school_selected)
        self._place(self.school_box)
        # Type to filter the list; Enter picks the first match.
        self.school_box._entry.bind("<KeyRelease>", self._filter_schools)
        self.school_list_note = ctk.CTkLabel(form, text=self._school_list_text(), text_color="gray", font=small,
                                             anchor="w", justify="left", wraplength=320)
        self._place(self.school_list_note, pady=0)
        self.fw_status = ctk.CTkLabel(form, text="Firewall not connected", text_color="gray", anchor="w",
                                      justify="left", wraplength=320)
        self._place(self.fw_status, pady=(2, 0))

        self._field(form, "report_name", "Name on report", placeholder="e.g. Example High School")

        # Plan speed: download / upload in Mbps, remembered per school.
        self._label(form, "Plan speed (Mbps)")
        plan_row = ctk.CTkFrame(form, fg_color="transparent")
        self._place(plan_row)
        plan_row.grid_columnconfigure((0, 1), weight=1)
        self.vars["plan_down"] = ctk.StringVar(value="")
        self.vars["plan_up"] = ctk.StringVar(value="")
        ctk.CTkEntry(plan_row, textvariable=self.vars["plan_down"], placeholder_text="download").grid(
            row=0, column=0, sticky="ew", padx=(0, 4))
        ctk.CTkEntry(plan_row, textvariable=self.vars["plan_up"], placeholder_text="upload").grid(
            row=0, column=1, sticky="ew", padx=(4, 0))
        self.plan_note = ctk.CTkLabel(form, text="", text_color="gray", font=small, anchor="w", justify="left")
        self._place(self.plan_note, pady=0)

        self._label(form, "Firewall API password")
        pw_row = ctk.CTkFrame(form, fg_color="transparent")
        self._place(pw_row)
        pw_row.grid_columnconfigure(0, weight=1)
        self.vars["fw_password"] = ctk.StringVar(value="")
        ctk.CTkEntry(pw_row, textvariable=self.vars["fw_password"], show="•").grid(row=0, column=0, sticky="ew")
        self.fw_connect_btn = ctk.CTkButton(pw_row, text="Connect", width=96, command=self._fw_connect)
        self.fw_connect_btn.grid(row=0, column=1, padx=(8, 0))

        self._field(form, "ssh_password", "Lab server password", show="•")

        # What the test will send: worked out from the plan (Simple) or the iperf3 options (Advanced).
        self.simple_summary = ctk.CTkLabel(form, text="", text_color="gray", anchor="w", justify="left",
                                           wraplength=320)
        self._place(self.simple_summary, pady=(14, 4))
        self.simple_widgets.append(self.simple_summary)
        self.total_label = ctk.CTkLabel(form, text="", text_color="gray", anchor="w", justify="left",
                                        wraplength=320)
        self._place(self.total_label, pady=(14, 4))
        self.adv_widgets.append(self.total_label)

        self.run_btn = ctk.CTkButton(left, text=RUN_TEXT, height=44, font=ctk.CTkFont(size=15, weight="bold"),
                                     command=self._run_or_stop)
        self.run_btn.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.run_btn_colors = (self.run_btn.cget("fg_color"), self.run_btn.cget("hover_color"))

        for key in ("plan_down", "plan_up"):
            self.vars[key].trace_add("write", lambda *_: self._update_simple_summary())

    def _build_advanced(self):
        """The iperf3 and firewall settings shown along the bottom in Advanced mode."""
        box = ctk.CTkFrame(self)
        box.grid(row=2, column=0, columnspan=2, sticky="ew", padx=12, pady=(6, 12))
        self.adv_widgets.append(box)
        for c in range(4):
            box.grid_columnconfigure(c, weight=1, uniform="adv")

        def cell(row, col, label, widget):
            ctk.CTkLabel(box, text=label, anchor="w").grid(row=row * 2, column=col, sticky="w", padx=12,
                                                         pady=(8 if row == 0 else 4, 0))
            widget.grid(row=row * 2 + 1, column=col, sticky="ew", padx=12, pady=(2, 4))

        def entry(key, default="", placeholder=None):
            self.vars[key] = ctk.StringVar(value=default)
            return ctk.CTkEntry(box, textvariable=self.vars[key], placeholder_text=placeholder)

        self.vars["protocol"] = ctk.StringVar(value="UDP")
        cell(0, 0, "Protocol", ctk.CTkSegmentedButton(box, values=["UDP", "TCP"], variable=self.vars["protocol"],
                                                      command=lambda _v: self._on_protocol()))
        cell(0, 1, "Duration, s (-t)", entry("duration", "15"))
        bw_row = ctk.CTkFrame(box, fg_color="transparent")
        bw_row.grid_columnconfigure(0, weight=1)
        self.vars["bandwidth"] = ctk.StringVar(value="100")
        ctk.CTkEntry(bw_row, textvariable=self.vars["bandwidth"]).grid(row=0, column=0, sticky="ew")
        self.vars["bw_unit"] = ctk.StringVar(value="M")
        ctk.CTkOptionMenu(bw_row, values=["K", "M", "G"], width=60, variable=self.vars["bw_unit"],
                          command=lambda _v: self._update_total()).grid(row=0, column=1, padx=(6, 0))
        cell(0, 2, "Bandwidth per stream (-b)", bw_row)
        cell(0, 3, "Parallel streams (-P)", entry("streams", "8"))

        cell(1, 0, "Sample every, s", entry("fw_interval", "2"))
        cell(1, 1, "School WAN IP", entry("target", placeholder="filled in from the firewall"))
        cell(1, 2, "Firewall management IP", entry("fw_host", placeholder="from the school list"))
        cell(1, 3, "API username", entry("fw_user", load_setting("fw_user", "")))

        self.cmd_preview = ctk.CTkLabel(box, text="", wraplength=1100, justify="left", anchor="w",
                                        font=ctk.CTkFont(family="Menlo", size=11), text_color="gray")
        self.cmd_preview.grid(row=4, column=0, columnspan=4, sticky="ew", padx=12, pady=(4, 10))

        for key in ("bandwidth", "streams"):
            self.vars[key].trace_add("write", lambda *_: self._update_total())
        for name in ("target", "protocol", "duration", "bandwidth", "bw_unit", "streams"):
            self.vars[name].trace_add("write", lambda *_: self._update_preview())

    def _label(self, parent, text: str, top: int = 12):
        ctk.CTkLabel(parent, text=text, anchor="w").grid(row=self._row, column=0, sticky="w", padx=6, pady=(top, 2))
        self._row += 1

    def _place(self, widget, pady=(0, 2)):
        widget.grid(row=self._row, column=0, sticky="ew", padx=6, pady=pady)
        self._row += 1

    def _field(self, parent, key, label, default="", show=None, placeholder=None):
        self._label(parent, label)
        self.vars[key] = ctk.StringVar(value=default)
        e = ctk.CTkEntry(parent, textvariable=self.vars[key], show=show, placeholder_text=placeholder)
        self._place(e)
        return e

    # ------------------------------------------------------------ simple / advanced

    def _simple(self) -> bool:
        return self.mode.get() == "Simple"

    def _on_mode(self):
        save_setting("mode", self.mode.get())
        self._apply_mode()

    def _apply_mode(self):
        simple = self._simple()
        for w in self.adv_widgets:
            w.grid_remove() if simple else w.grid()
        for w in self.simple_widgets:
            w.grid() if simple else w.grid_remove()
        self.plan_note.configure(text="Download / upload · remembered per school" if simple else
                                 "Optional: gives a verdict against the plan")
        for key in getattr(self, "cards", {}):
            self._refresh_card(key)
        if hasattr(self, "cards_frame"):
            # Simple: the two figures share the width; Advanced: five equal columns.
            for i in (2, 3, 4):
                self.cards_frame.grid_columnconfigure(i, weight=0 if simple else 1, uniform="" if simple else "cards")
        if hasattr(self, "fig") and not self.running:
            self._redraw_chart()

    def _plan(self) -> tuple[float, float] | None:
        """The plan speed typed in, or None if both boxes are empty. Raises ValueError if it's not valid."""
        down, up = self.vars["plan_down"].get().strip(), self.vars["plan_up"].get().strip()
        if not down and not up:
            return None
        try:
            d, u = float(down), float(up)
        except ValueError:
            raise ValueError("Plan speed: enter the download and upload speeds in Mbps, e.g. 1000 and 500.")
        if d <= 0 or u <= 0:
            raise ValueError("Plan speed: both speeds must be more than 0 Mbps.")
        return d, u

    def _update_simple_summary(self):
        try:
            plan = self._plan()
        except ValueError:
            plan = None
        if not plan:
            self.simple_summary.configure(text="Enter the school's plan speed to set up the test.", text_color="gray")
            return
        per = simple_rate_per_stream(plan[0])
        total = per * SIMPLE_STREAMS
        total_text = f"{total / 1000:.2f} Gbps" if total >= 1000 else f"{total:,.0f} Mbps"
        text = (f"Test: UDP, {total_text} for {SIMPLE_DURATION} s "
                f"({SIMPLE_OVERSHOOT * 100:.0f}% of the download plan, {SIMPLE_STREAMS} streams)")
        high = total >= HIGH_RATE_MBPS
        if high:
            text += "\n⚠ 2 Gbps+ can affect performance – run out of hours"
        self.simple_summary.configure(text=text, text_color=ATTENTION if high else "gray")

    def _school_list_text(self) -> str:
        if self.school_error:
            return f"School list couldn't be read: {self.school_error}"
        if not self.schools:
            return "No school list found: put schools.csv in the src/data folder. Or type the school name and fill in the details below."
        return f"{len(self.schools)} schools · type to search"

    def _filter_schools(self, event=None):
        if not self.schools:
            return
        text = self.vars["school_name"].get().strip().lower()
        matches = [l for l in self.school_labels if text in l.lower()] if text else self.school_labels
        self.school_box.configure(values=matches[:MAX_LISTED] or ["(no match)"])
        if event is not None and event.keysym == "Return" and matches:
            self.vars["school_name"].set(matches[0])
            self._on_school_selected(matches[0])

    def _on_school_selected(self, label: str):
        school = self.school_by_label.get(label)
        if not school:
            return
        self.vars["report_name"].set(school.name or load_report_names().get(school.hostname, ""))
        self.vars["fw_host"].set(school.mgmt_ip)
        self.vars["target"].set("")
        plan = load_plan(school.hostname)
        self.vars["plan_down"].set(f"{plan[0]:g}" if plan else "")
        self.vars["plan_up"].set(f"{plan[1]:g}" if plan else "")
        self.school_box.configure(values=self.school_labels[:MAX_LISTED])
        if self.vars["fw_user"].get().strip() and self.vars["fw_password"].get():
            self._fw_connect()
        else:
            self.fw_status.configure(text="Enter the firewall API password, then Connect.", text_color="gray")

    def _selected_school_name(self) -> str:
        typed = self.vars["report_name"].get().strip()
        if typed:
            return typed
        label = self.vars["school_name"].get().strip()
        school = self.school_by_label.get(label)
        return school.report_name if school else label

    def _fw_connect(self):
        host = self.vars["fw_host"].get().strip()
        user = self.vars["fw_user"].get().strip()
        password = self.vars["fw_password"].get()
        if not user:
            self.fw_status.configure(text="⚠ Set the firewall API username once under Advanced. It's remembered.",
                                     text_color=ATTENTION)
            return
        if not host:
            self.fw_status.configure(text="⚠ Pick a school first (or type its management IP under Advanced).",
                                     text_color=ATTENTION)
            return
        self.fw_connect_btn.configure(state="disabled", text="Connecting…")
        self.fw_status.configure(text="Connecting…", text_color="gray")

        def worker():
            try:
                # School firewalls use self-signed management certificates, so the connection is
                # encrypted but the certificate isn't checked against a trusted authority.
                fw = PanFirewall(host)
                fw.login(user, password)
                ifaces = fw.interfaces()
                if not ifaces:
                    raise PanApiError("The firewall returned no interfaces.")
                self.events.put(("fw_connected", (fw, ifaces), None))
            except PanApiError as e:
                self.events.put(("fw_connect_error", str(e), None))
            except Exception as e:      # never leave the button on "Connecting…"
                traceback.print_exc()
                self.events.put(("fw_connect_error", f"Couldn't connect ({type(e).__name__}: {e}).", None))

        threading.Thread(target=worker, daemon=True).start()

    def _fw_connected(self, fw: PanFirewall, ifaces):
        if self.fw:
            self.fw.close()
        self.fw = fw
        save_setting("fw_user", self.vars["fw_user"].get().strip())   # not secret; the password never is saved
        wan = default_wan(ifaces)          # the interface in zone INTERNET
        self.fw_wan = wan
        self.fw_connect_btn.configure(state="normal", text="Reconnect")
        wan_ip = interface_ipv4(wan) if wan else None
        if wan_ip:
            self.vars["target"].set(wan_ip)
            self.fw_status.configure(text=f"Connected: {fw.hostname} · WAN {wan.name} {wan_ip}",
                                     text_color=GOOD)
        else:
            self.fw_status.configure(text=f"Connected: {fw.hostname}, but no WAN IP was found on the INTERNET "
                                          "interface. Type the school WAN IP.", text_color=ATTENTION)

    def _on_protocol(self):
        udp = self.vars["protocol"].get() == "UDP"
        if not udp and self.vars["bandwidth"].get().strip() in ("", "100"):
            self.vars["bandwidth"].set("0")   # TCP: 0 = unlimited
        elif udp and self.vars["bandwidth"].get().strip() in ("", "0"):
            self.vars["bandwidth"].set("100")
        self._update_total()
        self._update_preview()

    def _update_total(self):
        try:
            bw = float(self.vars["bandwidth"].get() or 0)
            n = int(self.vars["streams"].get() or 0)
        except ValueError:
            self.total_label.configure(text="Total: enter numbers")
            return
        unit = self.vars["bw_unit"].get()
        if bw <= 0:
            self.total_label.configure(text=f"Total: unlimited × {n} streams")
            return
        total_mbps = bw * n * {"K": 0.001, "M": 1, "G": 1000}[unit]
        total = f"{total_mbps / 1000:g} Gbps" if total_mbps >= 1000 else f"{total_mbps:g} Mbps"
        text = f"Test: {bw:g} {unit}bps × {n} streams = {total}"
        high = total_mbps >= HIGH_RATE_MBPS
        if high:
            text += "\n⚠ 2 Gbps+ can affect performance – run out of hours"
        self.total_label.configure(text=text, text_color=ATTENTION if high else "gray")

    def _update_preview(self):
        try:
            cfg = self._config()
            cfg.target = cfg.target or "<school-ip>"
            cmd = cfg.build_command()
        except Exception:
            cmd = "(check the numeric fields)"
        self.cmd_preview.configure(text=cmd)

    def _config(self) -> TestConfig:
        """The test settings from the form. Raises ValueError if something needed is missing or wrong."""
        v = {k: var.get().strip() for k, var in self.vars.items()}
        lab = self.lab
        plan = self._plan()
        if self._simple():
            if not plan:
                raise ValueError("Enter the school's plan speed (download and upload, in Mbps). "
                                 "It's remembered for next time.")
            v.update(protocol="UDP", duration=str(SIMPLE_DURATION), bandwidth="0", bw_unit="M",
                     streams=str(SIMPLE_STREAMS))
        cfg = TestConfig(
            ssh_host=lab.ssh_host if lab else "", ssh_port=lab.ssh_port if lab else 22,
            ssh_user=lab.ssh_user if lab else "",
            ssh_password=self.vars["ssh_password"].get(),
            target=v["target"], school_name=self._selected_school_name(),
            protocol=v["protocol"], duration=int(v["duration"]),
            bandwidth=float(v["bandwidth"] or 0), bw_unit=v["bw_unit"], streams=int(v["streams"]),
            # Fixed settings: 1400-byte packets, port 5201, 1-second reports, Reverse direction
            # (same loop as Forward, but VM-B receives so results are live every second).
            length=1400, port=5201, interval=1, direction="reverse",
            plan_down=plan[0] if plan else None, plan_up=plan[1] if plan else None,
        )
        if self._simple():
            apply_simple_settings(cfg)
        return cfg

    # ------------------------------------------------------------ results panel

    def _build_results(self):
        panel = ctk.CTkFrame(self)
        panel.grid(row=1, column=1, sticky="nsew", padx=(6, 12), pady=6)
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(3, weight=3)
        panel.grid_rowconfigure(7, weight=1)

        self.status = ctk.CTkLabel(panel, text="Ready. Connect the VPN and enable the school's Palo Alto reflection rules, then run a test.",
                                   anchor="w", justify="left", wraplength=820, font=ctk.CTkFont(size=13))
        self.status.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))

        # Verdict against the school's plan, shown once a test with a plan speed has finished.
        self.verdict_label = ctk.CTkLabel(panel, text="", anchor="w", justify="left", wraplength=820,
                                          font=ctk.CTkFont(size=15), corner_radius=8)
        self.verdict_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 6), ipadx=10, ipady=8)
        self.verdict_label.grid_remove()

        cards = ctk.CTkFrame(panel, fg_color="transparent")
        cards.grid(row=2, column=0, sticky="ew", padx=10)
        self.cards, self.card_titles, self.sub_adv, self.sub_plan = {}, {}, {}, {}
        # key: (Simple title, Advanced title)
        self.cards_frame = cards
        for i, (key, titles) in enumerate([("fw_in", ("Download", "Download (firewall in)")),
                                           ("fw_out", ("Upload", "Upload (delivered)")),
                                           ("loop", ("", "Loop (iperf)")),
                                           ("loss", ("", "Packet loss")), ("jitter", ("", "Jitter / retransmits"))]):
            cards.grid_columnconfigure(i, weight=1, uniform="cards")
            card = ctk.CTkFrame(cards, corner_radius=10, fg_color=("gray93", "gray21"))
            card.grid(row=0, column=i, sticky="nsew", padx=4, pady=4)
            if key in ("loop", "loss", "jitter"):
                self.adv_widgets.append(card)
            title = ctk.CTkLabel(card, text=titles[1], text_color="gray")
            title.pack(anchor="w", padx=14, pady=(10, 0))
            self.card_titles[key] = (title, titles)
            val = ctk.CTkLabel(card, text="—", font=ctk.CTkFont(size=24, weight="bold"))
            val.pack(anchor="w", padx=14)
            sub = ctk.CTkLabel(card, text=" ", text_color="gray", font=ctk.CTkFont(size=12),
                               wraplength=150, justify="left")
            sub.pack(anchor="w", padx=14, pady=(0, 10))
            self.cards[key] = (val, sub)

        dark = ctk.get_appearance_mode() == "Dark"
        self.fg, self.bg = ("#e5e7eb", "#2b2b2b") if dark else ("#000000", "#ffffff")
        self.fig = Figure(figsize=(7, 3.6), dpi=100, facecolor=self.bg)
        self._reset_chart()
        self.canvas = FigureCanvasTkAgg(self.fig, master=panel)
        self.canvas.get_tk_widget().grid(row=3, column=0, sticky="nsew", padx=14, pady=6)

        btns = ctk.CTkFrame(panel, fg_color="transparent")
        btns.grid(row=4, column=0, sticky="w", padx=14, pady=(2, 4))
        outline = dict(height=36, state="disabled", fg_color="transparent", border_width=2,
                       border_color=(brand.PLUM_WEB, brand.PLUM_50), text_color=(brand.PLUM_WEB, "white"),
                       hover_color=(brand.PLUM_TINT, "gray25"))
        self.pdf_btn = ctk.CTkButton(btns, text="Open report", command=self._open_report, **outline)
        self.pdf_btn.grid(row=0, column=0, padx=(0, 10))
        self.saved_btn = ctk.CTkButton(btns, text="Show saved tests", command=self._show_saved,
                                       **{**outline, "state": "normal"})
        self.saved_btn.grid(row=0, column=1, padx=(0, 10))
        self.tech_btn = ctk.CTkButton(btns, text="Open technical report",
                                      command=lambda: self._open_report(technical=True), **outline)
        self.tech_btn.grid(row=0, column=2, padx=(0, 10))
        self.adv_widgets.append(self.tech_btn)
        self.saved_note = ctk.CTkLabel(panel, text="Every test is saved automatically.", text_color="gray",
                                       anchor="w", font=ctk.CTkFont(size=11))
        self.saved_note.grid(row=5, column=0, sticky="w", padx=14, pady=(0, 6))
        self.saved: Saved | None = None

        raw = ctk.CTkLabel(panel, text="Raw output", anchor="w")
        raw.grid(row=6, column=0, sticky="ew", padx=14)
        self.log = ctk.CTkTextbox(panel, font=ctk.CTkFont(family="Menlo", size=11), wrap="none", height=110)
        self.log.grid(row=7, column=0, sticky="nsew", padx=14, pady=(2, 12))
        self.adv_widgets += [raw, self.log]

    def _set_sub(self, key: str, text: str):
        """The small line under a result figure (technical detail; Simple mode shows % of plan when known)."""
        self.sub_adv[key] = text
        self._refresh_card(key)

    def _refresh_card(self, key: str):
        title, titles = self.card_titles[key]
        simple = self._simple()
        title.configure(text=titles[0] if simple else titles[1])
        plan = self.sub_plan.get(key) if simple else None
        sub = self.cards[key][1]
        if plan:
            sub.configure(text=plan[0], text_color=plan[1])
        else:
            sub.configure(text=self.sub_adv.get(key, " "), text_color="gray")

    def _reset_chart(self):
        self.plotted: list[Interval] = []
        if not hasattr(self, "ax"):
            self.ax = self.fig.add_subplot(111)
        self._redraw_chart()

    def _redraw_chart(self):
        try:
            cfg = self.result.config if self.result else self._config()
            duration, factor = cfg.duration, cfg.wire_factor()
        except Exception:
            duration, factor = 15, 1.0
        cap = self.poller.capture if self.poller else None
        draw_wan_chart(self.ax, self.plotted, cap, self.t0 if self.running or self.result else None,
                       duration, fg=self.fg, bg=self.bg, factor=factor)
        self.fig.tight_layout()
        if hasattr(self, "canvas"):
            self.canvas.draw_idle()

    def _plot_interval(self, iv: Interval):
        self.plotted.append(iv)
        self._redraw_chart()

    # ------------------------------------------------------------ running

    def _start(self):
        if self.running:
            return
        if self.lab_error:
            messagebox.showerror(APP_TITLE, self.lab_error)
            return
        try:
            cfg = self._config()
            cfg.validate()
        except ValueError as e:
            messagebox.showerror(APP_TITLE, f"Please check the form:\n\n{e}")
            return
        if cfg.total_mbps() >= HIGH_RATE_MBPS and not messagebox.askyesno(
                APP_TITLE, f"This test sends {cfg.total_mbps():g} Mbps in total.\n\n"
                           "Tests of 2 Gbps or more can cause performance issues. "
                           "Run it now (ideally out of hours)?"):
            return
        # Download is always measured on the school firewall's WAN port.
        if not self.fw or not self.fw_wan:
            messagebox.showerror(APP_TITLE, "Pick the school and connect to its firewall first.")
            return
        try:
            interval = float(self.vars["fw_interval"].get() or 2)
        except ValueError:
            messagebox.showerror(APP_TITLE, "Firewall sample interval must be a number of seconds.")
            return
        self.run_id += 1
        rid = self.run_id
        school = self.school_by_label.get(self.vars["school_name"].get().strip())
        if school and cfg.plan_down and cfg.plan_up:
            save_plan(school.hostname, cfg.plan_down, cfg.plan_up)
        typed = self.vars["report_name"].get().strip()
        if school and typed:
            save_report_name(school.hostname, typed)   # pre-fill it next time this school is picked
        self.saved = None
        self.verdict_label.grid_remove()
        poller = FirewallPoller(self.fw, self.fw_wan, interval,
                                on_sample=lambda s: self.events.put(("fw_sample", s, rid)),
                                max_seconds=cfg.duration + 180)
        cancel = threading.Event()
        self.cancel = cancel
        self.cfg = cfg
        self.deadline = time.monotonic() + cfg.duration + BACKSTOP_SECONDS
        self.stop_deadline = None
        self.running = True
        self.result = None
        self.pending = None
        self.poller = poller
        self.t0 = time.monotonic()   # provisional; replaced by the real iperf start time
        self.run_btn.configure(text=STOP_TEXT, fg_color="black", hover_color="gray25")
        self.pdf_btn.configure(state="disabled")
        self.tech_btn.configure(state="disabled")
        self.log.delete("1.0", "end")
        self.sub_adv.clear()
        self.sub_plan.clear()
        for key, (val, _sub) in self.cards.items():
            val.configure(text="—")
            self._refresh_card(key)
        self._reset_chart()
        self.check_names = [c.format(port=cfg.port) for c in CHECKS]
        self.check_states = ["waiting"] * len(self.check_names)
        self._show_checks()

        def on_check(i, state):
            self.events.put(("check", (i, state), rid))

        def worker():
            try:
                checks = run_checks(cfg, self.fw, self.fw_wan, on_progress=on_check, cancel=cancel)
                if not checks.ok:
                    res = TestResult(cfg, cfg.build_command(), datetime.now(), stopped=checks.stopped,
                                     error=None if checks.stopped else checks.message)
                    res.raw.append("Test stopped." if checks.stopped else
                                   f"✗ {checks.failed_check}: {checks.message}")
                    self.events.put(("line", res.raw[-1], rid))
                    self.events.put(("done", res, rid))
                    return
                self.events.put(("checks_passed", None, rid))
                if poller:
                    poller.start()   # first reading now = baseline before any test traffic
                res = run_test(cfg, on_line=lambda l: self.events.put(("line", l, rid)),
                               on_event=lambda ev: self.events.put(("event", ev, rid)),
                               on_start=lambda m: self.events.put(("iperf_start", m, rid)),
                               cancel=cancel)
            except BaseException as e:   # run_test shouldn't raise, but the window must always hear back
                traceback.print_exc()
                res = self._failed_result(cfg, f"Unexpected error ({type(e).__name__}: {e}).")
            self.events.put(("done", res, rid))

        self.worker = threading.Thread(target=worker, daemon=True)
        self.worker.start()

    CHECK_MARKS = {"waiting": "·", "running": "…", "ok": "✓", "skipped": "–"}

    def _show_checks(self):
        parts = [f"{name} {self.CHECK_MARKS.get(st, '')}" for name, st in zip(self.check_names, self.check_states)]
        self.status.configure(text="Checking before the test:  " + "   ".join(parts),
                              text_color=NORMAL)

    def _run_or_stop(self):
        if self.running:
            self._stop()
        else:
            self._start()

    def _stop(self):
        """Stop button: ask the test to stop; finish anyway if it doesn't within a few seconds."""
        if not self.running or self.pending is not None or self.stop_deadline is not None:
            return
        if self.cancel:
            self.cancel.set()
        if self.poller:
            self.poller.stop()
        self.stop_deadline = time.monotonic() + STOP_GRACE_SECONDS
        self.run_btn.configure(text="Stopping…")
        self.status.configure(text="Stopping the test…", text_color=NORMAL)

    def _failed_result(self, cfg: TestConfig, error: str | None, stopped: bool = False) -> TestResult:
        """A result for a test that ended without the worker reporting back."""
        res = TestResult(config=cfg, command=cfg.build_command(), started=datetime.now(),
                         error=error, stopped=stopped)
        res.intervals = list(self.plotted)
        res.iperf_start_mono = self.t0
        return res

    def _abort(self, res: TestResult):
        """End the running test with this result: take the last firewall reading, then finish."""
        if self.cancel:
            self.cancel.set()
        self.pending = res
        if self.poller:
            self.poller.stop()

    def _check_running(self):
        """Backstops so the window never stays on a test that has stopped reporting."""
        if not self.running or self.pending is not None:
            return
        now = time.monotonic()
        if self.stop_deadline is not None and now > self.stop_deadline:
            self._abort(self._failed_result(self.cfg, None, stopped=True))
        elif self.deadline is not None and now > self.deadline:
            self._abort(self._failed_result(
                self.cfg, f"No result from the lab server after {self.cfg.duration + BACKSTOP_SECONDS} s, "
                          "so the test was stopped. Check the VPN and the school's reflection rules."))
        elif self.worker is not None and not self.worker.is_alive() and self.events.empty():
            self._abort(self._failed_result(self.cfg, "The test ended without reporting a result. "
                                                      "Try running it again."))

    def _poll_events(self):
        try:
            self._handle_events()
        except Exception:
            traceback.print_exc()   # goes to last_error.log; keep the window responsive
        finally:
            self.after(100, self._poll_events)

    def _handle_events(self):
        try:
            while True:
                kind, payload, rid = self.events.get_nowait()
                if rid is not None and rid != self.run_id:
                    continue        # left over from a test that was already stopped
                if kind == "line":
                    self.log.insert("end", payload + "\n")
                    self.log.see("end")
                elif kind == "event" and isinstance(payload, Interval):
                    self._plot_interval(payload)
                    if self.running and self.pending is None:
                        self.cards["loop"][0].configure(text=f"{payload.mbps:.1f} Mbps")
                        self._set_sub("loop", f"{'sending' if payload.kind == 'sent' else 'receiving'}"
                                              f" · live · {payload.end:.0f} s")
                elif kind == "fw_sample" and isinstance(payload, FwSample):
                    self._redraw_chart()
                    if self.running and self.pending is None:
                        self.cards["fw_in"][0].configure(text=f"{payload.in_mbps:.1f} Mbps")
                        self._set_sub("fw_in", "live · arriving at firewall")
                        self.cards["fw_out"][0].configure(text=f"≤ {payload.out_mbps:.1f} Mbps")
                        self._set_sub("fw_out", "live · firewall sending (delivered figure at the end)")
                elif kind == "check":
                    i, state = payload
                    self.check_states[i] = state
                    if self.stop_deadline is None:
                        self._show_checks()
                    if state in ("ok", "skipped"):
                        note = " (skipped: the lab server can't run this check)" if state == "skipped" else ""
                        self.log.insert("end", f"✓ {self.check_names[i]}{note}\n")
                elif kind == "checks_passed":
                    if self.stop_deadline is None:
                        self.status.configure(
                            text=f"Checks passed. Testing {self.cfg.school_name or self.cfg.target} "
                                 f"for {self.cfg.duration} s …", text_color=NORMAL)
                elif kind == "iperf_start":
                    self.t0 = payload
                    self._redraw_chart()
                elif kind == "update":
                    self._show_update(payload)
                elif kind == "fw_connected":
                    self._fw_connected(*payload)
                elif kind == "fw_connect_error":
                    self.fw_connect_btn.configure(state="normal", text="Connect")
                    self.fw_status.configure(text=payload, text_color=ATTENTION)
                elif kind == "done":
                    if not self.running or self.pending is not None:
                        continue    # the test was already ended by Stop or a backstop
                    # iperf finished: take one last firewall reading, then finish.
                    self.pending = payload
                    if self.poller:
                        self.poller.stop()
                        if not payload.stopped:
                            self.status.configure(text="iperf finished – taking the final firewall reading…")
        except queue.Empty:
            pass
        self._check_running()
        if self.pending is not None and (self.poller is None or not self.poller.is_alive()):
            res, self.pending = self.pending, None
            self._finish(res)

    def _finish(self, res: TestResult):
        self.running = False
        self.result = res
        self.cancel = self.worker = self.deadline = self.stop_deadline = None
        self.run_btn.configure(text=RUN_TEXT, fg_color=self.run_btn_colors[0],
                               hover_color=self.run_btn_colors[1])
        if self.poller:
            res.firewall = self.poller.capture
        if res.iperf_start_mono is None:
            res.iperf_start_mono = self.t0
        self._redraw_chart()
        target = res.config.total_mbps()
        losses, jitters, retrans = [], [], []
        sums = res.receiver_summaries()
        if sums:
            val = self.cards["loop"][0]
            if len(sums) == 1:
                val.configure(text=f"{sums[0].mbps:.1f} Mbps")
                self._set_sub("loop", f"{sums[0].mbps / target * 100:.0f}% of {target:g} Mbps requested"
                              if target > 0 else "average")
            else:
                val.configure(text=" / ".join(f"{s.mbps:.0f}" for s in sums) + " Mbps")
                self._set_sub("loop", " / ".join(s.series for s in sums))
        for s in sums:
            if s.loss_pct is not None:
                losses.append(f"{s.series[0]}: {s.loss_pct:g}%")
            if s.jitter_ms is not None:
                jitters.append(f"{s.jitter_ms:.2f} ms")
        for s in res.summaries:
            if s.retransmits is not None:
                retrans.append(f"{s.retransmits} retr")
        if losses:
            self.cards["loss"][0].configure(text=losses[0].split(": ")[1] if len(losses) == 1 else " / ".join(losses))
            self._set_sub("loss", "lost datagrams")
        if jitters or retrans:
            self.cards["jitter"][0].configure(text=" / ".join(jitters or retrans))
            self._set_sub("jitter", "UDP jitter" if jitters else "TCP retransmits")

        if res.stopped:
            self.status.configure(text="Test stopped. Nothing was saved.", text_color=NORMAL)
            return
        fw_note = self._finish_firewall(res)
        verdict = None if res.error else make_verdict(res, *client_speeds(res))
        if verdict:
            tint, _accent = brand.VERDICT[verdict.level]
            self.verdict_label.configure(text=verdict.text, fg_color=tint, text_color="black")
            self.verdict_label.grid()
            # Simple mode shows "% of plan" under the two figures.
            for key, pct, plan in (("fw_in", verdict.down_pct, res.config.plan_down),
                                   ("fw_out", verdict.up_pct, res.config.plan_up)):
                if pct is not None and plan:
                    self.sub_plan[key] = (f"{pct * 100:.0f}% of {plan:,g} Mbps plan",
                                          GOOD if pct >= MEETS else ATTENTION)
                    self._refresh_card(key)
        if res.error:
            self.status.configure(text=f"⚠ {res.error}", text_color=ATTENTION)
            messagebox.showerror(APP_TITLE, res.error)
        elif self._simple() and (fw_note is None or not fw_note[0].startswith("⚠")):
            # The verdict says it all; the packet-loss detail is in Advanced and the technical report.
            self.status.configure(text="Test complete.", text_color=NORMAL)
        elif fw_note:
            self.status.configure(text=fw_note[0], text_color=fw_note[1])
        else:
            self.status.configure(text="Test complete.", text_color=NORMAL)
            no_detail = [s for s in {i.series for i in res.intervals}
                         if sum(1 for i in res.intervals if i.series == s and i.kind == "received") <= 1]
            if no_detail and res.config.direction != "reverse":
                self.status.configure(
                    text="Test complete. VM-A only reported an average, so the received line is flat. "
                         "Use Reverse (-R) for per-second received figures.",
                    text_color=ATTENTION)
        self._autosave(res)

    def _autosave(self, res: TestResult):
        """Save both PDFs and a history.csv row for every test that produced results."""
        if not has_data(res):
            self.saved_note.configure(text="Nothing was measured, so nothing was saved.", text_color="gray")
            return
        self.saved_note.configure(text="Saving…", text_color="gray")
        self.update_idletasks()
        try:
            self.saved = save_test(res, self.mode.get())
        except Exception as e:      # e.g. Documents not writable; the result on screen is still there
            traceback.print_exc()
            self.saved = None
            self.saved_note.configure(text=f"⚠ Couldn't save this test: {e}", text_color=ATTENTION)
            return
        where = Path(self.saved.folder)
        try:
            where = where.relative_to(Path.home())
        except ValueError:
            pass
        self.saved_note.configure(text=f"Saved automatically to {where}", text_color="gray")
        self.pdf_btn.configure(state="normal")
        self.tech_btn.configure(state="normal")

    def _finish_firewall(self, res: TestResult):
        """Fill the firewall cards. Returns (status text, colour) or None."""
        cap = res.firewall
        if not cap:
            return None
        t0, duration = res.iperf_start_mono, res.config.duration
        ws = window_stats(cap, t0, duration) if t0 is not None else None
        link = cap.interface.speed_mbps
        if ws:
            # Download: what actually arrived at the firewall.
            peak = (f"peak ≈ link speed (sample timing artefact)" if ws.in_peak_artefact
                    else f"peak {ws.in_peak:.0f} Mbps" + (f" ({ws.in_peak / link * 100:.0f}% of link)" if link else ""))
            self.cards["fw_in"][0].configure(text=f"{ws.in_avg:.1f} Mbps")
            self._set_sub("fw_in", f"arrived at firewall · {peak}")
            # Upload: the firewall's WAN out is only what it pushed onto its port; the ISP drops anything
            # above the upload limit after that. What got through is what reached the lab (iperf).
            # iperf only counts payload; convert to the on-the-wire rate so it matches the firewall figures.
            delivered = res.delivered_wire_mbps()
            if delivered is not None:
                share = f" · {min(delivered / ws.out_avg, 1) * 100:.0f}% got through" if ws.out_avg > 0 else ""
                self.cards["fw_out"][0].configure(text=f"{delivered:.1f} Mbps")
                self._set_sub("fw_out", f"on the wire · firewall sent {ws.out_avg:.0f} Mbps{share}")
            else:
                self.cards["fw_out"][0].configure(text=f"≤ {ws.out_avg:.1f} Mbps")
                self._set_sub("fw_out", "firewall sent (iperf gave no received figure)")
        if cap.error:
            return f"⚠ {cap.error}", ATTENTION
        totals = res.udp_totals()
        pw = window_packets(cap, t0, duration) if t0 is not None else None
        if totals and pw and totals[0] > 0:
            lb = loss_breakdown(totals[0], totals[1], pw)
            text = f"Test complete. {lb.verdict}"
            if lb.background_note:
                text += " (School traffic was also flowing, so firewall counts are approximate.)"
            return text, (ATTENTION if "Most loss" in lb.verdict else NORMAL)
        if not ws:
            return "Test complete, but no firewall samples fell inside the test window.", ATTENTION
        return None

    def _show_update(self, found):
        if not found:
            return
        version, url = found
        self.update_link.configure(text=f"Version {version} is available – download")
        self.update_link.bind("<Button-1>", lambda _e: webbrowser.open(url))
        self.update_link.grid()

    def _open_report(self, technical: bool = False):
        path = self.saved and (self.saved.technical if technical else self.saved.report)
        if not path or not path.exists():
            messagebox.showinfo(APP_TITLE, "That report isn't there any more. Use Show saved tests to find it.")
            return
        open_path(path)

    def _show_saved(self):
        """Open the folder of the last test's school, or the folder with all schools."""
        folder = self.saved.folder if self.saved else reports_root()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP_TITLE, f"Couldn't open {folder}:\n{e}")
            return
        open_path(folder)


if __name__ == "__main__":
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    App().mainloop()
