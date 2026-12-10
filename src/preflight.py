"""Checks run before every test, so setup mistakes give a clear message instead of a failed test.

In order, stopping at the first failure:
  1. The school's firewall answers its API (needs the N4L VPN).
  2. The lab server accepts the SSH login.
  3. From the lab, the school's WAN IP answers on the iperf3 port. The school's Palo Alto reflects
     that port back to the lab's iperf3 server (VM-A), so this one probe covers both the reflection
     rules and VM-A's iperf3:
       - no answer (timeout)  -> the reflection rules are off
       - connection refused   -> the reflection works, but iperf3 isn't running on VM-A
"""

from __future__ import annotations

import shlex
import socket
import threading
from dataclasses import dataclass
from typing import Callable

import paramiko

from firewall_monitor import FwInterface, PanApiError, PanAuthError, PanFirewall
from iperf_runner import TestConfig

PROBE_SECONDS = 5

CHECKS = ("Firewall", "Lab login", "School on port {port}")


@dataclass
class CheckResult:
    ok: bool
    failed_check: str | None = None
    message: str | None = None
    stopped: bool = False


class _Fail(Exception):
    def __init__(self, check: str, message: str):
        super().__init__(message)
        self.check, self.message = check, message


def run_checks(config: TestConfig, fw: PanFirewall, wan: FwInterface,
               on_progress: Callable[[int, str], None],
               cancel: threading.Event | None = None) -> CheckResult:
    """Blocking; call from a worker thread. on_progress(step_index, state) with state "running"/"ok"."""
    cancel = cancel or threading.Event()
    try:
        on_progress(0, "running")
        _check_firewall(fw, wan)
        on_progress(0, "ok")
        if cancel.is_set():
            return CheckResult(False, stopped=True)
        _check_lab_and_school(config, on_progress, cancel)   # reports progress for checks 2 and 3
        if cancel.is_set():
            return CheckResult(False, stopped=True)
        return CheckResult(True)
    except _Fail as f:
        if cancel.is_set():
            return CheckResult(False, stopped=True)
        return CheckResult(False, f.check, f.message)
    except Exception as e:      # a check must never crash the test
        if cancel.is_set():
            return CheckResult(False, stopped=True)
        return CheckResult(False, "Checks", f"The checks failed unexpectedly ({type(e).__name__}: {e}).")


def _check_firewall(fw: PanFirewall, wan: FwInterface) -> None:
    try:
        fw.read(wan.name)
    except PanAuthError:
        raise _Fail("Firewall", "The school's firewall rejected the API login. Click Reconnect and "
                                "check the API username and password.")
    except PanApiError:
        raise _Fail("Firewall", f"Can't reach the school's firewall at {fw.host}. Connect the N4L VPN, "
                                "then click Reconnect.")


def _probe_command(host: str, port: int) -> str:
    # bash's /dev/tcp opens a plain TCP connection; nothing is sent, so VM-A's iperf3 just drops it.
    inner = f"exec 3<>/dev/tcp/{host}/{port}"
    return f"timeout {PROBE_SECONDS} bash -c {shlex.quote(inner)} 2>&1; echo \"rc=$?\""


def _check_lab_and_school(config: TestConfig, on_progress: Callable[[int, str], None],
                          cancel: threading.Event) -> None:
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    finished = threading.Event()

    def watcher():      # Stop closes the connection, which wakes up any paramiko wait
        while not finished.wait(0.3):
            if cancel.is_set():
                client.close()
                return
    threading.Thread(target=watcher, daemon=True).start()
    try:
        on_progress(1, "running")
        try:
            client.connect(config.ssh_host, port=config.ssh_port, username=config.ssh_user,
                           password=config.ssh_password, timeout=10, banner_timeout=10,
                           auth_timeout=10, look_for_keys=False, allow_agent=False)
        except paramiko.AuthenticationException:
            raise _Fail("Lab login", "The lab server rejected the login. Check the iperf server password.")
        except (paramiko.SSHException, socket.timeout, OSError) as e:
            raise _Fail("Lab login", f"Can't reach the lab server ({e}). It's only reachable from the "
                                     "N4L VPN. Check the VPN is connected.")
        on_progress(1, "ok")
        if cancel.is_set():
            return

        on_progress(2, "running")
        try:
            _, stdout, _ = client.exec_command(_probe_command(config.target, config.port),
                                               timeout=PROBE_SECONDS + 10)
            out = stdout.read().decode("utf-8", "replace")
        except (paramiko.SSHException, socket.timeout, OSError, EOFError) as e:
            raise _Fail(f"School on port {config.port}",
                        f"Couldn't run the reachability check on the lab server ({e}).")
        rc = out.strip().rsplit("rc=", 1)[-1] if "rc=" in out else ""
        low = out.lower()
        if rc == "0":
            on_progress(2, "ok")
            return
        if rc == "124" or "timed out" in low:
            raise _Fail(f"School on port {config.port}",
                        f"The school didn't answer on port {config.port}. Turn on the reflection rules "
                        "on the school's Palo Alto, then run the test again.")
        if "refused" in low:
            raise _Fail(f"School on port {config.port}",
                        f"The school's reflection works, but nothing answered on port {config.port} in "
                        "the lab. Check that iperf3 is running on the lab server (VM-A).")
        if "no route" in low or "unreachable" in low:
            raise _Fail(f"School on port {config.port}",
                        f"The lab server has no route to {config.target}. Check the school WAN IP.")
        if "command not found" in low or "no such file" in low:
            # The lab server lacks bash or timeout: skip this check rather than block every test.
            on_progress(2, "skipped")
            return
        detail = out.strip().splitlines()[-2] if len(out.strip().splitlines()) > 1 else out.strip()
        raise _Fail(f"School on port {config.port}",
                    f"Couldn't confirm the school answers on port {config.port} ({detail or 'no details'}).")
    finally:
        finished.set()
        client.close()
