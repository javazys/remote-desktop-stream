# macOS (Apple Silicon) 与手机控制端调优手册

## 1. macOS 客户端免弹窗安装与两大路径陷阱

```bash
brew install --cask moonlight rustdesk
xattr -dr com.apple.quarantine /Applications/Moonlight.app /Applications/RustDesk.app
```

### ⚠️ 陷阱 1：Homebrew `/opt/homebrew/bin/moonlight` 软链 QML 报错
Homebrew 创建的 `/opt/homebrew/bin/moonlight` 软链在命令行直接调用 `pair`/`list`/`stream` 时，会因 Qt 相对资源路径解析错误报 `module "QtQuick.Controls" plugin "qtquickcontrols2plugin" not found`。  
**铁律**：所有自动化脚本与启动器必须调用包内绝对路径 **`/Applications/Moonlight.app/Contents/MacOS/Moonlight`**。

### ⚠️ 陷阱 2：Moonlight `plist` 全小写键名规范（写驼峰键完全失效！）
`~/Library/Preferences/com.moonlight-stream.Moonlight.plist` 底层由 Qt `QSettings` 按**全小写键名**读写（仅 `quitAppAfter` 例外保留驼峰）。若误写 `absoluteMouseMode`、`enableYUV444`、`packetSize` 等驼峰键会被完全忽略，其中 `mouseacceleration` 未置 `true` 在连接 Linux `NvFBC` 非原生视口时会直接导致**进入远程桌面后鼠标光标彻底消失**！

正确写入示例（以 14" MacBook Pro 去刘海 `3024×1890` 16:10 为例）：
```bash
# 先退出运行中的 Moonlight，防止内存旧状态回写覆盖 plist
osascript -e 'tell application "Moonlight" to quit' 2>/dev/null || pkill -f "/Applications/Moonlight.app"

defaults write com.moonlight-stream.Moonlight width -int 3024
defaults write com.moonlight-stream.Moonlight height -int 1890
defaults write com.moonlight-stream.Moonlight fps -int 60
defaults write com.moonlight-stream.Moonlight bitrate -int 30000
defaults write com.moonlight-stream.Moonlight packetsize -int 1024         # 小于 Tailscale utun 1280 MTU 防分片
defaults write com.moonlight-stream.Moonlight windowmode -int 1            # 1=无边框全屏, 2=普通窗口, 0=独占全屏
defaults write com.moonlight-stream.Moonlight videocfg -int 4              # 4=强制 AV1 (M3/M4), 2=强制 HEVC (M1/M2 或开 4:4:4 时)
defaults write com.moonlight-stream.Moonlight videodec -int 1              # 1=强制硬件解码
defaults write com.moonlight-stream.Moonlight yuv444 -bool false           # videocfg=4 (AV1) 时必须 false；局域网 videocfg=2 (HEVC) 时可设 true
defaults write com.moonlight-stream.Moonlight mouseacceleration -bool true # 必开！即“为远程桌面优化鼠标”，防光标消失且自由跨屏
defaults write com.moonlight-stream.Moonlight quitAppAfter -bool true      # 退出串流时触发被控端 undo 恢复原分辨率（远端程序本身因 auto-detach 不会关闭）
defaults write com.moonlight-stream.Moonlight gameopts -bool false
defaults write com.moonlight-stream.Moonlight framepacing -bool true
defaults write com.moonlight-stream.Moonlight keepawake -bool true
```

> **屏幕分辨率贴合建议**：
> - **14" MacBook Pro 自带屏**（物理 `3024×1964`）：去刘海满屏区为 **`3024×1890`（16:10）**，配合被控端 200% HiDPI 缩放实现 1:1 物理像素点对点；若被控端为 100% 缩放嫌字小，用 `1920×1200` 或 `2560×1600`。
> - **16" MacBook Pro 自带屏**（物理 `3456×2234`）：去刘海满屏区为 **`3456×2160`（16:10）**。

---

## 2. macOS RustDesk 预置调优（自适应缩放 + `⌘/Ctrl` 键位顺手化）

