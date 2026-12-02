# Linux 物理独显主机（Ubuntu / Mint / Debian）完全体部署手册

> **适用范围**：运行 X11 桌面（`DISPLAY=:0`，如 Cinnamon / GNOME on Xorg / XFCE / KDE X11）的 Linux 工作站。  
> - **NVIDIA 独显主机**：采用原厂 `capture = nvfbc` + `encoder = nvenc` + `nvidia-settings CurrentMetaMode` 动态视口。  
> - **AMD / Intel 核显或独显主机**：改用 `capture = kms`（或 `x11`）+ `encoder = vaapi`，动态分辨率改用标准 `xrandr --output <OUT> --mode <WxH>`。

---

## 1. 前置检查与先立防火墙门禁（防公网 IPv6 裸奔）

1. **严禁新建独立虚拟桌面会话**：若 `:0` 上已登录运行微信、Chrome、IDE 等单例应用，`xrdp`、`TigerVNC :1`、`ThinLinc` 会新开空会话且触发单例锁报错。必须使用直接挂接 `:0` 的 **RustDesk** 与 **Sunshine**。
2. **Wayland 建议切回 X11**：Ubuntu GDM3 若跑在 Wayland 下，建议在 `/etc/gdm3/custom.conf` 设 `WaylandEnable=false`；LightDM 默认即为 X11，确认 `/etc/lightdm/lightdm.conf` 已开 `autologin-user=<用户名>` 防重启卡登录框。
3. **解除默认音频静音**：
   ```bash
   XDG_RUNTIME_DIR=/run/user/$(id -u) wpctl set-mute @DEFAULT_AUDIO_SINK@ 0
   ```
4. **⭐ 第一步先立独立 `nftables` 内核门禁（在启动任何远程监听端口之前执行！）**：
   装有 Docker 的 Linux 主机切勿粗暴开启 `ufw` 破坏容器转发链；先创建独立 `inet` 表，确保后续 RustDesk/Sunshine 启动瞬间即受私网隔离保护：
   ```bash
   sudo tee /etc/nftables-remote-guard.conf >/dev/null <<'EOF'
   table inet remote_desktop_guard
   delete table inet remote_desktop_guard
   table inet remote_desktop_guard {
       chain input {
           type filter hook input priority -10; policy accept;
           iifname { "lo", "tailscale0" } accept
           ip saddr { 100.64.0.0/10, 192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12 } accept
           ip6 saddr { ::1, fd7a:115c:a1e0::/48 } accept
           tcp dport { 21115-21119, 47984, 47989, 47990, 48010 } drop
           udp dport { 21115-21119, 47998-48000, 48002, 48010 } drop
       }
   }
   EOF

   sudo tee /etc/systemd/system/remote-desktop-guard.service >/dev/null <<'EOF'
   [Unit]
   Description=Restrict RustDesk and Sunshine ports to Tailscale and Private LAN
   DefaultDependencies=no
   Before=network.target
   After=systemd-modules-load.service nftables.service

   [Service]
   Type=oneshot
   ExecStart=/usr/sbin/nft -f /etc/nftables-remote-guard.conf
   ExecReload=/usr/sbin/nft -f /etc/nftables-remote-guard.conf
   ExecStop=/usr/sbin/nft delete table inet remote_desktop_guard
   RemainAfterExit=yes

   [Install]
   WantedBy=multi-user.target
   EOF

   sudo systemctl daemon-reload
   sudo systemctl enable --now remote-desktop-guard.service
   ```

---

## 2. 部署调优版 RustDesk（`21118` 私网直连 + NVENC 硬编 + `whitelist`）

> **注意**：RustDesk 白名单在 `RustDesk2.toml` `[options]` 中的真实键名为 **`whitelist`**（而非 `ip-whitelist`）；写入普通桌面用户目录时须降权为目标用户执行，防止符号链接越权覆盖。

