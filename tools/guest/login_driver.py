#!/usr/bin/env python3
"""login_driver.py - drive a Linux serial console non-interactively (no pexpect needed).

Works against a QEMU serial port exposed as a unix socket (recommended), a TCP port, or a pty:

    qemu-system-x86_64 ... \
        -chardev socket,id=ser0,path=/abs/serial.sock,server=on,wait=off,logfile=/abs/serial.log \
        -serial chardev:ser0

    login_driver.py --socket /abs/serial.sock --user ubuntu --password ubuntu \
        --cmd 'uname -a' --cmd 'lsblk' --transcript /abs/login.transcript --json /abs/login.json --poweroff

What it does
  1. connects (retrying until the socket exists),
  2. optionally waits for --wait-for REGEX on the raw console stream (e.g. a hypervisor banner),
  3. gets a "login:" prompt (pressing Enter periodically, so it also works when the prompt was printed
     before we connected), logs in (retrying on "Login incorrect": cloud-init may not have set the
     password yet),
  4. switches the shell to a machine-friendly mode (no echo, unique prompt, TERM=dumb, no pager),
  5. runs every --cmd, capturing its output and exit status between unique markers,
  6. optionally powers the guest off and waits for the connection to close.

Everything read from the console is appended verbatim to --transcript.
Exit status: 0 = logged in and every command ran (see --check); 2 = could not log in; 3 = a command
timed out; 4 = --check given and a command returned non-zero.

Importable too:
    from login_driver import Console
    c = Console.connect_unix(path); c.login("ubuntu", "ubuntu"); c.setup_shell()
    out, rc = c.run("uname -a")
"""
import argparse
import json
import os
import re
import secrets
import select
import socket
import sys
import time

ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"  # CSI ... final byte
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL/ST
    r"|\x1b[()][0-9A-Za-z]"  # charset selection
    r"|\x1b[=>78cDEHMNOZ]"  # single-char escapes (incl. ESC c = reset, used by SeaBIOS sercon)
)


def clean(text):
    """Strip ANSI escapes and carriage returns (what a human would see, roughly)."""
    return ANSI_RE.sub("", text).replace("\r", "")


class Timeout(Exception):
    pass


class Closed(Exception):
    pass


