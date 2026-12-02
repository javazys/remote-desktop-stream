#!/usr/bin/env python3
"""
跨平台智能多线路 Moonlight 启动器 + 单连接 SSH UTF-8 中文双向剪贴板桥 + 免手动输码配对工具。
零第三方依赖（仅使用 Python 3 标准库，兼容 Python 3.9+）。

核心特性：
1. 抗 Clash TUN 假握手双校验：验证真实物理网卡网段 + 应用层 HTTP GET /serverinfo 完整读取校验 status_code="200"。
2. 三档网络自适应切换：
   - 档位 1（同局域网直连）：原生分辨率 @ 60fps · 80 Mbps · HEVC + YUV 4:4:4 · 包长 1392
   - 档位 2（Tailscale P2P 直连）：原生分辨率 @ 60fps · 30 Mbps · AV1/HEVC · 包长 1024
   - 档位 3（Tailscale DERP / Peer-Relay 中继）：1920x1200 @ 30fps · 3.2 Mbps · 保底防黑屏
3. 伴随式单连接 SSH 中文双向剪贴板桥（支持 macOS / Linux X11 / Linux Wayland 互连）：随串流生命周期启停，平时零驻留。
4. 自动配对子命令 (`pair`)：兼容 Sunshine (`GET+POST /api/pin`) 与 Apollo (`POST /api/login` + `POST /api/pin`)，密码经环境变量/stdin 读取不留命令行历史。
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import http.cookiejar
import ipaddress
import json
import os
import platform
import plistlib
import random
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

MAX_CLIP_BYTES = 262144  # 256 KiB UTF-8 文本上限


def validate_ssh_target(target: str) -> str:
    t = target.strip()
    if not t or t.startswith("-"):
        raise ValueError(f"非法的 SSH 目标参数: {target!r}")
    return t


def format_host_port(host: str, port: int) -> str:
    h = host.strip().strip("[]")
    if ":" in h:
        return f"[{h}]:{port}"
    return f"{h}:{port}"


def is_private_or_tailscale_ip(host: str) -> bool:
    h = host.strip().strip("[]")
    if h in ("localhost",):
        return True
    try:
        ip = ipaddress.ip_address(h)
        if ip.is_private or ip.is_loopback:
            return True
        if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
            return True
        if ip.version == 6 and ip in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
            return True
    except ValueError:
        pass
    return False


def default_moonlight_bin() -> str:
    sys_name = platform.system()
    if sys_name == "Darwin":
        app_bin = "/Applications/Moonlight.app/Contents/MacOS/Moonlight"
        if os.path.exists(app_bin):
            return app_bin
    elif sys_name == "Windows":
        win_bin = r"C:\Program Files\Moonlight Game Streaming\Moonlight.exe"
        if os.path.exists(win_bin):
            return win_bin
    return shutil.which("moonlight") or "moonlight"


def has_physical_lan_subnet(prefix: str) -> bool:
    if not prefix:
        return False
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            out = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=2)
            cur_if = ""
            for line in out.splitlines():
                if line and not line[0].isspace() and ":" in line:
                    cur_if = line.split(":", 1)[0]
                elif not cur_if.startswith(("utun", "lo", "gif", "stf", "awdl", "llw")):
                    m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", line)
                    if m and m.group(1).startswith(prefix):
                        return True
        elif sys_name == "Linux":
            out = subprocess.check_output(["ip", "-4", "-br", "addr"], text=True, timeout=2)
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 3 and not parts[0].startswith(("lo", "tailscale", "tun", "utun", "docker", "br-", "veth")):
                    for token in parts[2:]:
                        if token.split("/")[0].startswith(prefix):
                            return True
        elif sys_name == "Windows":
            out = subprocess.check_output(["ipconfig"], text=True, timeout=3, errors="ignore")
            ignore_kw = ("tailscale", "clash", "mihomo", "wintun", "virtual", "vmware", "vbox", "hyper-v", "wsl", "vpn", "tun", "tap")
            skip_section = False
            for line in out.splitlines():
                if line and not line[0].isspace() and ":" in line:
                    hdr = line.lower()
                    skip_section = any(k in hdr for k in ignore_kw)
                elif not skip_section:
                    m = re.search(r"IPv4[^:]*:\s*(\d+\.\d+\.\d+\.\d+)", line)
                    if m and m.group(1).startswith(prefix):
                        return True
    except Exception:
        pass
    return False


def probe_sunshine_http(host: str, port: int, timeout: float = 0.8) -> tuple[bool, float]:
    clean_host = host.strip().strip("[]")
    host_hdr = format_host_port(clean_host, port)
    t0 = time.monotonic()
    try:
        with socket.create_connection((clean_host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            req = f"GET /serverinfo HTTP/1.1\r\nHost: {host_hdr}\r\nConnection: close\r\n\r\n".encode()
            s.sendall(req)
            chunks: list[bytes] = []
            total = 0
            while total < 16384:
                buf = s.recv(2048)
                if not buf:
                    break
                chunks.append(buf)
                total += len(buf)
                if b'status_code="200"' in b"".join(chunks):
                    ms = round((time.monotonic() - t0) * 1000.0, 1)
                    return True, ms
    except Exception:
        pass
    return False, 9999.0


def probe_tailscale_path(ts_ip: str, sunshine_port: int) -> tuple[bool, bool, float, str]:
    ts_candidates = [
        shutil.which("tailscale") or "",
        "/opt/homebrew/bin/tailscale",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        r"C:\Program Files\Tailscale\tailscale.exe",
    ]
    ts_cli = next((p for p in ts_candidates if p and os.path.exists(p)), "")
    direct = False
    best_ms = 999.0
    via_label = "http-only"

    if ts_cli:
        try:
            proc = subprocess.run(
                [ts_cli, "ping", "-c", "4", "--timeout=2s", ts_ip],
                capture_output=True, text=True, timeout=9
            )
            for line in (proc.stdout + "\n" + proc.stderr).splitlines():
                m_relay = re.search(r"pong from .* via (DERP|peer-relay)\(([^)]+)\) in ([0-9.]+)ms", line)
                m_dir = re.search(r"pong from .* via ([^\s]+) in ([0-9.]+)ms", line)
                if m_relay:
                    ms = float(m_relay.group(3))
                    if not direct and ms < best_ms:
                        best_ms = ms
                        via_label = f"{m_relay.group(1)}({m_relay.group(2)})"
                elif m_dir:
                    ms = float(m_dir.group(2))
                    if not direct or ms < best_ms:
                        direct = True
                        best_ms = ms
                        via_label = m_dir.group(1)
        except Exception:
            pass

    ok, http_ms = probe_sunshine_http(ts_ip, sunshine_port, timeout=2.0)
    if best_ms >= 999.0 and ok:
        best_ms = http_ms
    return ok, direct, best_ms, via_label


def sync_macos_moonlight_host(host_uuid: str | None, target_ip: str, port: int) -> None:
    if platform.system() != "Darwin" or not host_uuid:
        return
    # 若已有 Moonlight 实例正在运行，避免修改磁盘 plist 被内存旧状态覆盖或打断已有会话
    if subprocess.run(["/usr/bin/pgrep", "-x", "Moonlight"], capture_output=True).returncode == 0:
        return
    plist_path = Path.home() / "Library/Preferences/com.moonlight-stream.Moonlight.plist"
    if not plist_path.exists():
        return
    try:
        with plist_path.open("rb") as f:
            pl = plistlib.load(f)
        changed = False
        size = int(pl.get("hosts.size", 0))
        for idx in range(1, size + 1):
            if pl.get(f"hosts.{idx}.uuid") == host_uuid:
                for k, v in (
                    (f"hosts.{idx}.manualaddress", target_ip),
                    (f"hosts.{idx}.localaddress", target_ip),
                    (f"hosts.{idx}.manualport", port),
                ):
                    if pl.get(k) != v:
                        pl[k] = v
                        changed = True
        if changed:
            tmp_path = plist_path.with_suffix(".plist.tmp")
            with tmp_path.open("wb") as f:
                plistlib.dump(pl, f)
            os.replace(tmp_path, plist_path)
            subprocess.run(["/usr/bin/killall", "cfprefsd"], capture_output=True)
    except Exception as exc:
        print(f"[警告] 同步 Moonlight 主机地址失败: {exc}", file=sys.stderr)


REMOTE_CLIP_HELPER = r'''
import glob, os, platform, shutil, subprocess, threading

MAX_BYTES = 262144

def _read_bounded(cmd, env, timeout=1.2):
    try:
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except Exception:
        return ("error", None)
    box = {"raw": b"", "err": False}
    def _ pull():
        assert p.stdout is not None
        try:
            box["raw"] = p.stdout.read(MAX_BYTES + 1)
        except Exception:
            box["err"] = True
    t = threading.Thread(target=_pull, daemon=True)
    t.start()
    t.join(timeout=timeout)
    if t.is_alive() or p.poll() is None:
        try:
            p.kill()
        except Exception:
            pass
    try:
        p.wait(timeout=0.5)
    except Exception:
        pass
    if t.is_alive() or box["err"]:
        return ("error", None)
    raw = box["raw"]
    if len(raw) > MAX_BYTES:
        return ("oversize", None)
    if len(raw) == 0:
        return ("empty", "")
    try:
        return ("ok", raw.decode("utf-8"))
    except UnicodeDecodeError:
        return ("non_utf8", None)
'''.replace("def _ pull():", "def _pull():") + r'''
def _build_backend():
    sys_name = platform.system()
    if sys_name == "Darwin":
        env = dict(os.environ, LANG="en_US.UTF-8", LC_CTYPE="UTF-8", PATH="/usr/bin:/bin")
        try:
            cu = subprocess.check_output(["/usr/bin/stat", "-f", "%Su", "/dev/console"], text=True, timeout=2).strip()
            me = subprocess.check_output(["/usr/bin/id", "-un"], text=True, timeout=2).strip()
            if cu and cu != me:
                return ("darwin_locked", env, cu)
        except Exception:
            pass
        return ("darwin", env, "")

    uid = os.getuid()
    wayland_socks = sorted(glob.glob(f"/run/user/{uid}/wayland-*"))
    if wayland_socks and shutil.which("wl-paste") and shutil.which("wl-copy"):
        wname = os.path.basename(wayland_socks[0])
        env = dict(
            os.environ,
            XDG_RUNTIME_DIR=f"/run/user/{uid}",
            WAYLAND_DISPLAY=wname,
            PATH="/usr/local/bin:/usr/bin:/bin",
        )
        st, _ = _read_bounded(["wl-paste", "--no-newline"], env, timeout=0.8)
        if st != "error":
            return ("wayland", env, "")

    xauth = os.path.expanduser("~/.Xauthority")
    try:
        ps_out = subprocess.check_output(["ps", "-eo", "args="], text=True, timeout=2)
        for ln in ps_out.splitlines():
            if "Xorg" in ln and "-auth " in ln:
                cand = ln.split("-auth ", 1)[1].split()[0]
                if os.access(cand, os.R_OK):
                    xauth = cand
                    break
    except Exception:
        pass

    if shutil.which("xclip"):
        env = dict(os.environ, DISPLAY=":0", XAUTHORITY=xauth, PATH="/usr/local/bin:/usr/bin:/bin")
        return ("x11", env, "")

    return ("missing", {}, sys_name)

def read_clip_status(kind, env):
    if kind == "darwin":
        cmd = ["/usr/bin/pbpaste"]
    elif kind == "wayland":
        cmd = ["wl-paste", "--no-newline"]
    else:
        cmd = ["xclip", "-selection", "clipboard", "-o"]
    return _read_bounded(cmd, env, timeout=1.2)

def read_clip(kind, env):
    st, val = read_clip_status(kind, env)
    return val if st == "ok" and val else None

def write_clip(kind, env, txt):
    try:
        data = txt.encode("utf-8")
        if kind == "darwin":
            r = subprocess.run(["/usr/bin/pbcopy"], input=data, env=env, timeout=1.5)
            return r.returncode == 0
        cmd = ["wl-copy"] if kind == "wayland" else ["xclip", "-selection", "clipboard", "-i"]
        p = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=env, start_new_session=True
        )
        if p.stdin:
            p.stdin.write(data)
            p.stdin.close()
        threading.Thread(target=p.wait, daemon=True).start()
        return True
    except Exception:
        return False
'''

REMOTE_CLIP_AGENT = REMOTE_CLIP_HELPER + r'''
import base64, hashlib, sys, time

kind, env, extra = _build_backend()
if kind == "missing":
    sys.stderr.write(f"MISSING_CLIP_BACKEND:{extra}\n")
    sys.exit(2)
if kind == "darwin_locked":
    sys.stderr.write(f"WARN_MACOS_CONSOLE_NOT_OWNED:{extra}\n")
    sys.exit(2)

lock = threading.Lock()
last_hash = ""
inbound_seq = 0

def reader():
    global last_hash, inbound_seq
    for line in sys.stdin:
        line = line.strip()
        if len(line) > 360000 or not line.startswith("CLIP:"):
            continue
        try:
            raw = base64.b64decode(line[5:])
            if 0 < len(raw) <= MAX_BYTES:
                txt = raw.decode("utf-8")
                h = hashlib.sha256(raw).hexdigest()
                with lock:
                    inbound_seq += 1
                    last_hash = h
                write_clip(kind, env, txt)
        except Exception:
            pass

t = threading.Thread(target=reader, daemon=True)
t.start()

init = read_clip(kind, env)
if init is not None:
    with lock:
        last_hash = hashlib.sha256(init.encode("utf-8")).hexdigest()

while t.is_alive():
    with lock:
        seq0 = inbound_seq
    cur = read_clip(kind, env)
    if cur is not None:
        raw = cur.encode("utf-8")
        h = hashlib.sha256(raw).hexdigest()
        send_now = False
        with lock:
            if inbound_seq == seq0 and h != last_hash:
                last_hash = h
                send_now = True
        if send_now:
            sys.stdout.write("CLIP:" + base64.b64encode(raw).decode("ascii") + "\n")
            sys.stdout.flush()
    time.sleep(0.45)
'''

_LOCAL_CLIP_NS: dict[str, object] = {}
exec(REMOTE_CLIP_HELPER, _LOCAL_CLIP_NS)


class SSHClipboardBridge:
    """单连接 SSH UTF-8 双向剪贴板桥（支持 macOS / Linux X11 / Linux Wayland，随串流启停）。"""

    def __init__(self, ssh_target: str):
        self.ssh_target = validate_ssh_target(ssh_target)
        self.proc: subprocess.Popen[str] | None = None
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.last_hash = ""
        self.inbound_seq = 0
        self._threads: list[threading.Thread] = []

    @staticmethod
    def local_clip_status() -> tuple[str, str | None]:
        build_fn = _LOCAL_CLIP_NS["_build_backend"]
        read_fn = _LOCAL_CLIP_NS["read_clip_status"]
        kind, env, _ = build_fn()  # type: ignore[operator]
        if kind in ("missing", "darwin_locked"):
            return (kind, None)
        return read_fn(kind, env)  # type: ignore[operator]

    @classmethod
    def get_local_clip(cls) -> str | None:
        st, val = cls.local_clip_status()
        return val if st == "ok" and val else None

    @staticmethod
    def set_local_clip(txt: str) -> bool:
        build_fn = _LOCAL_CLIP_NS["_build_backend"]
        write_fn = _LOCAL_CLIP_NS["write_clip"]
        kind, env, _ = build_fn()  # type: ignore[operator]
        if kind in ("missing", "darwin_locked"):
            return False
        return bool(write_fn(kind, env, txt))  # type: ignore[operator]

    def start(self) -> None:
        if platform.system() not in ("Darwin", "Linux") or not self.ssh_target:
            if platform.system() == "Windows" and self.ssh_target:
                print("[提示] SSH 剪贴板桥仅用于 macOS/Linux 主控端；Windows 主控端请使用原生剪贴板或 RustDesk。", file=sys.stderr)
            return
        init = self.get_local_clip()
        if init is not None:
            self.last_hash = hashlib.sha256(init.encode("utf-8")).hexdigest()
        b64_code = base64.b64encode(REMOTE_CLIP_AGENT.encode("utf-8")).decode("ascii")
        remote_cmd = (
            "export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin; "
            f"python3 -u -c 'import base64; exec(base64.b64decode(\"{b64_code}\"))'"
        )
        try:
            self.proc = subprocess.Popen(
                [
                    "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                    "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
                    "--", self.ssh_target, remote_cmd,
                ],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
            for fn in (self._read_loop, self._stderr_loop, self._write_loop):
                th = threading.Thread(target=fn, daemon=True)
                th.start()
                self._threads.append(th)
        except Exception as exc:
            print(f"[警告] 启动 SSH 剪贴板桥失败: {exc}", file=sys.stderr)
            self.proc = None

    def _stderr_loop(self) -> None:
        assert self.proc and self.proc.stderr
        logged_other = False
        for line in self.proc.stderr:
            s = line.strip()
            if not s:
                continue
            if "MISSING_CLIP_BACKEND" in s:
                print(
                    "[警告] 远端主机未检测到可用剪贴板工具（X11 需装 xclip，Wayland 需装 wl-clipboard），双向剪贴板未启用。",
                    file=sys.stderr,
                )
            elif "WARN_MACOS_CONSOLE_NOT_OWNED" in s:
                owner = s.split(":", 1)[-1]
                print(
                    f"[警告] 远端 macOS 当前桌面会话属于 {owner!r}（或处于登录锁屏态），当前 SSH 用户无法读写 GUI 剪贴板。",
                    file=sys.stderr,
                )
            elif not logged_other:
                logged_other = True
                print(f"[警告] 远端剪贴板桥异常退出: {s}", file=sys.stderr)

    def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            if self.stop_event.is_set():
                break
            line = line.strip()
            if len(line) > 360000 or not line.startswith("CLIP:"):
                continue
            try:
                raw = base64.b64decode(line[5:])
                if 0 < len(raw) <= MAX_CLIP_BYTES:
                    txt = raw.decode("utf-8")
                    h = hashlib.sha256(raw).hexdigest()
                    with self.lock:
                        self.inbound_seq += 1
                        self.last_hash = h
                    self.set_local_clip(txt)
            except Exception:
                pass

    def _write_loop(self) -> None:
        while not self.stop_event.is_set() and self.proc and self.proc.poll() is None:
            with self.lock:
                seq0 = self.inbound_seq
            cur = self.get_local_clip()
            if cur is not None:
                raw = cur.encode("utf-8")
                h = hashlib.sha256(raw).hexdigest()
                send_now = False
                with self.lock:
                    if self.inbound_seq == seq0 and h != self.last_hash:
                        self.last_hash = h
                        send_now = True
                if send_now and self.proc.stdin:
                    try:
                        self.proc.stdin.write("CLIP:" + base64.b64encode(raw).decode("ascii") + "\n")
                        self.proc.stdin.flush()
                    except Exception:
                        break
            time.sleep(0.45)

    def stop(self) -> None:
        self.stop_event.set()
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=1)
                except Exception:
                    pass
        for th in self._threads:
            th.join(timeout=0.5)


def _remote_clip_oneshot(ssh_host: str, mode: str, payload: str = "") -> tuple[int, str, str | None]:
    script = REMOTE_CLIP_HELPER + (
        "\nimport json, sys\nkind, env, extra = _build_backend()\n"
        "if kind in ('missing', 'darwin_locked'):\n"
        "    sys.stdout.write(json.dumps({'status': kind, 'extra': extra})); sys.exit(0)\n"
    )
    if mode == "read":
        script += "st, val = read_clip_status(kind, env)\nsys.stdout.write(json.dumps({'status': st, 'value': val}, ensure_ascii=False))\n"
    else:
        script += (
            "data = sys.stdin.buffer.read().decode('utf-8')\n"
            "ok = write_clip(kind, env, data)\n"
            "sys.stdout.write(json.dumps({'status': 'ok' if ok else 'error'}))\n"
        )
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    remote_cmd = (
        "export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin; "
        f"python3 -c 'import base64; exec(base64.b64decode(\"{b64}\"))'"
    )
    r = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--", ssh_host, remote_cmd],
        input=payload.encode("utf-8") if mode == "write" else None,
        capture_output=True, timeout=6,
    )
    if r.returncode != 0:
        return r.returncode, "ssh_error", r.stderr.decode("utf-8", "replace").strip()
    try:
        obj = json.loads(r.stdout.decode("utf-8"))
        return 0, str(obj.get("status", "error")), obj.get("value")
    except Exception:
        return 1, "parse_error", None


def _read_webui_password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    env_pw = os.environ.get("SUNSHINE_PASS")
    if env_pw:
        return env_pw
    if sys.stdin.isatty():
        return getpass.getpass("请输入 Sunshine/Apollo WebUI 密码: ")
    raise ValueError("未提供密码：请设置环境变量 SUNSHINE_PASS 或使用 --password-stdin")


def cmd_pair(args: argparse.Namespace) -> int:
    if not args.allow_wan_unverified and not is_private_or_tailscale_ip(args.host):
        print(
            f"ERROR: 拒绝向非私网/非 Tailscale 地址 ({args.host}) 免证书校验发送管理口令。"
            "请改用 Tailscale 内网 IP（100.64.x.x）。",
            file=sys.stderr,
        )
        return 2

    try:
        password = _read_webui_password(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    moon_bin = args.moonlight_bin or default_moonlight_bin()
    web_port = args.port + 1
    web_base = f"https://{format_host_port(args.host, web_port)}"
    host_arg = format_host_port(args.host, args.port) if args.port != 47989 else args.host
    pin = args.pin or f"{random.randint(1000, 9999)}"

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    auth = base64.b64encode(f"{args.user}:{password}".encode()).decode()

    apollo_opener = None
    existing_ids: set[str] = set()
    req_probe = urllib.request.Request(f"{web_base}/api/pin", headers={"Authorization": f"Basic {auth}"}, method="GET")
    try:
        with urllib.request.urlopen(req_probe, context=ctx, timeout=4) as r:
            d0 = json.loads(r.read().decode())
            for item in d0.get("pairings", []):
                if isinstance(item, dict) and (item.get("id") or item.get("pairing_id")):
                    existing_ids.add(str(item.get("id") or item.get("pairing_id")))
    except urllib.error.HTTPError as e:
        if e.code in (401, 404, 405):
            cj = http.cookiejar.CookieJar()
            apollo_opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ctx),
                urllib.request.HTTPCookieProcessor(cj),
            )
            login_req = urllib.request.Request(
                f"{web_base}/api/login",
                data=json.dumps({"username": args.user, "password": password}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with apollo_opener.open(login_req, timeout=5) as lr:
                    ldata = json.loads(lr.read().decode())
                    if not ldata.get("status", False):
                        print(f"ERROR: WebUI 登录失败: {ldata}", file=sys.stderr)
                        return 1
            except Exception as le:
                print(f"ERROR: WebUI 认证失败 ({e.code}): {le}", file=sys.stderr)
                return 1
        else:
            print(f"ERROR: WebUI /api/pin 探测异常 HTTP {e.code}", file=sys.stderr)
            return 1
    except Exception as exc:
        print(f"ERROR: 无法连接 {web_base}: {exc}", file=sys.stderr)
        return 1

    proc = subprocess.Popen(
        [moon_bin, "pair", host_arg, "--pin", pin],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    paired_ok = False
    try:
        if apollo_opener is not None:
            time.sleep(2.0)
            post_req = urllib.request.Request(
                f"{web_base}/api/pin",
                data=json.dumps({"pin": pin, "name": args.client_name}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with apollo_opener.open(post_req, timeout=15) as resp:
                res_json = json.loads(resp.read().decode())
                print("Apollo 配对响应:", res_json)
                paired_ok = bool(res_json.get("status") is True)
        else:
            pairing_id = None
            for _ in range(25):
                time.sleep(0.5)
                req_get = urllib.request.Request(
                    f"{web_base}/api/pin",
                    headers={"Authorization": f"Basic {auth}"},
                    method="GET",
                )
                try:
                    with urllib.request.urlopen(req_get, context=ctx, timeout=4) as r:
                        data = json.loads(r.read().decode())
                        for item in data.get("pairings", []):
                            pid = str(item.get("id") or item.get("pairing_id") or "")
                            if pid and pid not in existing_ids:
                                pairing_id = pid
                                break
                except Exception:
                    pass
                if pairing_id:
                    break

            if not pairing_id:
                print("ERROR: 未检测到新的挂起配对会话，请清理旧缓存后重试。", file=sys.stderr)
                return 1

            payload = json.dumps({"pairing_id": pairing_id, "pin": pin, "name": args.client_name}).encode()
            post_req = urllib.request.Request(
                f"{web_base}/api/pin",
                data=payload,
                headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(post_req, context=ctx, timeout=15) as resp:
                res_json = json.loads(resp.read().decode())
                print("Sunshine 配对响应:", res_json)
                paired_ok = bool(res_json.get("status") is True)
    finally:
        time.sleep(1.0)
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
                proc.wait(timeout=1)

    return 0 if paired_ok else 1


def cmd_test_clipboard(args: argparse.Namespace) -> int:
    if platform.system() not in ("Darwin", "Linux"):
        print("ERROR: test-clipboard 仅支持 macOS 或 Linux 主控端。", file=sys.stderr)
        return 2
    ssh_host = validate_ssh_target(args.ssh_host)
    loc_st, orig_local = SSHClipboardBridge.local_clip_status()
    if loc_st in ("oversize", "non_utf8", "error", "missing", "darwin_locked"):
        print(
            f"ERROR: 本机剪贴板当前状态为 {loc_st}（如包含图片或超长内容），为避免破坏现有剪贴板已跳过自检。",
            file=sys.stderr,
        )
        return 2

    rc0, rem_st, orig_remote = _remote_clip_oneshot(ssh_host, "read")
    if rc0 != 0 or rem_st not in ("ok", "empty"):
        print(f"ERROR: 远端剪贴板不可安全备份或环境未就绪 (status={rem_st})，已中止自检。", file=sys.stderr)
        return 1

    t1 = f"本机到远端剪贴板自检_{int(time.time())}"
    t2 = f"远端到本机双向回传_{int(time.time())}"
    bridge = SSHClipboardBridge(ssh_host)
    bridge.start()
    try:
        time.sleep(1.4)
        SSHClipboardBridge.set_local_clip(t1)
        time.sleep(1.2)
        rc1, st1, r1 = _remote_clip_oneshot(ssh_host, "read")
        if rc1 != 0 or st1 != "ok" or r1 != t1:
            got_len = len(r1) if isinstance(r1, str) else -1
            print(f"ERROR: 本机->远端 同步未命中 (status={st1}, got_len={got_len})", file=sys.stderr)
            return 1

        rc2, st2, _ = _remote_clip_oneshot(ssh_host, "write", t2)
        if rc2 != 0 or st2 != "ok":
            print(f"ERROR: 远端写入测试标记失败 (status={st2})", file=sys.stderr)
            return 1
        time.sleep(1.2)
        r2 = SSHClipboardBridge.get_local_clip()
        if r2 != t2:
            got_len = len(r2) if isinstance(r2, str) else -1
            print(f"ERROR: 远端->本机 同步未命中 (got_len={got_len})", file=sys.stderr)
            return 1
        print(f"双向 UTF-8 剪贴板自检通过: {t1} <-> {t2}")
        return 0
    finally:
        bridge.stop()
        # 仅当剪贴板仍停留在本次自检标记时才写回原纯文本快照，不覆盖测试期间用户新复制的内容
        cur_loc = SSHClipboardBridge.get_local_clip()
        if cur_loc in (t1, t2) and orig_local is not None:
            SSHClipboardBridge.set_local_clip(orig_local)
        rc_end, st_end, cur_rem = _remote_clip_oneshot(ssh_host, "read")
        if rc_end == 0 and st_end == "ok" and cur_rem in (t1, t2) and orig_remote is not None:
            _remote_clip_oneshot(ssh_host, "write", orig_remote)


def cmd_stream(args: argparse.Namespace) -> int:
    moon_bin = args.moonlight_bin or default_moonlight_bin()
    lan_prefix = args.lan_prefix or (".".join(args.lan_ip.split(".")[:3]) + "." if args.lan_ip else "")

    selected = None
    if not args.force_relay and args.lan_ip and has_physical_lan_subnet(lan_prefix):
        ok, ms = probe_sunshine_http(args.lan_ip, args.port, timeout=0.6)
        if ok:
            selected = {
                "tier": "局域网高速直连",
                "host": args.lan_ip,
                "ms": ms,
                "res": args.resolution,
                "fps": args.fps,
                "bitrate": args.lan_bitrate,
                "pkt": 1392,
                "codec": "HEVC",
                "yuv444": True,
            }

    if not selected:
        ok, direct, ms, via = probe_tailscale_path(args.tailscale_ip, args.port)
        if not ok:
            print(f"ERROR: 无法连接到 {args.tailscale_ip}:{args.port}，请检查主机与 Tailscale 状态。", file=sys.stderr)
            return 1
        if direct and not args.force_relay:
            selected = {
                "tier": f"Tailscale P2P 直连 ({via})",
                "host": args.tailscale_ip,
                "ms": ms,
                "res": args.resolution,
                "fps": args.fps,
                "bitrate": args.wan_bitrate,
                "pkt": 1024,
                "codec": args.wan_codec,
                "yuv444": False,
            }
        else:
            selected = {
                "tier": f"Tailscale 中继保底档 ({via})",
                "host": args.tailscale_ip,
                "ms": ms,
                "res": args.relay_resolution,
                "fps": 30,
                "bitrate": args.relay_bitrate,
                "pkt": 1024,
                "codec": args.wan_codec,
                "yuv444": False,
            }

    target_host = format_host_port(selected["host"], args.port) if args.port != 47989 else selected["host"]
    cmd = [
        moon_bin,
        "--resolution", selected["res"],
        "--fps", str(selected["fps"]),
        "--bitrate", str(selected["bitrate"]),
        "--packet-size", str(selected["pkt"]),
        "--video-codec", selected["codec"],
        "--video-decoder", "hardware",
        "--yuv444" if selected["yuv444"] else "--no-yuv444",
        "--display-mode", "windowed" if args.windowed else "borderless",
        "--vsync",
        "--frame-pacing",
        "--absolute-mouse",
        "--no-game-optimization",
        "--keep-awake",
        "--quit-after",
        "--capture-system-keys", "never",
        "stream", target_host, args.app,
    ]

    print(f"[选线结果] {selected['tier']} | {target_host} | {selected['ms']}ms")
    print(f"[画质参数] {selected['res']}@{selected['fps']}fps | {selected['codec']} ({'4:4:4' if selected['yuv444'] else '4:2:0'}) | {selected['bitrate']//1000} Mbps | pkt={selected['pkt']}")

    if args.dry_run:
        print("[DryRun]", " ".join(repr(c) for c in cmd))
        return 0

    sync_macos_moonlight_host(args.host_uuid, selected["host"], args.port)

    bridge = None
    proc = None
    try:
        if args.ssh_clipboard_host:
            bridge = SSHClipboardBridge(args.ssh_clipboard_host)
            bridge.start()

        proc = subprocess.Popen(cmd)

        def _on_sig(_signum: int, _frame: object) -> None:
            if proc and proc.poll() is None:
                proc.terminate()

        signal.signal(signal.SIGINT, _on_sig)
        signal.signal(signal.SIGTERM, _on_sig)
        return proc.wait()
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
        if bridge:
            bridge.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description="智能多线路 Moonlight 启动器、跨系统双向剪贴板桥与自动配对工具")
    sub = ap.add_subparsers(dest="subcmd", required=True)

    p_pair = sub.add_parser("pair", help="通过 Sunshine/Apollo WebUI API 免手动输码完成 PIN 配对")
    p_pair.add_argument("--host", required=True, help="被控端私网/Tailscale IP（如 100.64.0.10）")
    p_pair.add_argument("--port", type=int, default=47989, help="串流 HTTP 端口（Sunshine 默认 47989，Apollo 推荐 39200）")
    p_pair.add_argument("--user", required=True, help="WebUI 管理员用户名")
    p_pair.add_argument("--password-stdin", action="store_true", help="从标准输入读取密码（或设置环境变量 SUNSHINE_PASS）")
    p_pair.add_argument("--pin", default="", help="可选 4 位 PIN（默认每次随机生成）")
    p_pair.add_argument("--client-name", default=platform.node() or "Moonlight-Client", help="客户端标识名")
    p_pair.add_argument("--allow-wan-unverified", action="store_true", help="允许对非私网 IP 免证书校验发送配对请求")
    p_pair.add_argument("--moonlight-bin", help="指定 Moonlight 可执行文件路径")

    p_st = sub.add_parser("stream", help="三档网络自适应串流启动（支持 macOS/Linux 主控端挂载 SSH 中文双向剪贴板桥）")
    p_st.add_argument("--tailscale-ip", required=True, help="被控端 Tailscale IP（如 100.64.0.10）")
    p_st.add_argument("--lan-ip", default="", help="可选：被控端局域网 IP（如 192.168.1.10）")
    p_st.add_argument("--lan-prefix", default="", help="可选：局域网网段前缀（如 192.168.1.）")
    p_st.add_argument("--port", type=int, default=47989, help="Sunshine/Apollo HTTP 端口（默认 47989 或 39200）")
    p_st.add_argument("--app", default="Desktop (自适应满屏)", help="Sunshine/Apollo 应用名（全新默认安装请传 Desktop）")
    p_st.add_argument("--resolution", default="2560x1600", help="主力分辨率（如 3024x1890 或 2560x1600）")
    p_st.add_argument("--relay-resolution", default="1920x1200", help="DERP 中继保底分辨率")
    p_st.add_argument("--fps", type=int, default=60, help="主力帧率")
    p_st.add_argument("--lan-bitrate", type=int, default=80000, help="局域网直连码率 (kbps)")
    p_st.add_argument("--wan-bitrate", type=int, default=30000, help="Tailscale P2P 直连码率 (kbps)")
    p_st.add_argument("--relay-bitrate", type=int, default=3200, help="Tailscale 中继保底码率 (kbps)")
    p_st.add_argument("--wan-codec", choices=["AV1", "HEVC", "H.264"], default="AV1", help="外网首选编码器（连 macOS 被控端请选 HEVC）")
    p_st.add_argument("--ssh-clipboard-host", default="", help="可选：SSH 目标，启用 macOS/Linux 主被控中文双向剪贴板桥")
    p_st.add_argument("--host-uuid", default="", help="可选：Moonlight 主机 UUID，用于空闲时同步 macOS plist 地址")
    p_st.add_argument("--windowed", action="store_true", help="使用普通窗口模式代替无边框全屏")
    p_st.add_argument("--force-relay", action="store_true", help="强制模拟中继低码率保底档位")
    p_st.add_argument("--dry-run", action="store_true", help="仅探测线路并打印最终命令，不实际启动")
    p_st.add_argument("--moonlight-bin", help="指定 Moonlight 可执行文件路径")

    p_clip = sub.add_parser("test-clipboard", help="执行纯文本无损恢复的 macOS/Linux <-> macOS/Linux UTF-8 双向剪贴板自检")
    p_clip.add_argument("--ssh-host", required=True, help="被控端 SSH 别名或 user@host")

    args = ap.parse_args()
    try:
        if args.subcmd == "pair":
            return cmd_pair(args)
        if args.subcmd == "test-clipboard":
            return cmd_test_clipboard(args)
        return cmd_stream(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