```bash
# 1. 下载并安装最新 amd64 deb 包（以及剪贴板同步所需的 xclip）
curl -fL -o /tmp/rustdesk.deb \
  https://github.com/rustdesk/rustdesk/releases/download/1.5.3/rustdesk-1.5.3-x86_64.deb
sudo apt-get update && sudo apt-get install -y /tmp/rustdesk.deb xclip
rm -f /tmp/rustdesk.deb

# 2. 停止服务，安全更新 [options] 节（保留文件内其他 TOML 表不丢失）
sudo systemctl stop rustdesk

update_rd_toml() {
  python3 - "$1" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
p.parent.mkdir(parents=True, exist_ok=True)
txt = p.read_text(encoding="utf-8") if p.exists() else ""
desired = {
    "direct-server": "Y",
    "direct-access-port": "21118",
    "enable-hwcodec": "Y",
    "av1-test": "Y",
    "verification-method": "use-both-passwords",
    "approve-mode": "password",
    "whitelist": "100.64.0.0/10,fd7a:115c:a1e0::/48,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,127.0.0.1,::1",
}
m = re.search(r"(?m)^\[options\]\s*$", txt)
if not m:
    block = "\n[options]\n" + "\n".join(f"{k} = '{v}'" for k, v in desired.items()) + "\n"
    p.write_text(txt.rstrip() + block, encoding="utf-8")
else:
    next_sec = re.search(r"(?m)^\[[^\]]+\]\s*$", txt[m.end():])
    end_idx = m.end() + next_sec.start() if next_sec else len(txt)
    body = txt[m.end():end_idx]
    kept = [
        ln for ln in body.splitlines()
        if ln.strip() and not any(ln.strip().startswith((k + " ", k + "=")) for k in desired)
    ]
    for k, v in desired.items():
        kept.append(f"{k} = '{v}'")
    p.write_text(txt[:m.end()] + "\n" + "\n".join(kept) + "\n\n" + txt[end_idx:].lstrip(), encoding="utf-8")
PY
}

sudo bash -c "$(declare -f update_rd_toml); update_rd_toml /root/.config/rustdesk/RustDesk2.toml"
update_rd_toml "$HOME/.config/rustdesk/RustDesk2.toml"

sudo systemctl enable --now rustdesk

# 3. 交互式免回显读取密码设置（避免明文密码进入 ~/.bash_history）
read -rsp "输入要设置的 RustDesk 永久连接密码: " RD_PASS && echo
sudo rustdesk --password "$RD_PASS"
unset RD_PASS
sudo install -o "$USER" -g "$USER" -m 0600 /root/.config/rustdesk/RustDesk.toml "$HOME/.config/rustdesk/RustDesk.toml"
```

---

## 3. 部署完全体 Sunshine（NVIDIA `NvFBC` + 动态视口切屏 + 自启保障）

> **四条关键避坑**：
> 1. 官方仓库已迁至 **`SunshineStream/Sunshine`**（按发行版选包，如 Linux Mint 22 / Ubuntu 24.04 选 `ubuntu24.04_amd64.deb`）。
> 2. **X11 + NVIDIA 专有驱动切勿写 `capture = kms`**：Xorg 独占 Master 时 `kms` 无法枚举平面；NVIDIA 550–595+ 原厂驱动直接用 **`capture = nvfbc`** 显存直抓零拷贝最快。
> 3. **NVIDIA X11 切非 EDID 分辨率（如 `3024×1890` / `2560×1600` 16:10）**：用 **`nvidia-settings CurrentMetaMode` 的 `ViewPortIn`** 缩放视口，且控制端连接时加上 `--quit-after`（退出串流时结束当前虚拟应用），确保断开瞬间触发 `undo` 秒还原物理 4K（同时在 `Desktop (原生 4K)` 入口配置 `restore` 兜底）。
> 4. **Cinnamon / XFCE 自启暗坑**：此类桌面不拉起 `graphical-session.target`，必须配置 `~/.config/autostart/sunshine-host.desktop` 登录自启。

