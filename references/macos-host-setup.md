# macOS 被控主机（Mac mini / Mac Studio / MacBook）完全体部署手册

> **适用范围**：将 Apple Silicon（M1 及后续芯片）或 Intel Mac 作为**常驻远程被控主机（Host）**，供另一台 Mac、Windows、Linux 或手机（iOS / Android）跨网段毫秒级远程接管。

---

## 0. 第一步先分流：主控端生态决定最优方案（切忌盲装多余轮子）

与 Linux/Windows 不同，macOS 被控端的最佳路线取决于**控制端设备类型**与**使用约束**：

| 控制端设备 | 首选方案 | 核心特性与边界约束 |
| :--- | :--- | :--- |
| **另一台 Apple Silicon Mac**（Mac 控 Mac） | **macOS 原生「屏幕共享 · 高性能模式（High Performance Mode）」+ Tailscale** | macOS Sonoma 14+ 原生硬件编解码：支持 **60fps 低延迟、`4:4:4` 色彩、HDR 参考模式、最多 2 块最高 4K 自适应虚拟显示器（免装第三方虚拟屏）、原生双向剪贴板/传文件/音频**。<br>**官方硬约束**：会话期间被控端物理屏幕自动置黑防窥（本机无法同时操作）、单机同时仅限 1 路高性能会话、单 4K 屏官方建议带宽 ≥ 75 Mbps。 |
| **Windows / Linux / iOS / Android 日常办公控 Mac** | **`RustDesk`（`21118` 私网 IP 直连 + `whitelist` + `HEVC / I444`）** | 跨平台窗口化随手控、双向剪贴板、文件互传、手机应急点按最稳，被控端物理屏幕可保持正常亮屏协作。 |
| **Windows / Linux / 平板 60–120fps 全屏丝滑串流控 Mac** | **`Sunshine for macOS`（`VideoToolbox` HEVC 硬编 + `BlackHole 2ch` 内录 + `BetterDisplay` 虚拟屏）+ `Moonlight`** | 跨生态全屏高刷、手柄/游戏/剪辑预览延迟最低；配合本仓库 `smart_moonlight.py` 挂载单连接 SSH 中文双向剪贴板桥。 |

---

## 1. 前置铁律：先立 `pf` 私网门禁 + 插电防休眠 + 无头虚拟屏

### 1.1 先启用 macOS `pf` 子锚点防火墙门禁（拦截非私网入站 & 绝不旁路系统规则）
家庭或办公宽带下的 Mac 普遍拥有全球可路由公网 IPv6（`240e::` / `2408::` 等），一旦开启「远程登录 SSH（`22`）」、「屏幕共享（`5900`）」、「RustDesk（`21118`）」或「Sunshine（`47989`）」双栈监听，端口会直接暴露在公网 IPv6 上。

**三条 macOS 专属避坑**：
1. **Tailscale 在 macOS 上是动态 `utunX`（无固定 `tailscale0` 网卡名）**，门禁规则须按受信任源网段表 `<remote_trusted>`（`100.64.0.0/10`、`fd7a:115c:a1e0::/48` 及 RFC1918 私网）匹配。
2. **严禁直接运行 `sudo pfctl -f 自定义文件` 覆盖主规则集**：这会冲掉 `/etc/pf.conf` 默认挂载的 `com.apple/*` 系统锚点（导致 AirDrop 与系统防火墙失效）。标准做法是将规则加载进 **`com.apple/100.remote_desktop_guard` 子锚点**。
3. **子锚点只写 `! <remote_trusted>` 丢弃规则（不写 `pass in quick`）**：在 macOS `pf` 中，子锚点命中 `quick` 会终止后续所有锚点求值；仅对非受信来源执行 `block drop in quick`，既能 100% 封死公网 IPv4/IPv6 探测，又让受信任私网流量继续经过系统自带的 `250.ApplicationFirewall` 检查：

