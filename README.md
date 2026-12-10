# iPerf Tool

A desktop app for testing a school's internet connection. It runs an iperf3 test from the N4L lab through the school's Palo Alto firewall. At the same time it reads the firewall's internet-port counters, then shows the school's download and upload speed live and saves a PDF report.

How it works, step by step: [docs/how-it-works.md](docs/how-it-works.md)

## What's in the folder

```
iPerf Tool/
├── Start iPerf Tool.command          Double-click to start (Mac)
├── Start iPerf Tool (Windows).bat    Double-click to start (Windows)
├── README.md
├── docs/                             How it works (guide + diagram)
└── src/                              The program itself (no need to open)
    └── data/schools.csv              School firewall list (not in git, see below)
```

## Starting the app

- **Mac:** double-click `Start iPerf Tool.command`. The first time, macOS may block it. If so, right-click it, choose **Open**, then **Open** again.
- **Windows:** double-click `Start iPerf Tool (Windows).bat`. It needs Python 3 from python.org; tick **Add python.exe to PATH** when installing.

The first run installs everything it needs (about a minute). After that it opens straight away.

## Testing a school

1. Connect the N4L VPN.
2. Turn on the test (reflection) rules on the school's Palo Alto.
3. Enter the firewall API username and password, then pick the school from **Select school** (type part of the name to search). The app connects to the firewall, finds the port in zone INTERNET and fills in the school's WAN IP.
4. Type the school's proper name in **Name on report** (remembered for next time).
5. Type the iperf server (SSH) password.
6. Choose UDP or TCP, the duration, the speed per stream and the number of streams. The blue box shows the total.
7. Click **Run test**. The app first checks that the firewall answers, the lab login works and the school answers on port 5201 (the reflection rules). If a check fails, it says what to fix and doesn't run the test. Then download and upload update live. **Stop test** ends a test early.
8. Click **Save report to PDF** for the school, or **Save technical report** for N4L / the ISP.
9. Turn the school's test rules off again.

Passwords are only kept while the app is open and are never saved.

## School list

`src/data/schools.csv` is the "IP Range Discovery" export (Management IP, hostname, model, sw_version). To update it, replace the file with a newer export under the same name. Any CSV/TSV/Excel file with a hostname column and a management IP column works.

The list is deliberately kept out of git: it holds 2,500+ firewall management IPs. Share it only through N4L channels; colleagues put it in `src/data/`.

## Lab settings

`src/data/lab.json` holds the iperf server's address, SSH port and username. It is also kept out of git. To set it up, copy `src/data/lab.example.json` to `src/data/lab.json` and fill in the real values (get them from the team).

The names typed into **Name on report** are saved per person, outside the tool folder:

- Mac: `~/Library/Application Support/iPerf Tool/school_names.json`
- Windows: `%APPDATA%\iPerf Tool\school_names.json`

## Fixed settings

- **iperf server:** address, SSH port and username come from `src/data/lab.json` (only the password is asked).
- **iperf3:** port 5201, 1400-byte UDP packets, 1-second reports, Reverse mode (VM-A sends, VM-B receives). Forward mode measures the same loop through the school, but Reverse gives live per-second results.
- **Firewall:** the port in zone INTERNET is used as the WAN. Its counters are read every 2 s by default ("Sample every").

## For developers

The code is in `src/`:

| File | What it does |
|---|---|
| `iperf_gui.py` | The app window (start here) |
| `iperf_runner.py` | SSH connection, builds the iperf3 command, parses its output |
| `firewall_monitor.py` | Reads the firewall's interface counters over the PAN-OS API (adapted from a colleague's `panos_wan_bandwidth_monitor.py`) |
| `report.py` | Chart and PDF reports |
| `schools.py` | Loads the school list and remembered report names |
| `preflight.py` | The checks run before each test |

Run it without the launcher:

```bash
python3 -m venv ~/.venvs/iperf-tool
```

```bash
~/.venvs/iperf-tool/bin/pip install -r src/requirements.txt
```

```bash
~/.venvs/iperf-tool/bin/python src/iperf_gui.py
```