```bash
# 1. 自动解析并下载最新 Ubuntu 24.04 官方 deb 包安装（其他版本将 ubuntu24.04 替换为对应发行版标识）
SUN_URL=$(curl -sSL https://api.github.com/repos/SunshineStream/Sunshine/releases/latest | python3 -c '
import sys, json
for a in json.load(sys.stdin).get("assets", []):
    if "ubuntu24.04_amd64.deb" in a["name"]:
        print(a["browser_download_url"]); break
')
curl -fL -o /tmp/sunshine.deb "$SUN_URL"
sudo apt-get install -y /tmp/sunshine.deb
rm -f /tmp/sunshine.deb

# 2. 创建 NVIDIA 动态视口切换与还原脚本（备份已有配置不盲目破坏）
mkdir -p ~/.local/bin ~/.config/sunshine ~/.config/autostart

cat > ~/.local/bin/sunshine-display-mode.sh <<'EOF'
#!/usr/bin/env bash
export DISPLAY=:0
export XAUTHORITY="$HOME/.Xauthority"

# 按 xrandr 实际主屏原生分辨率填写（单屏常见 3840x2160 或 2560x1440）
NATIVE="3840x2160"
MODE="${1:-restore}"

if [ "$MODE" = "client" ]; then
  W="${SUNSHINE_CLIENT_WIDTH:-2560}"
  H="${SUNSHINE_CLIENT_HEIGHT:-1600}"
  if [ "$W" -ge 1280 ] && [ "$W" -le 4096 ] && [ "$H" -ge 720 ] && [ "$H" -le 2560 ]; then
    nvidia-settings --assign CurrentMetaMode="DPY-0: nvidia-auto-select @${W}x${H} +0+0 {ViewPortIn=${W}x${H}, ViewPortOut=${NATIVE}+0+0}" >/dev/null 2>&1
  fi
else
  nvidia-settings --assign CurrentMetaMode="DPY-0: nvidia-auto-select @${NATIVE} +0+0 {ViewPortIn=${NATIVE}, ViewPortOut=${NATIVE}+0+0}" >/dev/null 2>&1
fi
EOF
chmod +x ~/.local/bin/sunshine-display-mode.sh

# 3. 写入高画质 NVENC 配置（如已有配置先备份）
[ -f ~/.config/sunshine/sunshine.conf ] && cp -a ~/.config/sunshine/sunshine.conf ~/.config/sunshine/sunshine.conf.bak
cat > ~/.config/sunshine/sunshine.conf <<'EOF'
sunshine_name = linux-host
capture = nvfbc
encoder = nvenc
nvenc_preset = 4
nvenc_twopass = quarter_res
hevc_mode = 2
av1_mode = 0
origin_web_ui_allowed = lan
upnp = disabled
min_log_level = info
EOF

# 4. 配置双入口 apps.json（如已有自定义应用建议合并，此处先留备份）
[ -f ~/.config/sunshine/apps.json ] && cp -a ~/.config/sunshine/apps.json ~/.config/sunshine/apps.json.bak
cat > ~/.config/sunshine/apps.json <<EOF
{
  "env": {
    "PATH": "\$(PATH):\$(HOME)/.local/bin"
  },
  "apps": [
    {
      "name": "Desktop (自适应满屏)",
      "output": "",
      "prep-cmd": [
        {
          "do": "$HOME/.local/bin/sunshine-display-mode.sh client",
          "undo": "$HOME/.local/bin/sunshine-display-mode.sh restore"
        }
      ],
      "exclude-global-prep-cmd": "false",
      "auto-detach": "true"
    },
    {
      "name": "Desktop (原生 4K)",
      "output": "",
      "prep-cmd": [
        {
          "do": "$HOME/.local/bin/sunshine-display-mode.sh restore"
        }
      ],
      "exclude-global-prep-cmd": "false",
      "auto-detach": "true"
    }
  ]
}
EOF

# 5. 免回显设置 WebUI 管理员口令（防留历史记录；注意 CLI 设密瞬间在单机 ps 可见，多人共用主机建议改走 https://localhost:47990 网页初始化）
read -rsp "输入要设置的 Sunshine WebUI 管理密码: " SUN_PASS && echo
sunshine --creds admin "$SUN_PASS"
unset SUN_PASS
chmod 600 ~/.config/sunshine/sunshine_state.json 2>/dev/null || true

# 6. 配置 XDG 桌面登录自动拉起（兼容 GNOME/KDE/Cinnamon/XFCE）
cat > ~/.config/autostart/sunshine-host.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Sunshine Stream Host
Exec=/usr/bin/systemctl --user start app-dev.lizardbyte.app.Sunshine.service
Terminal=false
Hidden=false
X-GNOME-Autostart-enabled=true
EOF

systemctl --user daemon-reload
systemctl --user enable --now app-dev.lizardbyte.app.Sunshine.service
```

---

## 4. 非交互 SSH `PATH` 补丁与常见清理

- **修复 `ssh <SSH_HOST> <cmd>` 报 `command not found`**：Ubuntu/Mint `~/.bashrc` 非交互提前 `return` 导致不加载 `~/.local/bin` 工具，可将常用 CLI 软链至 `/usr/local/bin/`。
- **常见冗余清理**：打通私网直连后可 `sudo systemctl disable --now runsunloginclient.service` 停用高 CPU 商业远控守护；Linux Mint 装机遗留报错 `casper-md5check.service` 可 `sudo systemctl disable casper-md5check && sudo systemctl reset-failed`。
