"""School list: firewall hostname + management IP (and the school's name, if the file has one).

The app looks for schools.csv (or .tsv / .txt / .xlsx) in the main iPerf Tool folder, one level
above the app/ folder that holds the code (and, failing that, inside app/). Columns are
found by their headings, so the order doesn't matter:

    hostname    - a heading containing "host" or "device"        e.g. n4l-exampleschl-123-4567-fw1
    mgmt IP     - a heading containing "ip" / "mgmt" / "management"  e.g. 10.20.30.40
    school name - (optional) a heading containing "school" or "name" (but not "host")
    model       - (optional) a heading containing "model"

Names typed into "Name on report" are remembered per hostname in school_names.json.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent   # .../iPerf Tool/app
DATA_DIR = CODE_DIR.parent                     # .../iPerf Tool  (school list + saved names live here)
CANDIDATES = ("schools.csv", "schools.tsv", "schools.txt", "schools.xlsx")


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
    return next((d / n for d in (DATA_DIR, CODE_DIR) for n in CANDIDATES if (d / n).exists()), None)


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


NAMES_FILE = DATA_DIR / "school_names.json"


def load_report_names() -> dict[str, str]:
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
        NAMES_FILE.write_text(json.dumps(names, indent=1, sort_keys=True), encoding="utf-8")
    except OSError:
        pass   # remembering names is a convenience; never block saving the report