```bash
# 1. 写入非受信来源入站丢弃锚点（覆盖 SSH 22、屏幕共享 5900-5902、RustDesk 21115-21119 与 Sunshine 端口）
sudo mkdir -p /etc/pf.anchors
sudo tee /etc/pf.anchors/remote_desktop_guard >/dev/null <<'EOF'
table <remote_trusted> const { 127.0.0.0/8, 100.64.0.0/10, 192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12, ::1, fd7a:115c:a1e0::/48 }
block drop in quick inet proto tcp from ! <remote_trusted> to any port { 22, 5900:5902, 21115:21119, 47984, 47989, 47990, 48010 }
block drop in quick inet6 proto tcp from ! <remote_trusted> to any port { 22, 5900:5902, 21115:21119, 47984, 47989, 47990, 48010 }
block drop in quick inet proto udp from ! <remote_trusted> to any port { 5900:5902, 21115:21119, 47998:48000, 48002, 48010 }
block drop in quick inet6 proto udp from ! <remote_trusted> to any port { 5900:5902, 21115:21119, 47998:48000, 48002, 48010 }
EOF

# 语法静态校验（确认 0 报错）
sudo /sbin/pfctl -a com.apple/100.remote_desktop_guard -nf /etc/pf.anchors/remote_desktop_guard

# 2. 创建开机自启 LaunchDaemon 挂载子锚点并按需激活 PF（避免重复累加 -E 引用计数，且不静默吞错）
sudo tee /Library/LaunchDaemons/local.remote-desktop-guard.plist >/dev/null <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>local.remote-desktop-guard</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/sh</string>
        <string>-ec</string>
        <string>/sbin/pfctl -a com.apple/100.remote_desktop_guard -f /etc/pf.anchors/remote_desktop_guard; /sbin/pfctl -s info 2>/dev/null | /usr/bin/grep -q "Status: Enabled" || /sbin/pfctl -e</string>
    </array>
    <key>RunAtLoad</key><true/>
</dict>
</plist>
EOF
sudo chown root:wheel /Library/LaunchDaemons/local.remote-desktop-guard.plist
sudo chmod 0644 /Library/LaunchDaemons/local.remote-desktop-guard.plist
sudo launchctl bootout system/local.remote-desktop-guard 2>/dev/null || true
sudo launchctl bootstrap system /Library/LaunchDaemons/local.remote-desktop-guard.plist

# 3. 必做门禁生效核验（确认 Status: Enabled 且输出 4 条 block drop 规则后再启动任何远程服务！）
sudo /sbin/pfctl -s info | grep "Status:"
sudo /sbin/pfctl -a com.apple/100.remote_desktop_guard -sr
```

### 1.2 插电防休眠策略（仅改 `-c` 交流电档，不破坏笔记本电池休眠）
常驻作为被控主机的 Mac mini / Mac Studio 或插电 MacBook，使用 `-c`（Charger 交流供电档）禁止整机休眠（仅允许显示器休眠，拔电外出时电池休眠策略不受影响）：
```bash
sudo pmset -c sleep 0 displaysleep 15 womp 1 tcpkeepalive 1
```

### 1.3 无显示器（Headless Mac mini）高清 HiDPI 虚拟屏方案
不插物理显示器的无头 Mac mini 在跨平台被控（RustDesk / Sunshine）时，WindowServer 默认回落到非 Retina 低清分辨率（如 `1024×768` 或发虚的 `1080P`）：
- **Mac 控 Mac（屏幕共享高性能模式）**：**无需额外软件**，连接时系统自动按主控 Mac 屏幕创建最高 4K 原生 Retina 虚拟显示器。
- **跨平台控无头 Mac（RustDesk / Sunshine）**：可插一枚百元内 4K HDMI 显卡欺骗器，或安装 **`BetterDisplay`** 创建软件虚拟屏（注：BetterDisplay 基础功能个人非商业免费，虚拟屏开机自动重连等高阶功能需 Pro 授权，商业办公设备请留意许可证合规）：
  ```bash
  brew install --cask betterdisplay
  ```
  首次启动通过系统公证检查后，新建一个 `16:10` 或 `16:9` 的 **Virtual Screen** 并开启 **HiDPI**，即可获得满血 Metal 硬件加速与 Retina 锐利渲染。

