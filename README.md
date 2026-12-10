# N4L iPerf Tool

A desktop app for testing a school's internet connection. It runs an iperf3 test from the N4L lab through the school's Palo Alto firewall. At the same time it reads the firewall's internet-port counters, then shows the school's download and upload speed live and saves a PDF report.

How it works, step by step: [docs/how-it-works.md](docs/how-it-works.md)

## What's in the folder

```
iPerf Tool/
├── Start N4L iPerf Tool.command          Double-click to start (Mac)
├── Start N4L iPerf Tool (Windows).bat    Double-click to start (Windows)
├── README.md
├── docs/                             How it works (guide + diagram)
└── src/                              The program itself (no need to open)
    └── data/schools.csv              School firewall list (not in git, see below)
```

## Starting the app

- **Mac:** double-click `Start N4L iPerf Tool.command`. The first time, macOS may block it. If so, right-click it, choose **Open**, then **Open** again.
- **Windows:** double-click `Start N4L iPerf Tool (Windows).bat`. It needs Python 3 from python.org; tick **Add python.exe to PATH** when installing.

The first run installs everything it needs (about a minute). After that it opens straight away.

## Testing a school

1. Connect the N4L VPN.
2. Turn on the test (reflection) rules on the school's Palo Alto.
3. Pick the school from **School** (type part of the name to search). Type the **Firewall API password** and click **Connect**. The app connects to the firewall, finds the port in zone INTERNET and fills in the school's WAN IP. The first time, set the **API username** under **Advanced**; it's remembered after that.
4. Type the school's proper name in **Name on report**, and its **plan speed** (download / upload in Mbps). Both are remembered for next time.
5. Type the **Lab server password**.
6. Click **Run test**. The app first checks that the firewall answers, the lab login works and the school answers on port 5201 (the reflection rules). If a check fails, it says what to fix and doesn't run the test. Then download and upload update live on the chart. **Stop test** ends a test early.
7. When it finishes, the box at the top says whether the school gets its plan speed: ✅ 80% of plan or more, ⚠ 60–80%, ❌ under 60%, and where traffic was lost if it's clear.
8. The test is saved automatically (see below). **Open report** opens the school's PDF, with the verdict on it. **Show saved tests** opens the school's folder.
9. Turn the school's test rules off again.

**Simple and Advanced.** The app opens in **Simple** mode: it runs UDP at 105% of the download plan, as 8 streams for 15 seconds. Sending a little more than the plan means the ISP's speed limit, not the test, is what caps the result. **Advanced** shows the full iperf3 options (protocol, duration, speed per stream, streams), the WAN and management IPs, the extra result cards, the raw output and **Open technical report**. In Advanced, the plan speed is optional; without it there's no verdict. The app remembers which mode you used last.

Passwords are only kept while the app is open and are never saved.

**Saved tests.** Every test that measured something is saved to `Documents/N4L iPerf Tool Reports/<school>/`: the client PDF, the technical PDF and a row in that school's `history.csv` (date, plan, download, upload, % of plan, verdict, mode and who ran it). `history.csv` opens in Excel. Stopped tests, and tests that failed their checks, aren't saved.

## School list

`src/data/schools.csv` is the "IP Range Discovery" export (Management IP, hostname, model, sw_version). To update it, replace the file with a newer export under the same name. Any CSV/TSV/Excel file with a hostname column and a management IP column works.

The list is deliberately kept out of git: it holds 2,500+ firewall management IPs. Share it only through N4L channels; colleagues put it in `src/data/`.

## Lab settings

`src/data/lab.json` holds the iperf server's address, SSH port and username. It is also kept out of git. To set it up, copy `src/data/lab.example.json` to `src/data/lab.json` and fill in the real values (get them from the team).

The names typed into **Name on report** are saved per person, outside the tool folder:

- Mac: `~/Library/Application Support/iPerf Tool/school_names.json`
- Windows: `%APPDATA%\iPerf Tool\school_names.json`

Plan speeds (`school_plans.json`), the Simple/Advanced choice and the API username (`settings.json`) are kept in the same folder.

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
| `verdict.py` | Simple-mode test settings and the verdict against the plan |
| `history.py` | Saves every test: both PDFs and a row in the school's `history.csv` |
| `brand.py` | N4L colours, fonts and logo for the app and the PDFs (logo files in `assets/`) |
| `version.py` | The version number, and the check for a newer release |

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

## Versions and updates

The version is shown next to the app's name, in the PDF footer and in `history.csv`. When the app starts, it asks GitHub (once, in the background) whether there's a newer release. If there is, a **Version x.y.z is available – download** link appears at the top. The app never updates itself: download the new version and replace the folder, keeping `src/data/`.

To release a new version:

1. Change `__version__` in `src/version.py` (e.g. `1.1.0`) and commit.
2. Push, then create a GitHub Release with the tag `v1.1.0` and a short note of what changed:

```bash
gh release create v1.1.0 --title "1.1.0" --notes "What changed"
```