macOS 版 RustDesk 配置位于 `~/Library/Preferences/com.carriez.RustDesk/`：
1. **缩放字段变更**：RustDesk 1.5+ Flutter 客户端的自适应窗口枚举值为 **`view_style = 'adaptive'`**（旧版 `'shrink'` 已失效，误填会回退为 `1:1 original` 导致 4K 桌面只露出左上角一角）。
2. **Mac 肌肉记忆映射**：在对端配置 `peers/<TAILSCALE_IP>.toml`（权限 `0600`）中设置：
   ```toml
   view_style = 'adaptive'
   image_quality = 'best'

   [options]
   codec-preference = 'hevc'
   i444 = 'Y'
   swap-control-command = 'Y'
   ```
   开启 `swap-control-command = 'Y'` 后，在 Mac 上按 `⌘+C / ⌘+V / ⌘+A / ⌘+Z` 即直接触发远端 Linux/Windows 的 `Ctrl+C / Ctrl+V / Ctrl+A / Ctrl+Z`。首次连接按提示授予 RustDesk「辅助功能」权限即可（仅作主控端无需授予屏幕录制权限）。

---

## 3. 封装 macOS 原生一键智能启动应用（三档选线 + 中文双向剪贴板）

Moonlight 原生 `Ctrl+Option+Shift+V` 仅模拟英文按键、无法发中文且无反向复制。可直接将本仓库 [`scripts/smart_moonlight.py`](../scripts/smart_moonlight.py) 封装为一个免终端弹窗的 `.app` 放入 `/Applications` 或 Dock（日志以 `0600` 写入用户私有目录 `~/Library/Logs/`，避免 `/tmp` 共享泄露）：

```bash
APP_DIR="/Applications/Moonlight 智能直连.app"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"
cp -f /Applications/Moonlight.app/Contents/Resources/*.icns "$APP_DIR/Contents/Resources/app.icns" 2>/dev/null || true

cat > "$APP_DIR/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key><string>launcher</string>
    <key>CFBundleIconFile</key><string>app.icns</string>
    <key>CFBundleIdentifier</key><string>local.smart.moonlight</string>
    <key>CFBundleName</key><string>Moonlight 智能直连</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>LSUIElement</key><true/>
</dict>
</plist>
EOF

cat > "$APP_DIR/Contents/MacOS/launcher" <<'EOF'
#!/bin/zsh
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
mkdir -p "$HOME/Library/Logs"
exec python3 "$HOME/.agents/skills/remote-desktop-stream/scripts/smart_moonlight.py" stream \
  --tailscale-ip 100.64.0.10 --lan-ip 192.168.1.10 \
  --resolution 3024x1890 --app "Desktop (自适应满屏)" \
  --ssh-clipboard-host <SSH_HOST> >"$HOME/Library/Logs/smart-moonlight.log" 2>&1
EOF
chmod +x "$APP_DIR/Contents/MacOS/launcher"
```

---

## 4. Mac 键盘印字版 Moonlight 快捷键速查（防全屏不会退）

左手同时按住 MacBook 左下角 **`control` + `option` + `shift`**，再按字母：

| 操作 | Mac 按键组合 | 说明 |
| :--- | :--- | :--- |
| **干净退出远程画面** | `control` + `option` + `shift` + **`Q`** | 断开串流（远端微信/Chrome 继续运行，开启 `--quit-after` 后屏幕自动恢复 4K） |
| **全屏 ↔ 窗口切换** | `control` + `option` + `shift` + **`F`** | 切回带红绿灯标题栏的普通窗口 |
| **实时性能/延迟统计** | `control` + `option` + `shift` + **`S`** | 查看解码耗时、帧率与网络丢包率 |
| **系统热键转发开关** | `control` + `option` + `shift` + **`K`** | 把 `Alt+Tab` / `Super` 发给远端主机内部 |
| **释放/锁定鼠标捕获** | `control` + `option` + `shift` + **`Z`** | 开启远程桌面鼠标模式后默认已自由进出 |

---

## 5. 手机与平板端（iOS / Android）接入

1. 安装 **`Tailscale`**、**`RustDesk`**、**`Moonlight`** 三个应用并登录同一 Tailscale 账号。
2. **随手看桌面 / 点确认 / 传照片**：打开 RustDesk，直接添加被控主机的 `<TAILSCALE_IP>`（如 `100.64.0.10`），保存固定密码秒连。
3. **高帧率看视频 / 手柄串流**：打开 Moonlight 添加 `<TAILSCALE_IP>`（Windows Apollo 填 `<TAILSCALE_IP>:39200`），手机屏幕小建议设 `1080P @ 60fps · 8–12 Mbps · HEVC/AV1`，省电省流量。