### 1.4 macOS TCC 隐私授权边界说明（一次性桌面勾选）
受限于 macOS SIP 与 TCC 安全机制，非企业 MDM 监管设备**无法也不应试图通过 SSH 脚本篡改 `TCC.db`**。无显示器 Mac mini 首次开荒时需临时接一次显示器（或先开好原生屏幕共享），在图形会话中完成第三方远控（RustDesk / Sunshine）的一次性授权：
```bash
# 在被控 Mac 图形会话中直接拉起对应隐私设置页勾选开关：
open "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"   # 1. 录屏与系统录音（必选，否则黑屏）
open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"   # 2. 辅助功能（必选，否则鼠标键盘点不动）
open "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent"     # 3. 输入监控（RustDesk 按键透传按需勾选）
```
> **macOS Sequoia 15+ 提示**：系统会对第三方录屏应用按月弹出一次「继续允许录屏」确认框；Apple 原生「屏幕共享」不受此月度弹窗影响。

---

## 2. 路线 A（Mac 控 Mac 首选）：原生「屏幕共享 · 高性能模式」

### 关键条件与端口铁律
1. **硬件与系统**：主被控两端均为 **Apple Silicon Mac** 且运行 **macOS Sonoma 14 及以上**，通过 Tailscale P2P 直连（HDR 参考模式需先在显示器设置中选用 `HDR Video (P3-ST 2084)` 预设）。
2. **端口铁律（漏放即静默降级）**：除了握手用的 **TCP `5900`**，高性能视频流必须走 **UDP `5900、5901、5902` 三个连续端口**！若防火墙拦截了 `UDP 5900:5902`，连接不会报错，但会**静默退化回高延迟、发糊的标准 VNC 模式**（第 1.1 节的 `pf` 锚点已对受信任私网放行 `5900:5902` TCP/UDP）。

### 被控端开启与主控端验收步骤
```bash
# 1. 在被控 Mac 图形会话打开「系统设置 → 通用 → 共享 → 屏幕共享」（限定仅指定用户可访问）
open "x-apple.systempreferences:com.apple.Sharing-Settings.extension"

# 验证被控端 TCP 5900 已处于监听态
/usr/sbin/netstat -an -p tcp | grep '\.5900 .*LISTEN'

# 2. 在主控 Mac 唤起原生客户端（现代 macOS 位于 /System/Applications/Utilities/Screen Sharing.app）
open "vnc://100.64.0.10"
```
**实测验收**：连接建立后，在屏幕共享窗口顶部工具栏确认会话类型已切为 **「高性能（High Performance）」**（也可在被控端通过 `sudo tcpdump -ni any udp portrange 5900-5902 -c 5` 验证命中 UDP 媒体流，确保未退化为标准 VNC）。

---

## 3. 路线 B（跨平台随手办公控 Mac）：RustDesk `21118` 私网直连

```bash
brew install --cask rustdesk
```

### 安全更新用户与系统服务配置（防覆盖既有策略 & Clash TUN 避坑）
1. **双配置路径同步**：桌面用户配置位于 `~/Library/Preferences/com.carriez.RustDesk/RustDesk2.toml`；若已在 RustDesk 界面开启系统服务（存在 `/Library/LaunchDaemons/com.carriez.RustDesk_service.plist`），后台守护进程读取 `/var/root/Library/Preferences/com.carriez.RustDesk/RustDesk2.toml`。
2. **原子更新 `[options]` 直连与白名单**（保留文件内已有认证策略，兼容带引号或空白的 TOML 键）：
   ```bash
   update_mac_rd_toml() {
     python3 - "$1" <<'PY'
   import os, pathlib, re, sys
   p = pathlib.Path(sys.argv[1])
   p.parent.mkdir(parents=True, exist_ok=True)
   txt = p.read_text(encoding="utf-8") if p.exists() else ""
   enforced = {
       "direct-server": "Y",
       "direct-access-port": "21118",
       "enable-hwcodec": "Y",
       "whitelist": "100.64.0.0/10,fd7a:115c:a1e0::/48,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,127.0.0.1,::1",
   }
   defaults_only = {
       "verification-method": "use-permanent-password",
       "approve-mode": "password",
   }
   key_re = lambda k: re.compile(rf'^\s*["\']?{re.escape(k)}["\']?\s*=')
   m = re.search(r"(?m)^\[options\]\s*$", txt)
   if not m:
       merged = {**defaults_only, **enforced}
       out = txt.rstrip() + "\n\n[options]\n" + "\n".join(f"{k} = '{v}'" for k, v in merged.items()) + "\n"
   else:
       nxt = re.search(r"(?m)^\[[^\]]+\]\s*$", txt[m.end():])
       end = m.end() + nxt.start() if nxt else len(txt)
       lines = txt[m.end():end].splitlines()
       kept = [ln for ln in lines if ln.strip() and not any(key_re(k).match(ln) for k in enforced)]
       for k, v in defaults_only.items():
           if not any(key_re(k).match(ln) for ln in kept):
               kept.append(f"{k} = '{v}'")
       for k, v in enforced.items():
           kept.append(f"{k} = '{v}'")
       out = txt[:m.end()] + "\n" + "\n".join(kept) + "\n\n" + txt[end:].lstrip()
   tmp = p.with_suffix(".toml.tmp")
   tmp.write_text(out, encoding="utf-8")
   os.chmod(tmp, 0o600)
   os.replace(tmp, p)
   PY
   }

   update_mac_rd_toml "$HOME/Library/Preferences/com.carriez.RustDesk/RustDesk2.toml"
   if [ -f /Library/LaunchDaemons/com.carriez.RustDesk_service.plist ]; then
     sudo bash -c "$(declare -f update_mac_rd_toml); update_mac_rd_toml /var/root/Library/Preferences/com.carriez.RustDesk/RustDesk2.toml"
   fi
   ```