class Console:
    def __init__(self, fd_like, transcript=None, verbose=False):
        self.io = fd_like  # socket (has recv/sendall) or int fd
        self.is_sock = hasattr(fd_like, "recv")
        self.fileno = fd_like.fileno() if self.is_sock else fd_like
        self.transcript = open(transcript, "ab") if transcript else None
        self.verbose = verbose
        self.buf = ""  # decoded, un-consumed console text (raw: still has escapes/CRs)
        self.t_connect = time.time()
        self.t_last_rx = self.t_connect  # when the console last produced output

    # ---- connection helpers -------------------------------------------------------------
    @classmethod
    def connect_unix(cls, path, wait=60.0, **kw):
        deadline = time.time() + wait
        while True:
            dfd = None
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                target = path
                if len(os.fsencode(path)) > 100:
                    # sun_path holds at most 107 bytes: reach long paths through an fd of the directory.
                    dfd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY)
                    target = f"/proc/self/fd/{dfd}/{os.path.basename(path)}"
                s.connect(target)
                return cls(s, **kw)
            except OSError:
                s.close()
                if time.time() > deadline:
                    raise
                time.sleep(0.1)
            finally:
                if dfd is not None:
                    os.close(dfd)

    @classmethod
    def connect_tcp(cls, host, port, wait=60.0, **kw):
        deadline = time.time() + wait
        while True:
            try:
                return cls(socket.create_connection((host, port), timeout=5), **kw)
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.1)

    @classmethod
    def open_pty(cls, path, **kw):
        return cls(os.open(path, os.O_RDWR | os.O_NOCTTY), **kw)

    # ---- raw I/O --------------------------------------------------------------------------
    def send(self, text, pace=True):
        data = text.encode()
        # Pace the input a little: the guest tty's canonical line buffer is 4096 bytes and an
        # emulated 16550 has a 16-byte FIFO; 64 bytes / 5 ms is plenty fast and never overruns.
        step = 64 if pace else len(data) or 1
        for i in range(0, len(data), step):
            chunk = data[i : i + step]
            if self.is_sock:
                self.io.sendall(chunk)
            else:
                os.write(self.io, chunk)
            if pace and len(data) > step:
                time.sleep(0.005)

    def _read_some(self, timeout):
        r, _, _ = select.select([self.fileno], [], [], max(0.0, timeout))
        if not r:
            return False
        data = self.io.recv(65536) if self.is_sock else os.read(self.io, 65536)
        if not data:
            raise Closed("console connection closed")
        if self.transcript:
            self.transcript.write(data)
            self.transcript.flush()
        self.t_last_rx = time.time()
        text = data.decode("utf-8", "replace")
        if self.verbose:
            sys.stderr.write(text)
            sys.stderr.flush()
        self.buf += text
        return True

    def expect(self, patterns, timeout, consume=True):
        """Wait until one of the regex patterns matches the cleaned, unconsumed console text.

        Returns (index, match, text_before_match). With consume=True the buffer is advanced past the
        match (everything before it is dropped)."""
        if isinstance(patterns, (str, re.Pattern)):
            patterns = [patterns]
        pats = [re.compile(p, re.S) if isinstance(p, str) else p for p in patterns]
        deadline = time.time() + timeout
        while True:
            text = clean(self.buf)
            best = None
            for i, p in enumerate(pats):
                m = p.search(text)
                if m and (best is None or m.start() < best[1].start()):
                    best = (i, m)
            if best:
                i, m = best
                before = text[: m.start()]
                if consume:
                    self.buf = text[m.end() :]
                return i, m, before
            remaining = deadline - time.time()
            if remaining <= 0:
                raise Timeout(f"timeout ({timeout}s) waiting for {[p.pattern for p in pats]}; "
                              f"last console text: {text[-300:]!r}")
            self._read_some(min(remaining, 1.0))

    def drain(self, quiet=0.3, limit=5.0):
        """Read until the console has been quiet for `quiet` seconds (at most `limit` seconds)."""
        end = time.time() + limit
        while time.time() < end and self._read_some(quiet):
            pass

    # ---- login ----------------------------------------------------------------------------
    def login(self, user, password, timeout=300.0, nudge_every=5.0, attempts=8):
        """Log in on a getty. Returns seconds from connect until the shell was reached."""
        deadline = time.time() + timeout
        tries = 0
        while True:
            # Wait for "login:". Press Enter only when the console has been silent for nudge_every
            # seconds (the prompt predates our connection, or boot messages were printed after it);
            # nothing is typed while boot output is still flowing.
            t_nudge = time.time()
            while True:
                left = deadline - time.time()
                if left <= 0:
                    raise Timeout("no login prompt")
                try:
                    self.expect(r"login: ?$", min(1.0, left))
                    break
                except Timeout:
                    now = time.time()
                    if now - self.t_last_rx >= nudge_every and now - t_nudge >= nudge_every:
                        self.send("\r")
                        t_nudge = now
            self.t_login_prompt = time.time()
            self.send(user + "\r")
            try:
                i, _, _ = self.expect([r"[Pp]assword: ?$", r"login: ?$"], 30)
            except Timeout:
                continue
            if i == 1:  # getty restarted / swallowed the name; type it again
                self.buf = "login: " + self.buf
                continue
            time.sleep(0.2)
            self.send(password + "\r")
            try:
                i, _, _ = self.expect([r"[$#] ?$", r"Login incorrect", r"login: ?$"], 60)
            except Timeout:
                i = 2
            if i == 0:
                self.t_shell = time.time()
                return self.t_shell - self.t_connect
            tries += 1
            if tries >= attempts:
                raise Timeout(f"login failed {tries} times (wrong password, or cloud-init has not set it)")
            time.sleep(3)  # give cloud-init's set_passwords a moment, then retry
            if i == 2:
                self.buf = "login: " + self.buf

    def setup_shell(self, timeout=30.0):
        """No echo, wide terminal, no bracketed paste, dumb terminal, unique prompt."""
        self.prompt = "@@RV-" + secrets.token_hex(4) + "@@"
        a, b = self.prompt[:5], self.prompt[5:]
        # The prompt string is written split in two quoted halves so that the echo of this very line
        # (echo is still on while it is typed) can never be mistaken for the prompt itself.
        self.send(
            "stty -echo cols 250 rows 50; bind 'set enable-bracketed-paste off' 2>/dev/null; "
            "export TERM=dumb PAGER=cat SYSTEMD_PAGER=cat SYSTEMD_COLORS=0 LC_ALL=C; unset PROMPT_COMMAND; "
            f"PS2=''; PS1='{a}''{b} '\r"
        )
        self.expect(re.escape(self.prompt) + r" $", timeout)

    def run(self, cmd, timeout=120.0):
        """Run one shell command line; returns (output_text, exit_status)."""
        if "\n" in cmd:
            raise ValueError("single-line commands only (use run_script for scripts)")
        tok = secrets.token_hex(4)
        # rc is captured immediately after the command; the marker halves are quoted apart so that an
        # echoed copy of this line (if echo were on) cannot match the markers.
        self.send(f"echo; echo B{tok}''B; {cmd}; __rc=$?; echo; echo E{tok}''E $__rc\r")
        self.expect(rf"B{tok}B\n", timeout)
        _, m, out = self.expect(rf"\n?E{tok}E (\d+)\n", timeout)
        self.expect(re.escape(self.prompt) + r" $", 30)
        if out.endswith("\n"):
            out = out[:-1]
        return out, int(m.group(1))

    def run_script(self, script_text, timeout=300.0, interpreter="bash"):
        """Upload a multi-line script through the console (base64, short lines) and run it."""
        import base64

        b64 = base64.b64encode(script_text.encode()).decode()
        name = f"/tmp/rv-{secrets.token_hex(4)}"
        self.run(f": > {name}.b64")
        for i in range(0, len(b64), 512):
            _, rc = self.run(f"echo {b64[i:i + 512]} >> {name}.b64")
            if rc:
                raise RuntimeError("upload failed")
        return self.run(f"base64 -d {name}.b64 > {name} && {interpreter} {name}; rc=$?; rm -f {name} {name}.b64; "
                        f"(exit $rc)", timeout)

    def poweroff(self, timeout=120.0, cmd="sudo poweroff"):
        """Power the guest off; returns True if the connection closed (QEMU exited)."""
        self.send(cmd + "\r")
        end = time.time() + timeout
        try:
            while time.time() < end:
                self._read_some(1.0)
        except (Closed, OSError):
            return True
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--socket", help="unix socket path of the serial console")
    g.add_argument("--tcp", help="host:port of the serial console")
    g.add_argument("--pty", help="pty device path (QEMU -serial pty)")
    ap.add_argument("--user", default="ubuntu")
    ap.add_argument("--password", default="ubuntu")
    ap.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for the login prompt [300]")
    ap.add_argument("--cmd-timeout", type=float, default=120.0, help="seconds per command [120]")
    ap.add_argument("--wait-for", action="append", default=[], metavar="REGEX",
                    help="before logging in, wait for this regex on the console (repeatable, in order)")
    ap.add_argument("--cmd", action="append", default=[], help="shell command line to run (repeatable)")
    ap.add_argument("--script", action="append", default=[], help="local script file to upload and run with bash")
    ap.add_argument("--transcript", help="append every byte read from the console to this file")
    ap.add_argument("--json", help="write results (per-command output/rc, timings) to this JSON file")
    ap.add_argument("--t0", help="file holding the epoch time QEMU was started (boot.sh writes runs/<name>/t0); "
                                 "used to report time-to-login relative to QEMU start")
    ap.add_argument("--poweroff", action="store_true", help="run 'sudo poweroff' at the end and wait for QEMU to exit")
    ap.add_argument("--check", action="store_true", help="exit 4 if any command returns non-zero")
    ap.add_argument("--no-login", action="store_true", help="only do the --wait-for part, then exit")
    ap.add_argument("-v", "--verbose", action="store_true", help="mirror console output to stderr")
    a = ap.parse_args()

    kw = dict(transcript=a.transcript, verbose=a.verbose)
    if a.socket:
        con = Console.connect_unix(a.socket, **kw)
    elif a.tcp:
        host, port = a.tcp.rsplit(":", 1)
        con = Console.connect_tcp(host, int(port), **kw)
    else:
        con = Console.open_pty(a.pty, **kw)

    t0 = float(open(a.t0).read()) if a.t0 else None
    res = {"commands": [], "t0": t0}
    rel = lambda t: round(t - (t0 if t0 else con.t_connect), 2)
    status = 0
    try:
        for pat in a.wait_for:
            con.expect(pat, a.timeout)
            res.setdefault("wait_for", []).append({"pattern": pat, "t": rel(time.time())})
            print(f"[driver] saw /{pat}/ at t={rel(time.time())}s", flush=True)
        if a.no_login:
            return 0
        con.login(a.user, a.password, timeout=a.timeout)
        res["t_login_prompt"] = rel(con.t_login_prompt)
        res["t_shell"] = rel(con.t_shell)
        print(f"[driver] login prompt answered at t={res['t_login_prompt']}s, shell at t={res['t_shell']}s "
              f"({'since QEMU start' if t0 else 'since connect'})", flush=True)
        con.setup_shell()
        for cmd in a.cmd:
            try:
                out, rc = con.run(cmd, a.cmd_timeout)
            except Timeout as e:
                print(f"[driver] TIMEOUT running: {cmd}\n{e}", flush=True)
                res["commands"].append({"cmd": cmd, "rc": None, "output": None, "error": str(e)})
                status = 3
                break
            res["commands"].append({"cmd": cmd, "rc": rc, "output": out})
            print(f"$ {cmd}\n{out}\n[rc={rc}]", flush=True)
            if rc and a.check:
                status = 4
        for path in a.script:
            out, rc = con.run_script(open(path).read(), a.cmd_timeout)
            res["commands"].append({"script": path, "rc": rc, "output": out})
            print(f"$ <script {path}>\n{out}\n[rc={rc}]", flush=True)
            if rc and a.check:
                status = 4
        if a.poweroff:
            closed = con.poweroff()
            res["poweroff_closed"] = closed
            res["t_poweroff_done"] = rel(time.time())
            print(f"[driver] poweroff: connection closed={closed} at t={res['t_poweroff_done']}s", flush=True)
    except Timeout as e:
        print(f"[driver] FAILED: {e}", flush=True)
        res["error"] = str(e)
        status = status or 2
    except Closed as e:
        print(f"[driver] console closed unexpectedly: {e}", flush=True)
        res["error"] = str(e)
        status = status or 2
    finally:
        if a.json:
            with open(a.json, "w") as f:
                json.dump(res, f, indent=2)
    return status


if __name__ == "__main__":
    sys.exit(main())
