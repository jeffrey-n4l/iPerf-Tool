# How the N4L iPerf Tool works

![How the N4L iPerf Tool works](how-it-works.svg)

## Before you start (manual)

1. Connect to the N4L VPN.
2. Turn on the test (reflection) rules on the school's Palo Alto firewall.

## Steps

### 1. Open the app

The app loads the list of school firewalls: hostnames and management IPs.

### 2. Enter your passwords

- The firewall API username and password.
- The iperf server (SSH) password.

These are only kept while the app is open and are never saved.

### 3. Pick the school

- Search for the school and select it.
- The app logs in to that school's firewall and finds its internet port (the **INTERNET** zone).
- It reads that port's IP address. That's the **school's WAN IP**, which the test will target.

### 4. Choose the test size

Pick UDP or TCP, how long to run (e.g. 15 seconds), the speed per stream, and the number of streams. The app shows the total, e.g. 100 Mbps × 8 = 800 Mbps.

### 5. Run the test

First the app checks, in order, stopping at the first problem:

1. **The school's firewall answers.** If not, connect the N4L VPN.
2. **The lab server login works.** If not, check the password and the VPN.
3. **The school answers on port 5201.** The lab opens a connection to the school's WAN IP. The school's firewall reflects it back to the lab's iperf3 server, so this tests both at once:
   - no answer: the school's reflection rules are off;
   - refused: the reflection works, but iperf3 isn't running in the lab.

If a check fails, the test doesn't run and the app says what to fix. If the checks pass, three things happen at the same time:

- **The app starts reading the school firewall's internet port** every couple of seconds, to count how much traffic arrives and leaves.
- **The app logs in to the lab's iperf server and starts the test** against the school's WAN IP.
- **Test traffic makes a loop:**
  1. The lab (VM-A) sends traffic over the internet to the school.
  2. It arrives at the school's firewall. **This is the school's download.**
  3. The firewall sends it straight back out to the internet. **This is the school's upload.**
  4. The traffic returns to the lab (VM-B), which measures how much made it back.

### 6. Live results on screen

- **Download:** how much arrived at the school's firewall, from the firewall's own counters.
- **Upload:** how much made it back to the lab, which is what the school's upload actually delivered.
- The chart shows download above the line and upload below it, updating as the test runs.

### 7. When the test ends

The app takes one last firewall reading and works out:

- the **average download** speed over the test
- the **average upload** speed that got through
- **where any traffic was lost** (UDP tests only): on the way in, inside the firewall, or on the way out.

### 8. Save the report

- **Save report to PDF:** a one-page report for the school, with the school name, firewall name, date, the download and upload speeds, and the chart.
- **Save technical report:** the full detail, for N4L or the ISP.

The school's name is remembered for next time.

## After the test (manual)

Turn the school's test rules off again.

---

# How the firewall data is measured

The app reads the firewall's own traffic counters through the Palo Alto API, the same counters you see with `show interface ethernet1/1`. It only reads; it never changes anything on the firewall.

## 1. Logging in

- The app sends the API username and password to the firewall's management address over HTTPS (`https://<management IP>/api/`).
- The firewall replies with an **API key**, a temporary pass the app uses for every request after that. The password isn't sent again or stored.

## 2. Finding the internet port

- The app asks the firewall for its list of interfaces (`show interface all`).
- It picks the one in the **INTERNET** zone, e.g. ethernet1/1, and takes that port's IP as the school's WAN IP.

## 3. Reading the counters during the test

- Every 2 seconds (the "Sample every" setting), the app asks for that port's counters (`show counter interface ethernet1/1`).
- These are **running totals**, like a car's odometer: total bytes and packets received (in) and sent (out) since the firewall last started or was cleared. Each reading also includes error and drop counts.
- Each reading is time-stamped at the middle of the request, which keeps the timing accurate even when the firewall is slow to reply.

## 4. Turning totals into speeds

A single reading means nothing on its own. **The difference between two readings** is what counts:

> Reading 1: 6,705,440,102,883 bytes in
> Reading 2, 2 seconds later: 6,705,646,352,883 bytes in
> Difference: 206,250,000 bytes in 2 s = 103,125,000 bytes per second × 8 = **825 Mbps**

Each pair of readings gives one point on the download line.

## 5. Capturing the whole test

- **Baseline:** the first reading is taken just before the test traffic starts.
- **Final reading:** the last one is taken right after the test finishes.
- **Average download** = (bytes in at the end − bytes in at the start) × 8 ÷ test duration. Using the totals across the whole test means uneven sample timing doesn't skew the average.
- **Peak** = the highest single sample during the test. If a sample shows more than the port's link speed, it's flagged as a timing quirk instead of a real peak.

## 6. What the counters include

- **Whole packets, headers included.** The firewall counts everything on the wire, not just the test data. That's why sending 800 Mbps from iperf shows as about 825 Mbps on the firewall.
- **All traffic on the port.** The school's normal internet use during the test is counted too, so a quiet school gives the cleanest result.

## 7. Why upload doesn't come from the firewall

The "out" counter shows what the firewall **pushed onto its port**. The firewall can send faster than the school's upload plan; the ISP drops anything over the limit after it leaves the firewall. So the **upload** figure is what actually made it back to the lab (VM-B). The firewall's "out" figure only appears in the technical report, as "sent by the firewall".

## 8. Finding where traffic was lost (UDP tests)

The app also compares packet counts at four points:

| Point | Example |
|---|---|
| Packets the lab sent | 1,799,911 |
| Packets the firewall received (in) | 1,458,148 |
| Packets the firewall sent back out (out) | 1,458,746 |
| Packets that got back to the lab | 391,180 |

Wherever the number drops the most is where the loss happened. In this example, it's after the firewall, on the upload side.