3. **⚠️ Clash TUN `198.18.0.1` 误识别避坑**：当被控 Mac 运行 Clash/Mihomo TUN 时，`RustDesk2.toml` 中的 `local-ip-addr` 常会被识别为 `198.18.0.1` 导致局域网自动发现失灵；主控端请**直接填被控 Mac 的 `<TAILSCALE_IP>`（如 `100.64.0.10`）**，并在被控端 RustDesk「设置 → 安全」中设置固定访问密码、完成第 1.4 节的录屏与辅助功能授权。

---

## 4. 路线 C（Windows / Linux / 手机高刷串流控 Mac）：Sunshine (`VideoToolbox`)

当需要从 Windows PC、Linux 或平板以 60–120fps 全屏低延迟串流操控 Mac 时，部署 macOS 版 **Sunshine**（调用 Apple `VideoToolbox` 硬件编码器）：

### 4.1 硬件编码器与系统版本真相（必读避坑！）
1. **Apple Silicon 无硬件 AV1 编码器**：Apple Silicon（含 M1–M4 及后续机型）的 `VideoToolbox` **仅提供 H.264 与 HEVC（H.265）硬件编码**（M3+ 的 AV1 硬件单元仅支持**解码**，不支持编码）！因此 `sunshine.conf` 中 **`av1_mode` 必须保持 `0`**（按硬件实际能力通告，切勿照搬 NVIDIA 独显写成 `av1_mode = 2` 强制宣告 AV1 导致回落 CPU 软编卡顿），且主控端连接 Mac 被控端时应指定 **`--wan-codec HEVC`**。
2. **安装包系统要求**：`SunshineStream/Sunshine` 当前预编译 `Sunshine-macOS-arm64.dmg` 要求 **macOS 15（Sequoia）及以上**；旧版 macOS 请通过 Homebrew 构建安装。
3. **系统声音采集（`BlackHole 2ch`）**：若需把被控 Mac 内部声音传给 Moonlight，安装 `brew install blackhole-2ch`，并在「系统设置 → 声音 → 输出」中将输出切为 `BlackHole 2ch`（若需本机扬声器同时发声，在「音频 MIDI 设置」中创建包含「内置扬声器 + BlackHole 2ch」的**多输出设备**并设为系统输出）。若无需远端声音，`audio_sink` 留空即可。

