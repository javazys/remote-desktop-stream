#!/usr/bin/env python3
"""
跨平台（macOS / Linux / Windows）远程桌面与串流只读前置探针。
零第三方依赖（仅使用 Python 3 标准库，兼容 Python 3.9+）。

探测范围：
1. 系统、架构、虚拟化类型（物理主机 vs 云虚拟机）
2. 显卡与硬件编解码条件（NVIDIA NVENC / Apple Silicon VideoToolbox / AMD / Intel）
3. 活跃桌面会话（macOS Console/5900 监听、Linux :0 X11/Wayland）、单例窗口、分辨率与 HiDPI 缩放
4. 电源休眠策略（macOS pmset 插电防休眠、无头虚拟屏检测）、全球可路由公网 IPv6 风险与 Windows 动态保留端口冲突
5. 远端主机（Linux / macOS）SSH 同构探针、Tailscale 路径探测（P2P 直连 vs DERP 中继）与跨平台受控上行吞吐测速
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any


def validate_ssh_target(target: str) -> str:
    t = target.strip()
    if not t or t.startswith("-"):
        raise ValueError(f"非法的 SSH 目标参数: {target!r}")
    return t


def run_cmd(cmd: list[str], timeout: float = 4.0, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as exc:
        return -1, "", str(exc)


def _mask_ip_token(raw_token: str) -> str:
    # 剥离可能附带的端口或接口后缀（如 fe80::1%en0）再判定是否为合法 IP
    zone_sep = raw_token.split("%", 1)
    addr_part = zone_sep[0]
    try:
        ip = ipaddress.ip_address(addr_part)
    except ValueError:
        return raw_token

    if ip.version == 4:
        s = str(ip)
        if s.startswith(("127.", "0.")):
            return raw_token
        parts = s.split(".")
        if ip.is_private:
            return f"{parts[0]}.{parts[1]}.x.x"
        if ip in ipaddress.ip_network("100.64.0.0/10"):
            return "100.64.x.x"
        return f"{parts[0]}.{parts[1]}.*.*"

    if ip.is_loopback:
        return "::1"
    first_hextet = ip.exploded.split(":", 1)[0]
    return f"{first_hextet}:xxxx::*"


def mask_sensitive(data: Any) -> Any:
    if isinstance(data, dict):
        out = {}
        for k, v in data.items():
            if k == "remote_host" and isinstance(v, str):
                out[k] = "<SSH_TARGET>"
            elif k == "console_user" and isinstance(v, str) and v not in ("", "root", "_windowserver", "loginwindow"):
                out[k] = "<CONSOLE_USER>"
            elif k == "remote_error" and isinstance(v, str):
                out[k] = mask_sensitive(
                    re.sub(r"(?i)(host(?:name)?\s+)([^\s:]+)", r"\1<SSH_TARGET>", v)
                )
            else:
                out[k] = mask_sensitive(v)
        return out
    if isinstance(data, list):
        return [mask_sensitive(x) for x in data]
    if not isinstance(data, str):
        return data

    text = re.sub(r"\b[A-Za-z0-9._-]+@[A-Za-z0-9.-]+\b", "<USER>@<HOST>", data)
    text = re.sub(r"\bpong from\s+\S+\s+\(", "pong from <PEER_HOST> (", text)

    # 匹配候选 IPv4 或带 :: / %zone 的 IPv6 字面量，交由 ipaddress 精确判定脱敏
    token_re = re.compile(
        r"(?<![0-9A-Za-z:])"
        r"(?:(?:\d{1,3}\.){3}\d{1,3}|(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}(?:%[0-9A-Za-z._-]+)?)"
        r"(?![0-9A-Za-z])"
    )
    return token_re.sub(lambda m: _mask_ip_token(m.group(0)), text)


def _parse_win_port_ranges(output: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for line in output.splitlines():
        m = re.match(r"^\s*(\d+)\s+(\d+)", line)
        if m:
            ranges.append((int(m.group(1)), int(m.group(2))))
    return ranges


def _ranges_overlap(ranges: list[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    return [(a, b) for a, b in ranges if a <= end and b >= start]


# 本地与远端共用的 Darwin / Linux 核心采集逻辑（保持输出结构与告警同源一致）
UNIX_PROBE_CORE = r'''
import glob, os, platform, re, shutil, subprocess

def _run(cmd, env=None, timeout=4.0):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as exc:
        return -1, "", str(exc)

def collect_unix_host():
    sys_name = platform.system()
    info = {
        "os": sys_name,
        "platform": platform.platform(),
        "arch": platform.machine(),
        "gpus": [],
        "display": {},
        "network": {
            "has_public_ipv6": None,
            "same_subnet_multi_nic": False,
            "proxy_tun_detected": False,
        },
        "installed_remote_tools": [],
        "warnings": [],
    }
    for tool in ("tailscale", "rustdesk", "sunshine", "moonlight", "xrdp", "vncserver", "x11vnc", "xclip", "wl-copy", "pbcopy"):
        if shutil.which(tool):
            info["installed_remote_tools"].append(tool)

    if sys_name == "Darwin":
        rc_hw, hw, _ = _run(["/usr/sbin/system_profiler", "-detailLevel", "mini", "SPHardwareDataType", "SPDisplaysDataType"], timeout=5.0)
        resolutions = []
        for line in hw.splitlines():
            s = line.strip()
            if s.startswith(("Chipset Model:", "Chip:")):
                val = s.split(":", 1)[1].strip()
                if val and val not in info["gpus"]:
                    info["gpus"].append(val)
            elif s.startswith("Resolution:"):
                resolutions.append(s.split(":", 1)[1].strip())
        if rc_hw == 0:
            info["display"]["resolutions"] = resolutions
        else:
            info["display"]["resolutions"] = None

        _, console_user, _ = _run(["/usr/bin/stat", "-f", "%Su", "/dev/console"], timeout=2.0)
        if console_user:
            info["display"]["console_user"] = console_user

        for app_path, label in (
            ("/Applications/Tailscale.app", "Tailscale.app"),
            ("/Applications/Moonlight.app", "Moonlight.app"),
            ("/Applications/RustDesk.app", "RustDesk.app"),
            ("/Applications/Sunshine.app", "Sunshine.app"),
            ("/Applications/BetterDisplay.app", "BetterDisplay.app"),
            ("/Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver", "BlackHole2ch"),
            ("/Library/Audio/Plug-Ins/HAL/BlackHole16ch.driver", "BlackHole16ch"),
        ):
            if os.path.exists(app_path) and label not in info["installed_remote_tools"]:
                info["installed_remote_tools"].append(label)

        rc_net, net_out, net_err = _run(["/usr/sbin/netstat", "-an", "-p", "tcp"], timeout=3.0)
        watched = {5900, 21115, 21116, 21117, 21118, 21119, 47984, 47989, 47990, 48010}
        if rc_net == 0 and (net_out or not net_err):
            listen_ports = sorted({
                int(m.group(1))
                for ln in net_out.splitlines() if "LISTEN" in ln
                for m in [re.search(r"(?:^|\s)(?:\*|[\d.:a-fA-F%]+)\.(\d+)\s+\*\.\*\s+LISTEN", ln)]
                if m and int(m.group(1)) in watched
            })
            port_5900 = 5900 in listen_ports
        else:
            listen_ports = None
            port_5900 = None

        _, pm_out, _ = _run(["/usr/bin/pmset", "-g"], timeout=2.5)
        pm_cfg = {}
        for k in ("sleep", "displaysleep", "womp", "tcpkeepalive"):
            m = re.search(rf"(?m)^\s*{k}\s+(\d+)\b", pm_out)
            pm_cfg[k] = int(m.group(1)) if m else None

        info["host_posture"] = {
            "listening_remote_tcp_ports": listen_ports,
            "port_5900_listening": port_5900,
            "pmset": pm_cfg,
        }

        rc_if, ifcfg, _ = _run(["/sbin/ifconfig"], timeout=2.5)
        if rc_if == 0:
            info["network"]["has_public_ipv6"] = False
            cur_if = ""
            subnets = {}
            for ln in ifcfg.splitlines():
                if ln and not ln[0].isspace() and ":" in ln:
                    cur_if = ln.split(":", 1)[0]
                else:
                    if "198.18.0." in ln:
                        info["network"]["proxy_tun_detected"] = True
                    m4 = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", ln)
                    if m4 and not cur_if.startswith(("lo", "utun", "gif", "stf", "awdl", "llw")):
                        ip = m4.group(1)
                        prefix = ".".join(ip.split(".")[:3])
                        subnets.setdefault(prefix, []).append(f"{cur_if}:{ip}")
                    if re.search(r"\binet6\s+[23][0-9a-fA-F]{3}:", ln):
                        info["network"]["has_public_ipv6"] = True
            for ifs in subnets.values():
                if len(ifs) > 1:
                    info["network"]["same_subnet_multi_nic"] = True
                    info["warnings"].append(
                        f"检测到同网段多物理网卡并存 ({', '.join(ifs)})，切换时可能触发路由器旧 41641 UDP NAT 锁死。"
                    )

        if listen_ports and info["network"]["has_public_ipv6"]:
            info["warnings"].append(
                f"检测到已监听远程桌面端口 {listen_ports} 且具备公网 IPv6：必须启用 macOS pf 子锚点门禁（com.apple/100.remote_desktop_guard）拦截非私网入站。"
            )
        if pm_cfg.get("sleep") not in (None, 0):
            info["warnings"].append(
                f"当前 macOS 休眠策略 sleep={pm_cfg['sleep']} 分钟：若作为常驻被控端，建议对插电档执行 sudo pmset -c sleep 0 displaysleep 15 womp 1 tcpkeepalive 1 防睡死断联。"
            )
        if rc_hw == 0 and resolutions == [] and "BetterDisplay.app" not in info["installed_remote_tools"]:
            info["warnings"].append(
                "未检测到物理显示器分辨率（无头 Mac mini / 合盖状态）：若需跨平台被控建议安装 BetterDisplay 创建 HiDPI 虚拟屏防降分辨率。"
            )
        return info

    # Linux 分支
    rc_v, virt, _ = _run(["systemd-detect-virt"], timeout=2.0)
    info["virtualization"] = virt if rc_v >= 0 and virt else "unknown"
    _, lspci, _ = _run(["lspci"], timeout=3.0)
    for ln in lspci.splitlines():
        if re.search(r"VGA|3D|Display", ln, re.I):
            info["gpus"].append(ln.split(":", 2)[-1].strip())
    _, nv, _ = _run(["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"], timeout=3.0)
    if nv:
        info["nvidia_smi"] = nv

    uid = os.getuid()
    _, ps_u, _ = _run(["ps", "-u", str(uid), "-o", "args="], timeout=2.0)
    _, ps_all, _ = _run(["ps", "-eo", "args="], timeout=2.0)
    xauth = os.path.expanduser("~/.Xauthority")
    for ln in ps_all.splitlines():
        if "Xorg" in ln and "-auth " in ln:
            cand = ln.split("-auth ", 1)[1].split()[0]
            if os.access(cand, os.R_OK):
                xauth = cand
                break
    env_x = dict(os.environ, DISPLAY=":0")
    if os.path.exists(xauth):
        env_x["XAUTHORITY"] = xauth

    wayland_socks = glob.glob(f"/run/user/{uid}/wayland-*")
    env_sess = os.environ.get("XDG_SESSION_TYPE", "")
    if env_sess in ("x11", "wayland"):
        sess_type = env_sess
    elif wayland_socks and "Xwayland" in ps_u:
        sess_type = "wayland"
    elif "Xorg" in ps_all:
        sess_type = "x11"
    elif wayland_socks:
        sess_type = "wayland"
    else:
        sess_type = "headless"
    info["display"]["session_type"] = sess_type

    _, xrandr, _ = _run(["xrandr", "--current"], env=env_x, timeout=2.5)
    m_cur = re.search(r"current\s+(\d+\s*x\s*\d+)", xrandr)
    if m_cur:
        info["display"]["x11_current"] = m_cur.group(1).replace(" ", "")
    _, xrdb, _ = _run(["xrdb", "-query"], env=env_x, timeout=2.0)
    m_dpi = re.search(r"Xft\.dpi:\s*(\d+)", xrdb)
    if m_dpi:
        info["display"]["xft_dpi"] = int(m_dpi.group(1))

    _, xls, _ = _run(["xlsclients", "-l"], env=env_x, timeout=2.5)
    singletons = [
        app for app in ("WeChat", "chrome", "chromium", "firefox", "code", "antigravity")
        if re.search(app, xls, re.I)
    ]
    if singletons:
        info["display"]["active_singleton_apps_on_x0"] = singletons
        info["warnings"].append(
            f"DISPLAY=:0 正在运行单例应用 ({', '.join(singletons)})：严禁使用 xrdp/TigerVNC:1 新建虚拟会话，也严禁重启 lightdm/gdm3。"
        )

    rc_ip, ip_out, _ = _run(["ip", "-br", "addr"], timeout=2.5)
    if rc_ip == 0:
        has_v6 = bool(re.search(r"\b[23][0-9a-fA-F]{3}:[0-9a-fA-F:]+/\d+", ip_out))
        info["network"]["has_public_ipv6"] = has_v6
        if has_v6:
            info["warnings"].append(
                "检测到全球可路由公网 IPv6 地址：部署 RustDesk/Sunshine 时必须配置 whitelist 与 nftables 端口门禁，防止双栈监听公网裸奔。"
            )

    _, sysctl_cc, _ = _run(["sysctl", "-n", "net.ipv4.tcp_congestion_control"], timeout=2.0)
    _, wmem, _ = _run(["sysctl", "-n", "net.core.wmem_max"], timeout=2.0)
    info["network"]["tcp_congestion_control"] = sysctl_cc
    info["network"]["wmem_max"] = int(wmem) if wmem.isdigit() else wmem
    if sysctl_cc and sysctl_cc != "bbr":
        info["warnings"].append(f"当前拥塞控制为 {sysctl_cc}，建议开启 bbr + fq 并调大 wmem_max/rmem_max 至 32MB。")
    return info
'''

_UNIX_NS: dict[str, Any] = {}
exec(UNIX_PROBE_CORE, _UNIX_NS)


def probe_local() -> dict[str, Any]:
    sys_name = platform.system()
    if sys_name in ("Darwin", "Linux"):
        return _UNIX_NS["collect_unix_host"]()

    # Windows 分支
    info: dict[str, Any] = {
        "os": sys_name,
        "platform": platform.platform(),
        "arch": platform.machine(),
        "gpus": [],
        "display": {},
        "network": {
            "has_public_ipv6": None,
            "same_subnet_multi_nic": False,
            "proxy_tun_detected": False,
        },
        "installed_remote_tools": [t for t in ("tailscale", "rustdesk", "sunshine", "moonlight") if shutil.which(t)],
        "warnings": [],
    }
    _, ps_gpu, _ = run_cmd(
        ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
        timeout=6.0,
    )
    if ps_gpu:
        info["gpus"] = [ln.strip() for ln in ps_gpu.splitlines() if ln.strip()]

    rc_ipcfg, ipcfg, _ = run_cmd(["ipconfig"], timeout=4.0)
    if rc_ipcfg == 0:
        has_v6 = bool(re.search(r"\b[23][0-9a-fA-F]{3}:[0-9a-fA-F:]+\b", ipcfg))
        info["network"]["has_public_ipv6"] = has_v6
        if has_v6:
            info["warnings"].append(
                "检测到 Windows 主机具有公网 IPv6：必须确保 origin_web_ui_allowed = lan 并配置防火墙私网白名单。"
            )

    _, excl_udp, _ = run_cmd(["netsh", "int", "ipv4", "show", "excludedportrange", "protocol=udp"])
    _, excl_tcp, _ = run_cmd(["netsh", "int", "ipv4", "show", "excludedportrange", "protocol=tcp"])
    all_ranges = _parse_win_port_ranges(excl_udp) + _parse_win_port_ranges(excl_tcp)
    if _ranges_overlap(all_ranges, 47984, 48010) or _ranges_overlap(all_ranges, 49152, 65535):
        info["warnings"].append(
            "检测到 Windows 动态保留端口覆盖默认串流区或 49152+：请将 Apollo 固定在 39200 端口族。"
        )
    hit_39200 = _ranges_overlap(all_ranges, 39195, 39226)
    if hit_39200:
        info["warnings"].append(f"警告：39200 端口族存在保留区间重叠 {hit_39200}，请更换空闲低位端口段！")
    return info


REMOTE_PROBE_SNIPPET = (
    "python3 - << 'PY'\nimport json\n"
    + UNIX_PROBE_CORE
    + "\nprint('JSON_RESULT:' + json.dumps(collect_unix_host(), ensure_ascii=False))\nPY\n"
)


def _measure_ssh_upload(ssh_target: str, ssh_host_override: str | None, seconds: float) -> float | None:
    """跨平台（兼容 Windows/macOS/Linux 管道）SSH 3 秒吞吐测速。"""
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
    if ssh_host_override:
        cmd.extend(["-o", f"HostName={ssh_host_override}"])
    cmd.extend(["--", ssh_target, "head -c 50000000 /dev/urandom"])

    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except Exception:
        return None

    state = {"total": 0}
    stop_flag = threading.Event()

    def _drain() -> None:
        assert p.stdout is not None
        try:
            while not stop_flag.is_set():
                chunk = p.stdout.read(65536)
                if not chunk:
                    break
                state["total"] += len(chunk)
        except Exception:
            pass

    t0 = time.monotonic()
    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    try:
        reader.join(timeout=max(0.2, seconds))
    finally:
        stop_flag.set()
        if p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass
        try:
            p.wait(timeout=2)
        except Exception:
            pass
        reader.join(timeout=0.5)

    dt = max(0.05, time.monotonic() - t0)
    if state["total"] == 0:
        return None
    return round(state["total"] * 8.0 / dt / 1e6, 2)


def probe_remote(ssh_target: str, tailscale_ip: str | None, measure_seconds: float = 3.0) -> tuple[int, dict[str, Any]]:
    safe_target = validate_ssh_target(ssh_target)
    out: dict[str, Any] = {"local": probe_local(), "remote_host": safe_target}

    if not shutil.which("ssh"):
        out["remote_error"] = "本机未找到 ssh 客户端"
        return 1, out

    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--", safe_target, REMOTE_PROBE_SNIPPET],
            capture_output=True, text=True, timeout=22
        )
    except subprocess.TimeoutExpired:
        out["remote_error"] = "远端 SSH 探针超时 (22s)"
        return 1, out

    marker_line = next((ln for ln in reversed((r.stdout or "").splitlines()) if ln.startswith("JSON_RESULT:")), "")
    if r.returncode != 0 or not marker_line:
        out["remote_error"] = (r.stderr or r.stdout or "SSH 连接或远端 Python 3 执行失败（若远端为全新 macOS 请先执行 xcode-select --install）").strip()
        return 1, out

    out["remote"] = json.loads(marker_line[len("JSON_RESULT:"):])

    if tailscale_ip:
        ts_candidates = [
            shutil.which("tailscale") or "",
            "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
            r"C:\Program Files\Tailscale\tailscale.exe",
        ]
        ts_bin = next((p for p in ts_candidates if p and os.path.exists(p)), "")
        if ts_bin:
            _, ping_out, _ = run_cmd([ts_bin, "ping", "-c", "4", "--timeout=2s", tailscale_ip], timeout=10.0)
            out["tailscale_ping"] = ping_out

    if measure_seconds > 0:
        try:
            mbps = _measure_ssh_upload(safe_target, tailscale_ip, measure_seconds)
        except Exception:
            mbps = None
        if mbps is not None:
            out["measured_host_upload_mbps"] = mbps
            out["recommended_moonlight_bitrate_kbps"] = int(max(3000, min(80000, round(mbps * 0.65) * 1000)))
        else:
            out["speedtest_warning"] = "上行测速未返回有效数据，请检查 SSH 目标与 HostName 连通性"

    return 0, out


def main() -> int:
    ap = argparse.ArgumentParser(description="远程桌面与串流跨平台只读前置探针（支持 macOS / Linux / Windows）")
    sub = ap.add_subparsers(dest="mode", required=True)

    p_loc = sub.add_parser("local", help="仅探测当前本机硬件、显示会话、休眠门禁与网络状态")
    p_loc.add_argument("--anonymize", action="store_true", help="自动脱敏输出中的 IP、IPv6 与主机/用户标识")

    p_rem = sub.add_parser("remote", help="探测本机与 SSH 远端主机（Linux / macOS），并测试真实上行带宽")
    p_rem.add_argument("ssh_target", help="SSH 别名或 user@host（不可由 '-' 开头）")
    p_rem.add_argument("--tailscale-ip", help="被控端 Tailscale IP（如 100.64.0.10，测速将锁定该路径）")
    p_rem.add_argument("--skip-speedtest", action="store_true", help="跳过 3 秒真实上行吞吐测速")
    p_rem.add_argument("--anonymize", action="store_true", help="自动脱敏输出中的 IP、IPv6 与主机/用户标识")

    args = ap.parse_args()
    try:
        if args.mode == "local":
            rc, data = 0, probe_local()
        else:
            rc, data = probe_remote(
                args.ssh_target,
                args.tailscale_ip,
                measure_seconds=0.0 if args.skip_speedtest else 3.0,
            )
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    if args.anonymize:
        data = mask_sensitive(data)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
