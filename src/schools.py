"""School list: firewall hostname + management IP (and the school's name, if the file has one).

The app looks for schools.csv (or .tsv / .txt / .xlsx) in src/data/ (and, for older copies, in the
main iPerf Tool folder). Columns are found by their headings, so the order doesn't matter:

    hostname    - a heading containing "host" or "device"        e.g. n4l-exampleschl-123-4567-fw1
    mgmt IP     - a heading containing "ip" / "mgmt" / "management"  e.g. 10.20.30.40
    school name - (optional) a heading containing "school" or "name" (but not "host")
    model       - (optional) a heading containing "model"

Names typed into "Name on report" are remembered per hostname in school_names.json, kept in the
user's own settings folder (not in the shared tool folder):
    Mac:      ~/Library/Application Support/iPerf Tool/school_names.json
    Windows:  %APPDATA%\\iPerf Tool\\school_names.json
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent    # .../iPerf Tool/src
DATA_DIR = CODE_DIR / "data"                   # .../iPerf Tool/src/data  (school list)
TOOL_DIR = CODE_DIR.parent                     # .../iPerf Tool  (older copies kept the list here)
CANDIDATES = ("schools.csv", "schools.tsv", "schools.txt", "schools.xlsx")


def _settings_dir() -> Path:
    # Still "iPerf Tool" (the name before "N4L iPerf Tool"), so saved names and plan speeds carry over.
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "iPerf Tool"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "iPerf Tool"
    return Path.home() / ".config" / "iperf-tool"


@dataclass
class School:
    hostname: str
    mgmt_ip: str
    name: str = ""
    model: str = ""

    @property
    def display(self) -> str:
        # The IP keeps entries unique: a few hostnames appear twice with different management IPs.
        base = f"{self.name} ({self.hostname})" if self.name else self.hostname
        return f"{base} · {self.mgmt_ip}"

    @property
    def report_name(self) -> str:
        return self.name or self.hostname


def find_school_file() -> Path | None:
    return next((d / n for d in (DATA_DIR, TOOL_DIR) for n in CANDIDATES if (d / n).exists()), None)


def _rows(path: Path) -> list[list[str]]:
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook   # only needed for Excel files
        ws = load_workbook(path, read_only=True, data_only=True).active
        return [["" if c is None else str(c).strip() for c in row] for row in ws.iter_rows(values_only=True)]
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in row] for row in csv.reader(text.splitlines(), dialect)]


def _col(headers: list[str], *words: str, exclude: tuple[str, ...] = ()) -> int | None:
    for i, h in enumerate(headers):
        h = h.lower()
        if any(w in h for w in words) and not any(x in h for x in exclude):
            return i
    return None


IP_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def load_schools(path: Path | None = None) -> list[School]:
    path = path or find_school_file()
    if not path:
        return []
    rows = [r for r in _rows(path) if any(r)]
    if not rows:
        return []
    headers = rows[0]
    host_i = _col(headers, "host", "device")
    ip_i = _col(headers, "mgmt", "management", "ip", exclude=("wan",))
    name_i = _col(headers, "school", "name", exclude=("host",))
    model_i = _col(headers, "model")
    if host_i is None or ip_i is None:
        # No usable headings: assume the first column holding an IP is the mgmt IP, the one before it the hostname.
        first = rows[0]
        ip_i = next((i for i, c in enumerate(first) if IP_RE.match(c)), None)
        if ip_i is None:
            raise ValueError(f"{path.name}: couldn't find hostname and management IP columns.")
        host_i, name_i, model_i, data = (ip_i - 1 if ip_i > 0 else ip_i + 1), None, None, rows
    else:
        data = rows[1:]
    out = []
    for r in data:
        get = lambda i: r[i].strip() if i is not None and i < len(r) else ""  # noqa: E731
        host, ip = get(host_i), get(ip_i)
        if host and IP_RE.match(ip):
            out.append(School(hostname=host, mgmt_ip=ip, name=get(name_i), model=get(model_i)))
    return sorted(out, key=lambda s: s.display.lower())


NAMES_FILE = _settings_dir() / "school_names.json"
_OLD_NAMES_FILES = (TOOL_DIR / "school_names.json", CODE_DIR / "school_names.json")


def _migrate_old_names() -> None:
    """Move a school_names.json left in the tool folder by an older version into the settings folder."""
    if NAMES_FILE.exists():
        return
    old = next((f for f in _OLD_NAMES_FILES if f.exists()), None)
    if old:
        try:
            NAMES_FILE.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old), NAMES_FILE)
        except OSError:
            pass


def load_report_names() -> dict[str, str]:
    _migrate_old_names()
    try:
        return json.loads(NAMES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_report_name(hostname: str, name: str) -> None:
    names = load_report_names()
    if names.get(hostname) == name:
        return
    names[hostname] = name
    try:
        NAMES_FILE.parent.mkdir(parents=True, exist_ok=True)
        NAMES_FILE.write_text(json.dumps(names, indent=1, sort_keys=True), encoding="utf-8")
    except OSError:
        pass   # remembering names is a convenience; never block saving the report


# ---------------------------------------------------------------- plan speeds and app settings
# Also kept in the user's settings folder: school_plans.json ({hostname: {"down": Mbps, "up": Mbps}})
# and settings.json (e.g. whether the app opens in Simple or Advanced mode).

PLANS_FILE = NAMES_FILE.parent / "school_plans.json"
SETTINGS_FILE = NAMES_FILE.parent / "settings.json"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    except OSError:
        pass   # remembering things is a convenience; never block a test


def load_plan(hostname: str) -> tuple[float, float] | None:
    """The school's plan speed (download, upload) in Mbps, if one was saved."""
    plan = _read_json(PLANS_FILE).get(hostname)
    try:
        return float(plan["down"]), float(plan["up"])
    except (TypeError, KeyError, ValueError):
        return None


def save_plan(hostname: str, down: float, up: float) -> None:
    plans = _read_json(PLANS_FILE)
    if plans.get(hostname) == {"down": down, "up": up}:
        return
    plans[hostname] = {"down": down, "up": up}
    _write_json(PLANS_FILE, plans)


def load_setting(key: str, default=None):
    return _read_json(SETTINGS_FILE).get(key, default)


def save_setting(key: str, value) -> None:
    settings = _read_json(SETTINGS_FILE)
    settings[key] = value
    _write_json(SETTINGS_FILE, settings)


# ---------------------------------------------------------------- lab connection settings

LAB_FILE = DATA_DIR / "lab.json"


@dataclass
class LabSettings:
    """Where the lab's iperf client (VM-B) is reached over SSH. Kept in src/data/lab.json, not in git."""
    ssh_host: str
    ssh_port: int = 22
    ssh_user: str = ""


def load_lab_settings() -> LabSettings:
    """Read src/data/lab.json. Raises ValueError with a plain explanation if it's missing or wrong."""
    if not LAB_FILE.exists():
        raise ValueError("Lab settings are missing. Copy src/data/lab.example.json to src/data/lab.json "
                         "and fill in the iperf server's address, SSH port and username.")
    try:
        data = json.loads(LAB_FILE.read_text(encoding="utf-8"))
        return LabSettings(ssh_host=str(data["ssh_host"]).strip(), ssh_port=int(data.get("ssh_port", 22)),
                           ssh_user=str(data.get("ssh_user", "")).strip())
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"src/data/lab.json couldn't be read ({e}).")
