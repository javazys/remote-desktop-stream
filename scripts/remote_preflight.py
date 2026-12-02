#!/usr/bin/env python3
"""
跨平台（macOS / Linux / Windows）远程桌面与串流只读前置探针。
零第三方依赖（仅使用 Python 3 标准库，兼容 Python 3.9+）。

探测范围：
1. 系统、架构、虚拟化类型（物理主机 vs 云虚拟机）
2. 显卡与硬件编解码条件（NVIDIA NVENC / Apple Silicon / AMD / Intel）
3. 活跃桌面会话（:0 X11 / Wayland）、单例 GUI 窗口、分辨率与 HiDPI 缩放（Xft.dpi）
4. 全球可路由公网 IPv6 风险与 Windows 动态保留端口区间冲突
5. 远端主机 SSH 探针、Tailscale 路径探测（P2P 直连 vs DERP 中继）与受控上行吞吐测速
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import select
import shutil
import subprocess
import sys
import time
from typing import Any


def validate_ssh_target(target: str) -> str:
    t = target.strip()
    if not t or t.startswith("-"):
        raise ValueError(f"非法的 SSH 目标参数: {target!r}")
    return t


def run_cmd(cmd: list[str], timeout: float = 4.0, env: dict[str, str] | None = None) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout or "").strip()
    except Exception:
        return -1, ""


def mask_sensitive(data: Any) -> Any:
    if isinstance(data, dict):
        out = {}
        for k, v in data.items():
            if k == "remote_host" and isinstance(v, str):
                out[k] = "<SSH_TARGET>"
            else:
                out[k] = mask_sensitive(v)
        return out
    if isinstance(data, list):
        return [mask_sensitive(x) for x in data]
    if not isinstance(data, str):
        return data

    text = re.sub(r"\b[A-Za-z0-9._-]+@[A-Za-z0-9.-]+\b", "<USER>@<HOST>", data)

    def _ipv4_sub(m: re.Match[str]) -> str:
        ip = m.group(0)
        if ip.startswith(("127.", "0.")):
            return ip
        if ip.startswith(("10.", "192.168.", "172.")):
            parts = ip.split(".")
            return f"{parts[0]}.{parts[1]}.x.x"
        if ip.startswith("100."):
            return "100.64.x.x"
        parts = ip.split(".")
        return f"{parts[0]}.{parts[1]}.*.*"

    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", _ipv4_sub, text)
    # 脱敏所有 IPv6（含 GUA 2000::/3、Tailscale fd7a:、ULA fc00::/7、Link-Local fe80::/10）
    text = re.sub(
        r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{0,4}\b",
        lambda m: (m.group(0).split(":", 1)[0] + ":xxxx::*") if ":" in m.group(0) else m.group(0),
        text,
    )
    return text


def _parse_win_port_ranges(output: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for line in output.splitlines():
        m = re.match(r"^\s*(\d+)\s+(\d+)", line)
        if m:
            ranges.append((int(m.group(1)), int(m.group(2))))
    return ranges


def _ranges_overlap(ranges: list[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    return [(a, b) for a, b in ranges if a <= end and b >= start]


def probe_local() -> dict[str, Any]:
    sys_name = platform.system()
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
        "installed_remote_tools": [],
        "warnings": [],
    }

    for tool in ("tailscale", "rustdesk", "sunshine", "moonlight", "xrdp", "vncserver", "x11vnc"):
        if shutil.which(tool):
            info["installed_remote_tools"].append(tool)

    if sys_name == "Darwin":
        _, hw = run_cmd(["/usr/sbin/system_profiler", "SPHardwareDataType", "SPDisplaysDataType"], timeout=6.0)
        for line in hw.splitlines():
            s = line.strip()
            if s.startswith(("Chip:", "Processor Name:")):
                info["gpus"].append(s.split(":", 1)[1].strip())
            elif s.startswith("Resolution:"):
                info["display"].setdefault("resolutions", []).append(s.split(":", 1)[1].strip())
        for app_path, label in (
            ("/Applications/Moonlight.app", "Moonlight.app"),
            ("/Applications/RustDesk.app", "RustDesk.app"),
        ):
            if os.path.exists(app_path):
                info["installed_remote_tools"].append(label)

        rc_if, ifcfg = run_cmd(["/sbin/ifconfig"])
        if rc_if == 0:
            info["network"]["has_public_ipv6"] = False
            cur_if = ""
            subnets: dict[str, list[str]] = {}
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

    elif sys_name == "Linux":
        rc_v, virt = run_cmd(["systemd-detect-virt"])
        info["virtualization"] = virt if rc_v >= 0 and virt else "unknown"
        _, lspci = run_cmd(["lspci"])
        for ln in lspci.splitlines():
            if re.search(r"VGA|3D|Display", ln, re.I):
                info["gpus"].append(ln.split(":", 2)[-1].strip())
        _, nv = run_cmd(["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"])
        if nv:
            info["nvidia_smi"] = nv

        # 动态解析活跃 Xorg 的 XAUTHORITY（兼容 LightDM / GDM / SDDM）
        _, ps_x = run_cmd(["ps", "-eo", "args"])
        xauth = os.path.expanduser("~/.Xauthority")
        for ln in ps_x.splitlines():
            if "Xorg" in ln and "-auth " in ln:
                cand = ln.split("-auth ", 1)[1].split()[0]
                if os.access(cand, os.R_OK):
                    xauth = cand
                    break
        env_x = dict(os.environ, DISPLAY=":0")
        if os.path.exists(xauth):
            env_x["XAUTHORITY"] = xauth

        info["display"]["session_type"] = os.environ.get("XDG_SESSION_TYPE", "")
        _, xrandr = run_cmd(["xrandr", "--current"], env=env_x)
        m_cur = re.search(r"current\s+(\d+\s*x\s*\d+)", xrandr)
        if m_cur:
            info["display"]["x11_current"] = m_cur.group(1).replace(" ", "")
        _, xrdb = run_cmd(["xrdb", "-query"], env=env_x)
        m_dpi = re.search(r"Xft\.dpi:\s*(\d+)", xrdb)
        if m_dpi:
            info["display"]["xft_dpi"] = int(m_dpi.group(1))

        _, xls = run_cmd(["xlsclients", "-l"], env=env_x)
        singletons = [
            app for app in ("WeChat", "chrome", "chromium", "firefox", "code", "antigravity")
            if re.search(app, xls, re.I)
        ]
        if singletons:
            info["display"]["active_singleton_apps_on_x0"] = singletons
            info["warnings"].append(
                f"DISPLAY=:0 正在运行单例应用 ({', '.join(singletons)})：严禁使用 xrdp/TigerVNC:1 新建虚拟会话，也严禁重启 lightdm/gdm3。"
            )

        rc_ip, ip_out = run_cmd(["ip", "-br", "addr"])
        if rc_ip == 0:
            has_v6 = bool(re.search(r"\b[23][0-9a-fA-F]{3}:[0-9a-fA-F:]+/\d+", ip_out))
            info["network"]["has_public_ipv6"] = has_v6
            if has_v6:
                info["warnings"].append(
                    "检测到全球可路由公网 IPv6 地址：部署 RustDesk/Sunshine 时必须配置 whitelist 与 nftables 端口门禁，防止双栈监听公网裸奔。"
                )

        _, sysctl_cc = run_cmd(["sysctl", "-n", "net.ipv4.tcp_congestion_control"])
        _, wmem = run_cmd(["sysctl", "-n", "net.core.wmem_max"])
        info["network"]["tcp_congestion_control"] = sysctl_cc
        info["network"]["wmem_max"] = int(wmem) if wmem.isdigit() else wmem
        if sysctl_cc and sysctl_cc != "bbr":
            info["warnings"].append(f"当前拥塞控制为 {sysctl_cc}，建议开启 bbr + fq 并调大 wmem_max/rmem_max 至 32MB。")

    elif sys_name == "Windows":
        _, ps_gpu = run_cmd(
            ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
            timeout=6.0,
        )
        if ps_gpu:
            info["gpus"] = [ln.strip() for ln in ps_gpu.splitlines() if ln.strip()]

        rc_ipcfg, ipcfg = run_cmd(["ipconfig"], timeout=4.0)
        if rc_ipcfg == 0:
            has_v6 = bool(re.search(r"\b[23][0-9a-fA-F]{3}:[0-9a-fA-F:]+\b", ipcfg))
            info["network"]["has_public_ipv6"] = has_v6
            if has_v6:
                info["warnings"].append(
                    "检测到 Windows 主机具有公网 IPv6：必须确保 origin_web_ui_allowed = lan 并配置防火墙私网白名单。"
                )

        _, excl_udp = run_cmd(["netsh", "int", "ipv4", "show", "excludedportrange", "protocol=udp"])
        _, excl_tcp = run_cmd(["netsh", "int", "ipv4", "show", "excludedportrange", "protocol=tcp"])
        all_ranges = _parse_win_port_ranges(excl_udp) + _parse_win_port_ranges(excl_tcp)
        if _ranges_overlap(all_ranges, 47984, 48010) or _ranges_overlap(all_ranges, 49152, 65535):
            info["warnings"].append(
                "检测到 Windows 动态保留端口覆盖默认串流区或 49152+：请将 Apollo 固定在 39200 端口族。"
            )
        hit_39200 = _ranges_overlap(all_ranges, 39195, 39226)
        if hit_39200:
            info["warnings"].append(f"警告：39200 端口族存在保留区间重叠 {hit_39200}，请更换空闲低位端口段！")

    return info


REMOTE_PROBE_SNIPPET = r'''
python3 - << 'PY'
import json, os, platform, re, shutil, subprocess

def run(cmd, env=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=4, env=env)
        return r.returncode, (r.stdout or "").strip()
    except Exception:
        return -1, ""

_, ps_out = run(["ps", "-eo", "args"])
xauth = os.path.expanduser("~/.Xauthority")
for ln in ps_out.splitlines():
    if "Xorg" in ln and "-auth " in ln:
        cand = ln.split("-auth ", 1)[1].split()[0]
        if os.access(cand, os.R_OK):
            xauth = cand
            break
env_x = dict(os.environ, DISPLAY=":0")
if os.path.exists(xauth):
    env_x["XAUTHORITY"] = xauth

rc_v, virt = run(["systemd-detect-virt"])
_, nv = run(["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"])
rc_ip, ip_out = run(["ip", "-br", "addr"])
_, bbr = run(["sysctl", "-n", "net.ipv4.tcp_congestion_control"])
_, wmem = run(["sysctl", "-n", "net.core.wmem_max"])
_, xr = run(["xrandr", "--current"], env=env_x)
_, xd = run(["xrdb", "-query"], env=env_x)
_, xls = run(["xlsclients", "-l"], env=env_x)

singletons = [a for a in ("WeChat", "chrome", "chromium", "firefox", "code", "antigravity") if re.search(a, xls, re.I)]
m_res = re.search(r"current\s+(\d+\s*x\s*\d+)", xr)
m_dpi = re.search(r"Xft\.dpi:\s*(\d+)", xd)

res = {
    "os": platform.platform(),
    "virt": virt if rc_v >= 0 and virt else "unknown",
    "nvidia": nv,
    "x11_res": m_res.group(1).replace(" ", "") if m_res else "",
    "xft_dpi": int(m_dpi.group(1)) if m_dpi else None,
    "active_singleton_apps_on_x0": singletons,
    "has_public_ipv6": bool(re.search(r"\b[23][0-9a-fA-F]{3}:[0-9a-fA-F:]+/\d+", ip_out)) if rc_ip == 0 else None,
    "bbr": bbr,
    "wmem_max": int(wmem) if wmem.isdigit() else wmem,
    "tools": [t for t in ("tailscale", "rustdesk", "sunshine", "xclip") if shutil.which(t)],
}
print("JSON_RESULT:" + json.dumps(res, ensure_ascii=False))
PY
'''


def _measure_ssh_upload(ssh_target: str, ssh_host_override: str | None, seconds: float) -> float | None:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
    if ssh_host_override:
        cmd.extend(["-o", f"HostName={ssh_host_override}"])
    cmd.extend(["--", ssh_target, "head -c 50000000 /dev/urandom"])

    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except Exception:
        return None

    total = 0
    t0 = time.monotonic()
    deadline = t0 + seconds
    try:
        assert p.stdout is not None
        fd = p.stdout.fileno()
        os.set_blocking(fd, False)
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            rlist, _, _ = select.select([fd], [], [], min(0.25, rem))
            if not rlist:
                if p.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                continue
            if not chunk:
                break
            total += len(chunk)
    finally:
        if p.poll() is None:
            p.kill()
        try:
            p.wait(timeout=2)
        except Exception:
            pass

    dt = max(0.05, time.monotonic() - t0)
    if total == 0:
        return None
    return round(total * 8.0 / dt / 1e6, 2)


def probe_remote(ssh_target: str, tailscale_ip: str | None, measure_seconds: float = 3.0) -> tuple[int, dict[str, Any]]:
    safe_target = validate_ssh_target(ssh_target)
    out: dict[str, Any] = {"local": probe_local(), "remote_host": safe_target}

    if not shutil.which("ssh"):
        out["remote_error"] = "本机未找到 ssh 客户端"
        return 1, out

    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--", safe_target, REMOTE_PROBE_SNIPPET],
            capture_output=True, text=True, timeout=12
        )
    except subprocess.TimeoutExpired:
        out["remote_error"] = "远端 SSH 探针超时 (12s)"
        return 1, out

    marker_line = next((ln for ln in reversed((r.stdout or "").splitlines()) if ln.startswith("JSON_RESULT:")), "")
    if r.returncode != 0 or not marker_line:
        out["remote_error"] = (r.stderr or r.stdout or "SSH 连接或远端 Python 执行失败").strip()
        return 1, out

    out["remote"] = json.loads(marker_line[len("JSON_RESULT:"):])

    if tailscale_ip:
        ts_bin = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
        if os.path.exists(ts_bin):
            _, ping_out = run_cmd([ts_bin, "ping", "-c", "4", "--timeout=2s", tailscale_ip], timeout=10.0)
            out["tailscale_ping"] = ping_out

    if measure_seconds > 0:
        # 若指定了 --tailscale-ip，强制在 Tailscale 路径上测速，避免 SSH 别名走局域网导致高估外网码率
        mbps = _measure_ssh_upload(safe_target, tailscale_ip, measure_seconds)
        if mbps is not None:
            out["measured_host_upload_mbps"] = mbps
            out["recommended_moonlight_bitrate_kbps"] = int(max(3000, min(80000, round(mbps * 0.65) * 1000)))
        else:
            out["speedtest_warning"] = "上行测速未返回有效数据，请检查 SSH 目标与 HostName 连通性"

    return 0, out


def main() -> int:
    ap = argparse.ArgumentParser(description="远程桌面与串流跨平台只读前置探针")
    sub = ap.add_subparsers(dest="mode", required=True)

    p_loc = sub.add_parser("local", help="仅探测当前本机硬件、显示会话与网络状态")
    p_loc.add_argument("--anonymize", action="store_true", help="自动脱敏输出中的 IP、IPv6 与主机标识")

    p_rem = sub.add_parser("remote", help="探测本机与 SSH 远端主机，并测试真实上行带宽")
    p_rem.add_argument("ssh_target", help="SSH 别名或 user@host（不可由 '-' 开头）")
    p_rem.add_argument("--tailscale-ip", help="被控端 Tailscale IP（如 100.64.0.10，测速将锁定该路径）")
    p_rem.add_argument("--skip-speedtest", action="store_true", help="跳过 3 秒真实上行吞吐测速")
    p_rem.add_argument("--anonymize", action="store_true", help="自动脱敏输出中的 IP、IPv6 与主机标识")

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
