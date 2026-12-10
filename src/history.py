"""Save every finished test: both PDF reports and a row in the school's history.csv.

Files go to  Documents/N4L iPerf Tool Reports/<School>/ :
    2026-12-11 1030 Example High School - N4L iPerf test results.pdf
    2026-12-11 1030 Example High School - technical report.pdf
    history.csv   (one row per test, newest last; opens in Excel)
"""

from __future__ import annotations

import csv
import getpass
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from iperf_runner import TestResult
from version import __version__
from report import build_pdf, build_technical_pdf, client_speeds

REPORTS_FOLDER = "N4L iPerf Tool Reports"
HISTORY_FILE = "history.csv"
COLUMNS = ["Date", "Time", "School", "Firewall", "School WAN IP", "Plan download (Mbps)", "Plan upload (Mbps)",
           "Download (Mbps)", "Upload (Mbps)", "Download % of plan", "Upload % of plan", "Verdict", "Mode",
           "Run by", "Tool version", "Error", "Report", "Technical report"]


@dataclass
class Saved:
    folder: Path
    report: Path | None          # client PDF (None if there was nothing to report)
    technical: Path | None


def documents_dir() -> Path:
    """The user's Documents folder (on Windows this follows OneDrive redirection)."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            from uuid import UUID

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                            ("Data4", ctypes.c_ubyte * 8)]

            u = UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}")   # FOLDERID_Documents
            guid = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0:
                path = Path(out.value)
                ctypes.windll.ole32.CoTaskMemFree(out)
                return path
        except Exception:
            pass
    return Path.home() / "Documents"


def reports_root() -> Path:
    return documents_dir() / REPORTS_FOLDER


def _safe(name: str) -> str:
    """A name that's valid as a file or folder name on Windows and Mac."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .") or "School"


def school_folder(result: TestResult) -> Path:
    cfg = result.config
    fw = result.firewall.hostname if result.firewall else ""
    return reports_root() / _safe(cfg.school_name or fw or cfg.target)


def _unique(path: Path) -> Path:
    n = 2
    candidate = path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


def has_data(result: TestResult) -> bool:
    return bool(result.intervals or result.summaries or (result.firewall and result.firewall.samples))


def save_test(result: TestResult, mode: str) -> Saved:
    """Write the PDFs (when there's data) and add a history row. Raises OSError if the folder can't be written."""
    folder = school_folder(result)
    folder.mkdir(parents=True, exist_ok=True)
    cfg = result.config
    stamp = f"{result.started:%Y-%m-%d %H%M}"
    name = _safe(cfg.school_name or (result.firewall.hostname if result.firewall else "") or cfg.target)
    report = technical = None
    if has_data(result):
        report = _unique(folder / f"{stamp} {name} - N4L iPerf test results.pdf")
        build_pdf(result, report)
        technical = _unique(folder / f"{stamp} {name} - technical report.pdf")
        build_technical_pdf(result, technical)
    _append_history(folder / HISTORY_FILE, result, mode, report, technical)
    return Saved(folder, report, technical)


def _append_history(path: Path, result: TestResult, mode: str, report: Path | None, technical: Path | None):
    from verdict import make_verdict
    cfg = result.config
    down, up = client_speeds(result)
    verdict = None if result.error else make_verdict(result, down, up)
    num = lambda v: "" if v is None else f"{v:.1f}"  # noqa: E731
    pct = lambda v, plan: f"{v / plan * 100:.0f}%" if v is not None and plan else ""  # noqa: E731
    row = {
        "Date": f"{result.started:%Y-%m-%d}",
        "Time": f"{result.started:%H:%M}",
        "School": cfg.school_name,
        "Firewall": result.firewall.hostname if result.firewall else "",
        "School WAN IP": cfg.target,
        "Plan download (Mbps)": f"{cfg.plan_down:g}" if cfg.plan_down else "",
        "Plan upload (Mbps)": f"{cfg.plan_up:g}" if cfg.plan_up else "",
        "Download (Mbps)": num(down),
        "Upload (Mbps)": num(up),
        "Download % of plan": pct(down, cfg.plan_down),
        "Upload % of plan": pct(up, cfg.plan_up),
        "Verdict": verdict.headline if verdict else "",
        "Mode": mode,
        "Run by": _who(),
        "Tool version": __version__,
        "Error": result.error or "",
        "Report": report.name if report else "",
        "Technical report": technical.name if technical else "",
    }
    new = not path.exists()
    # utf-8-sig so Excel shows the dashes and accents properly.
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        if new:
            w.writeheader()
        w.writerow(row)


def _who() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return ""


def open_path(path: Path) -> None:
    """Open a file or folder with the system's default app (Preview/Acrobat, Finder/Explorer)."""
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])
