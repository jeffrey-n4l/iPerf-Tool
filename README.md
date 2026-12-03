# School Bandwidth Tester

A desktop GUI that logs in to the iperf SSH server (198.51.100.10, port 2222), runs `iperf3` against a school's public IP, and at the same time reads the school Palo Alto's WAN interface counters. It shows the results live and saves a PDF report for each school.

## Files

| File | What it does |
|---|---|
| `iperf_gui.py` | The app window. Run this one. |
| `iperf_runner.py` | SSH connection, builds the iperf3 command, parses the output |
| `firewall_monitor.py` | Reads the school firewall's WAN counters over the PAN-OS API (adapted from the colleague's `panos_wan_bandwidth_monitor.py`) |
| `report.py` | Creates the PDF report |

## Easiest way: double-click

- **Mac:** double-click `Start Bandwidth Tester.command`. The first time, macOS may block it. If so, right-click it, choose **Open**, then **Open** again.
- **Windows:** double-click `Start Bandwidth Tester (Windows).bat` (needs Python 3 from python.org).

The first run installs everything automatically (about a minute). After that it opens straight away.

## Manual setup (Mac)

The virtual environment is kept outside the project, in your home folder:

```bash
python3 -m venv ~/.venvs/iperf-tool
```

```bash
~/.venvs/iperf-tool/bin/pip install -r requirements.txt
```

## Running it

```bash
cd ~/Tools/iPerf\ Tool && ~/.venvs/iperf-tool/bin/python iperf_gui.py
```

## Testing a school

How the test works: VM-B sends to the school's WAN IP, and the school's Palo Alto reflects the traffic back out to VM-A in the lab. Each flow crosses the school's WAN link in both directions, so results are a combined loop figure, not separate download and upload numbers.

1. Connect the N4L VPN (SSH to the lab is only allowed from it).
2. Enable the pre-built reflection NAT and security rules on the school's Palo Alto. Disable them again as soon as testing is done.
3. Enter the firewall API username and password, then pick the school from **Select school** (type part of the name to search). The app fills in the firewall's management IP, connects, finds the WAN interface and fills in the school's WAN IP.
4. Check the WAN IP it found: it uses the interface in zone INTERNET (falling back to a public IP, then ethernet1/1 or ethernet1/9).
5. Type the iperf server (SSH) password; the server, port and username are fixed. Passwords are kept only while the app is open and are never saved.
6. Set the bandwidth per stream and the number of streams. The blue box shows the total, e.g. `100 Mbps × 8 streams = 800 Mbps`.
7. Click **Run test**. The chart and cards update live.
8. Save a report:
   - **Save client report:** a one-page, plain-language PDF for the school, showing its download and upload speed and a chart. No technical details.
   - **Save technical report:** the full evidence: firewall figures, where packets were lost, test parameters, firewall samples and the raw iperf3 output.

## School list

`schools.csv` in the app folder is the firewall list (a copy of the "IP Range Discovery" export: Management IP, hostname, model, sw_version). To update it, replace the file with a newer export under the same name. Any CSV/TSV/Excel file with a hostname column and a management IP column works.

The export has no school names, so type the school's proper name into **Name on report**. The app remembers it for that firewall (in `school_names.json`) and fills it in next time.

## Fixed iperf settings

UDP packets are 1400 bytes, the port is 5201, results are reported every second, and tests run in Reverse mode (VM-A sends, VM-B receives). Forward mode measures the same loop through the school, but Reverse gives live per-second results.

## Firewall measurement

While iperf runs, the app reads the school firewall's WAN counters every few seconds (default 2 s):

- **School download (WAN in)** and **School upload (WAN out)** are measured separately, straight from the firewall. iperf alone can only give a combined loop figure.
- For UDP tests, the app compares iperf's packet counts with the firewall's and works out **where packets were lost**: before the firewall (download direction), inside it, or after it (upload direction). The verdict appears in the status line and the PDF.
- Firewall figures include normal school traffic at the same time. Test when the school is quiet for the cleanest numbers.
- If the chart zig-zags (one sample high, the next low), the firewall's counters aren't refreshing that often: raise "Sample every" to 3–5 s.
- Untick **Measure on the school firewall's WAN port** to run iperf alone.

The grey text under the form always shows the exact iperf3 command that will run.

## Direction: Reverse is the default

Reverse (-R) is selected by default because VM-B is then the receiver and reports real per-second throughput, loss and jitter live. It measures the same loop through the school as Forward.

## Forward mode shows a flat "average only" line

In Forward mode, the per-second "received" figures come from VM-A's iperf3 server. If VM-A's service runs with `--interval 0` (Debian's packaged service does this), it only reports one total. To check, on VM-A (as iperf-admin):

```bash
systemctl cat iperf3 | grep ExecStart
```

If it shows `--interval 0` or `-i 0`, override it:

```bash
sudo systemctl edit iperf3
```

Add these lines, save, then restart the service:

```
[Service]
ExecStart=
ExecStart=/usr/bin/iperf3 --server --interval 1
```

```bash
sudo systemctl restart iperf3
```

Alternatively, use Reverse (-R) mode. There VM-B is the receiver and reports every second live.

## Sharing to Windows later

Build a standalone `.exe` on a Windows PC (PyInstaller has to run on the operating system you're building for):

```bash
pip install -r requirements.txt pyinstaller
```

```bash
pyinstaller --onefile --windowed --name "School Bandwidth Tester" --collect-data customtkinter iperf_gui.py
```

The app will be in the `dist\` folder. The same command on a Mac produces a `.app`.