### 4.2 安全下载安装与配置 `~/.config/sunshine/sunshine.conf`
```bash
# 1. 可选：安装虚拟内录声卡
brew install blackhole-2ch

# 2. 使用独立临时目录安全下载并校验挂载安装官方 DMG（要求 macOS 15+；Intel Mac 将 arm64 改为 x86_64）
(
  set -euo pipefail
  WORK_DIR="$(mktemp -d /tmp/sunshine-install.XXXXXX)"
  MNT_DIR="$WORK_DIR/mnt"
  mkdir -p "$MNT_DIR"
  trap 'hdiutil detach "$MNT_DIR" -quiet 2>/dev/null || true; rm -rf "$WORK_DIR"' EXIT

  SUN_DMG_URL="$(curl -fsSL https://api.github.com/repos/SunshineStream/Sunshine/releases/latest | python3 -c '
import sys, json
for a in json.load(sys.stdin).get("assets", []):
    if a["name"] == "Sunshine-macOS-arm64.dmg":
        print(a["browser_download_url"]); break
')"
  [ -n "$SUN_DMG_URL" ] || { echo "未找到 Sunshine-macOS-arm64.dmg 发布资产" >&2; exit 1; }
  curl -fL -o "$WORK_DIR/Sunshine.dmg" "$SUN_DMG_URL"
  hdiutil attach "$WORK_DIR/Sunshine.dmg" -mountpoint "$MNT_DIR" -nobrowse -quiet
  rm -rf /Applications/Sunshine.app
  cp -R "$MNT_DIR/Sunshine.app" /Applications/Sunshine.app
)

# 3. 写入 VideoToolbox 硬件编码配置（av1_mode = 0 避免误触发 CPU 软编；若不用远端声音请删掉 audio_sink 行）
mkdir -p ~/.config/sunshine ~/Library/LaunchAgents
[ -f ~/.config/sunshine/sunshine.conf ] && cp -a ~/.config/sunshine/sunshine.conf ~/.config/sunshine/sunshine.conf.bak

cat > ~/.config/sunshine/sunshine.conf <<'EOF'
sunshine_name = mac-host
encoder = videotoolbox
hevc_mode = 0
av1_mode = 0
audio_sink = BlackHole 2ch
origin_web_ui_allowed = lan
upnp = disabled
min_log_level = info
EOF
```

### 4.3 完成 TCC 授权、设置管理口令、平滑交接 `LaunchAgent` 与剪贴板闭环
1. **首次前台启动完成 TCC 授权与本机 WebUI 设密（零命令行密码暴露）**：
   - 在被控 Mac 桌面打开 `/Applications/Sunshine.app`（首次打开若遇未签名拦截，在「系统设置 → 隐私与安全性」底部点击「仍要打开」），按提示勾选 **录屏**、**辅助功能**（及使用 `BlackHole` 时的**麦克风**权限）；
   - 在被控 Mac 本机浏览器访问 `https://localhost:47990` 完成初始管理员账号密码设置（避免调用 `--creds` 在多用户环境产生短暂 `ps` 参数暴露；设置后确认 `chmod 600 ~/.config/sunshine/sunshine_state.json`）。
2. **退出手动实例后注册 `LaunchAgent` 常驻自启（防双实例抢占端口）**：
   ```bash
   # 先干净退出刚才手动打开的实例，再交由 LaunchAgent 托管唯一实例
   osascript -e 'tell application "Sunshine" to quit' 2>/dev/null || pkill -x sunshine || true
   sleep 1

   cat > ~/Library/LaunchAgents/local.sunshine.host.plist <<'EOF'
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
       <key>Label</key><string>local.sunshine.host</string>
       <key>ProgramArguments</key>
       <array>
           <string>/Applications/Sunshine.app/Contents/MacOS/sunshine</string>
       </array>
       <key>RunAtLoad</key><true/>
       <key>KeepAlive</key><true/>
       <key>LimitLoadToSessionType</key><string>Aqua</string>
   </dict>
   </plist>
   EOF
   launchctl bootout "gui/$(id -u)/local.sunshine.host" 2>/dev/null || true
   launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/local.sunshine.host.plist
   ```
3. **接入双向中文剪贴板桥与三档自适应启动**：
   - **两个前置条件**：① 被控 Mac 已安装命令行工具以提供真实 Python 3（`xcode-select --install` 或 `brew install python`）；② 开启「系统设置 → 通用 → 共享 → 远程登录（SSH，已被第 1.1 节 `pf` 门禁限制在私网访问）」，且 **`<SSH_HOST>` 登录用户必须与被控 Mac 当前图形桌面登录用户一致**。
   - 主控端（Linux 或另一台 Mac）直接运行（注意全新 Sunshine 默认应用名为 `Desktop`，编码器指定 `HEVC`）：
     ```bash
     python3 "<SKILL_DIR>/scripts/smart_moonlight.py" stream \
       --tailscale-ip 100.64.0.10 --wan-codec HEVC --app "Desktop" \
       --ssh-clipboard-host <SSH_HOST>
     ```
