---
name: remote-desktop-stream
description: 跨设备远程桌面与超低延迟游戏/4K 桌面串流一站式诊断、选型与部署调优助手（支持 macOS / Windows / Linux / iOS / Android 任意主被控组合）。当用户说「我想远程看到另一台电脑桌面 / 远程控制 Mac mini 或 Linux 或 Windows / 配置远程桌面 / 开启屏幕共享高性能模式 / 搭建 Moonlight + Sunshine 或 Apollo 串流 / 部署 RustDesk IP 直连 / 远程桌面黑屏模糊卡顿排障 / 跨网段低延迟看 4K 桌面或打游戏」时激活。坚持「只读探针先行 → 按生态分流原生屏幕共享 / RustDesk / Sunshine(Apollo)+Moonlight → Tailscale P2P 与代理防冲突调优 → 先立私网门禁防公网 IPv6 裸奔再启服务 → 三档网络自适应选线与双向剪贴板闭环 → 端到端真流实测验收」。
---

# 跨设备远程桌面与超低延迟串流 SOP

本 Skill 用于在 **macOS、Windows、Linux（Ubuntu / Mint / Debian）及手机（iOS / Android）** 之间，基于现有硬件与真实网络条件，构建**零公网暴露、毫秒级 P2P 直连、兼顾日常办公便捷性与 2.5K/4K 60–120fps 原生丝滑度**的远程桌面体系。

---

## 一、核心原则与避坑铁律（动工前必读）

1. **只读探针先行，绝不盲装或打断活跃桌面**：
   - 动手前先运行内置零依赖探针（本机跑 `local --anonymize`，跨机跑 `remote <SSH_HOST> --tailscale-ip <TAILSCALE_IP> --anonymize`），摸清核心状态：① 显卡型号（NVIDIA / Apple Silicon / AMD / Intel）还是无头云 VPS；② 活跃桌面会话（Linux `:0` 单例微信/Chrome/IDE 窗口，或 macOS `console_user`、无头虚拟屏、`pmset sleep` 休眠与 `5900` 监听状态）；③ 屏幕分辨率、宽高比（16:9 vs 16:10）与 HiDPI 缩放；④ 是否存在公网 IPv6 双栈裸奔风险；⑤ Tailscale 路径（P2P 直连 vs DERP 中继）及锁定 Tailscale 路径的**被控端真实上行带宽上限**。
   - **一票否决陷阱**：一旦被控端 `:0` 已运行微信、浏览器等单例程序，**严禁推荐或安装新建独立虚拟会话的方案（`xrdp`、`ThinLinc`、`TigerVNC :1`、标准 `KasmVNC`）**，也**严禁重启 `lightdm`/`gdm3` 杀死现有 `:0` 会话**；必须 100% 镜像接管 `:0` 物理桌面。
   - **生态现状认知**：`Parsec` 不支持 Linux 作为被控端（Host）；`NoMachine` 自 v10 起已取消免费个人 Server 版转为付费闭源订阅；国内商业远控（向日葵/ToDesk 免费档）强制公网限速限帧且驻留高耗能后台服务，打通私网直连后建议停用做减法。

2. **按生态与场景精准选型（互不冲突，按需单装或双装）**：
   - **双 Apple Silicon Mac 互控首选 → 原生「屏幕共享 · 高性能模式（High Performance Mode）」+ Tailscale**：原生支持 60fps、`4:4:4` 色彩、HDR 参考模式、最多 2 块 4K 自适应虚拟显示器与双向剪贴板/传文件/音频（须同时放行 TCP `5900` + UDP `5900–5902`；注意会话期间被控端物理屏自动置黑且单机限 1 路）。
   - **日常随手控（跨平台窗口化办公 / 传文件 / 手机应急）→ `RustDesk`（`21118` 私网 IP 直连调优版）**：原生双向剪贴板、拖拽传大文件、自适应窗口缩放（`view_style = 'adaptive'`），开启 `HEVC` + `I444`（YUV 4:4:4）与 Mac `swap-control-command` 后文字锐利且键位顺手。
   - **全屏沉浸控（2.5K/4K 60–120fps 丝滑操作 / 看视频 / 打游戏）→ `Sunshine`（Linux / macOS）或 `Apollo`（Windows）+ `Moonlight`**：GPU 硬件抓屏与硬编硬解，同城 P2P 端到端延迟 `3–15 ms`，配合客户端动态切屏与 `--quit-after` 实现 16:10 笔记本满屏点对点无黑边、退出自动还原主机 4K。
   - *例外*：仅 `<2 GiB` 无独显云 VPS 应急开浏览器时，才采用绑定 Tailscale IP 的轻量 `TigerVNC + Openbox + noVNC`。

3. **编解码与色彩铁律（`AV1` vs `HEVC YUV 4:4:4`）**：
   - 硬件真相：① 即便是最新 NVIDIA RTX 40 / 50 系显卡，Sunshine/FFmpeg 下的 **`av1_nvenc` 不支持 `YUV 4:4:4`**（仅支持 `4:2:0`），只有 **`hevc_nvenc` / `h264_nvenc`** 支持硬件 `YUV 4:4:4`（`HEVC Rext`）；② **Apple Silicon（M1 及后续芯片）`VideoToolbox` 无硬件 AV1 编码器**（M3+ 的 AV1 仅限硬件解码），作为 Sunshine 被控端时必须设 `av1_mode = 0` 且客户端选 `HEVC`。
   - 选型准则：
     - **外网带宽受限（10–35 Mbps）控 RTX 40/50 系独显主机**：选 **`AV1`（关闭 `YUV 4:4:4`）**；**控 Mac 或非 AV1 硬编显卡主机**：选 **`HEVC`**；
     - **局域网高速直连（50–100 Mbps）写代码看高对比红蓝细字**：选 **`HEVC` + 开启 `YUV 4:4:4`**（Apple Silicon `VideoToolbox` 原生硬解 `HEVC Rext`）。

4. **码率标定铁律（严禁顶爆被控端上行带宽导致黑屏）**：
   - Moonlight 为恒定码率 UDP 流：一旦设定码率超过当前通道上限（如从 40Mbps 直连切到 5Mbps 私有 DERP 中继），IDR 关键帧分片丢失会导致客户端永远拼不出首帧而**持续黑屏报 `-101`**。
   - 固定配置必须按「被控端实测上行带宽 × 65%」留足余量；移动笔记本强烈推荐部署内置的三档自适应启动器 [`scripts/smart_moonlight.py`](scripts/smart_moonlight.py)（自动识别 **局域网 80Mbps / 外网 P2P 30Mbps / 中继 3.2Mbps 保底**）。

5. **安全红线（先立私网门禁防公网 IPv6 裸奔 & 最小化凭据暴露）**：
   - 家宽主机普遍拥有全球可路由公网 IPv6，SSH（`22`）、屏幕共享（`5900`）、RustDesk（`*:21118`）与 Sunshine/Apollo 默认双栈监听。必须**先启用防火墙门禁再启动远程服务**（统一设置 `origin_web_ui_allowed = lan` 与 RustDesk `whitelist`；Linux 部署独立 `nftables` 表避免破坏 Docker 转发；Windows 清理宽泛程序规则并限定私网 + `fd7a:115c:a1e0::/48`；macOS 挂载 `com.apple/100.remote_desktop_guard` 子锚点仅对 `! <remote_trusted>` 丢包，不旁路系统防火墙）。
   - 控制端配对脚本统一经环境变量、`--password-stdin` 或 `getpass` 读密（零进 shell 历史与 `ps`）；被控端初始化管理口令优先走本机 `localhost` WebUI 或 GUI（若在单用户主机使用 `sunshine --creds` / `rustdesk --password` 等仅接受参数的原厂 CLI，须先免回显读入变量防进历史，并知悉执行瞬间有短暂 `ps` 可见窗口），最终写入控制端 `0600` 权限速查交付单（先核查 `~/Desktop` 是否开启云盘同步）。

---

## 二、标准六步落地工作流

### 步骤 1：双端只读探针与瓶颈诊断

在控制端运行只读探针：
```bash
python3 "<SKILL_DIR>/scripts/remote_preflight.py" local --anonymize
# 若已配通免密 SSH，一键采集远端（Linux / macOS）桌面状态并锁定 Tailscale 路径测实测上行带宽：
python3 "<SKILL_DIR>/scripts/remote_preflight.py" remote <SSH_HOST> --tailscale-ip <TAILSCALE_IP> --anonymize
```
核对输出中的关键决策项：显卡型号、显示会话（Linux X11/Wayland 单例窗口与 `Xft.dpi`，或 macOS `console_user`、无头分辨率、`pmset sleep` 与 `5900` 监听状态）、公网 IPv6 风险、Tailscale 直连/中继路径及 3 秒实测上行带宽。

### 步骤 2：网络传输层与代理防冲突调优

详细配置与排障见 **[网络与代理防冲突手册](references/network-and-proxy-tuning.md)**：
- **Clash Verge Rev v2 / Mihomo 防冲突**：新版 `Merge.yaml` 忽略 `prepend-rules`，必须在全局 `Script.js` 或源订阅中做三层隔离：① `tun.route-exclude-address` 排除 `100.64.0.0/10`、`fd7a:115c:a1e0::/48` 与私网段；② `dns.fake-ip-filter` 放行 `+.tailscale.com`、`+.ts.net`；③ **Windows/Linux 按进程名仅将 `tailscaled` 的 UDP 直连（避免全局放行 `3478` 导致浏览器 WebRTC STUN 泄露真实 IP），放行其 TCP 443 走代理防海外 DERP 握手死锁**；**macOS Network Extension 版 Tailscale 外层 UDP 天然绕开 `utun`**，无需往路由表塞 `geoip-cn`。
- **双网卡切换旧 NAT 五元组锁死排障**：若两端均为 Easy NAT 却卡在 DERP 中继，检查是否因同子网「有线 + Wi-Fi 双开」切换导致路由器锁死旧 `41641` 映射；调整被控端 `tailscaled` 端口（如 `41642`）时，**必须同步在主路由透明代理（如 OpenWrt Nikki `proxy_udp_dport`）与代理订阅规则中放行新端口**，保持同源一致。
- **Linux 被控端内核加速**：开启 `bbr + fq`、扩大 `rmem_max/wmem_max` 至 `32 MB`，并通过 `systemd` 持久化物理网卡 `rx-udp-gro-forwarding`。

### 步骤 3：按被控端系统部署门禁与服务端

- **Linux 物理独显主机（Ubuntu / Mint / Debian + X11）** → 详见 **[Linux 主机部署手册](references/linux-host-setup.md)**：
  1. 先部署并启用独立 `nftables` 门禁服务 `remote-desktop-guard.service`（锁死仅 `tailscale0` 与私网可访问）；
  2. 部署 `RustDesk`（在 `RustDesk2.toml` `[options]` 配置 `direct-server = 'Y'`、`direct-access-port = '21118'`、`enable-hwcodec = 'Y'`、`whitelist`）；
  3. 部署官方 `Sunshine`（`SunshineStream/Sunshine`），NVIDIA 独显机启用 `capture = nvfbc` + `encoder = nvenc` + `nvenc_preset = 4` + `nvenc_twopass = quarter_res`，配置 `nvidia-settings CurrentMetaMode` 动态视口切换与复位兜底，并用 `~/.config/autostart/` 解决 Cinnamon 等桌面重启不自启问题（纯 AMD/Intel 机器改用 `vaapi`）。
- **Windows 高性能主力机** → 详见 **[Windows 主机部署手册](references/windows-host-setup.md)**：
  1. 先跑端口隐性占用检测，将 `Apollo` 固定在 **`39200` 端口族**（避开 `49152–65535` Hyper-V 重启随机保留区与 `44500–48700` 软件隐性占坑）；
  2. 设置 `origin_web_ui_allowed = lan`、`dd_resolution_option = auto`（严禁误写为 `automatic`），清理宽泛程序防火墙规则后配置私网白名单（含 `fd7a:115c:a1e0::/48`）并屏蔽出站 `5353` mDNS 防离线振荡；
  3. 部署 `RustDesk` 21118 直连（核对 `LocalService` / `LocalSystem` 真实 `RustDesk2.toml` 路径并清理残留 GUI 进程后重启服务）。

- **macOS 常驻主力机（Mac mini / Mac Studio / MacBook）** → 详见 **[macOS 主机部署手册](references/macos-host-setup.md)**：
  1. 先挂载 `pf` 子锚点 `com.apple/100.remote_desktop_guard`（拦截非私网入站且不旁路系统防火墙，核验 `Status: Enabled`），对插电档执行 `sudo pmset -c sleep 0 displaysleep 15 womp 1 tcpkeepalive 1` 防休眠断联；无显示器主机用 `BetterDisplay`（或 HDMI 欺骗器）建立 HiDPI 虚拟屏；
  2. **Mac 控 Mac**：开启原生「屏幕共享」并放行 TCP `5900` + UDP `5900–5902`（防静默退化回传统 VNC），控制端 `open vnc://<TAILSCALE_IP>` 切「高性能（High Performance）」模式；
  3. **跨平台控 Mac**：办公装 `RustDesk`（避开 Clash TUN `198.18.0.1` 误识别，直填 Tailscale IP），60–120fps 全屏串流装 `Sunshine`（`encoder = videotoolbox`、`av1_mode = 0` + `BlackHole 2ch` 虚拟声卡，客户端指定 `--wan-codec HEVC`），并在图形桌面一次性勾选录屏与辅助功能 TCC 授权。

### 步骤 4：控制端调优、免输码配对与多线路智能启动

详见 **[macOS 与手机控制端手册](references/macos-and-mobile-clients.md)**：
- **macOS (Apple Silicon)**：
  - 使用 `SUNSHINE_PASS='<PASSWORD>' python3 "<SKILL_DIR>/scripts/smart_moonlight.py" pair --host <TAILSCALE_IP> --port <PORT> --user admin` 免人工输码完成自动配对（兼容 Sunshine 与 Apollo）；
  - 严格使用全小写键名配置 `com.moonlight-stream.Moonlight.plist`：必开 `mouseacceleration = true`（防光标消失）、`packetsize = 1024`（防 Tailscale 分片）、`windowmode = 1`（无边框全屏）、`quitAppAfter = true`（退出串流时触发主机 `undo` 还原 4K）；
  - RustDesk 客户端配置 `view_style = 'adaptive'`（新版 1.5+ 已弃用 `shrink`）与 `swap-control-command = 'Y'`；
  - 部署 [`scripts/smart_moonlight.py`](scripts/smart_moonlight.py)（可封装为原生 `.app`，日志写入私有 `~/Library/Logs/`）：自动完成 **局域网 / 外网 P2P / 中继三档切换**，并随行挂载 **单连接 SSH 中文双向剪贴板桥**。
- **Windows 控制端**：可使用跨平台 `smart_moonlight.py` 或 [Windows 手册第 5 节](references/windows-host-setup.md) 中的原生 PowerShell 三档智能启动器与桌面快捷方式。
- **iOS / Android 手机端**：Tailscale + RustDesk（填 Tailscale IP 直连）+ Moonlight（8–12 Mbps HEVC/AV1）。

### 步骤 5：真机端到端实测验收（严禁假绿灯）

仅端口监听或 `HTTP 200` **不算验收通过**，必须逐项实测：
1. **macOS 原生屏幕共享（Mac 控 Mac 场景）**：确认顶部工具栏会话模式显示为 **「高性能（High Performance）」** 且命中 `UDP 5900–5902` 媒体流（未退化回标准 VNC）。
2. **RustDesk**：验证 `21118` TCP 连通、自适应全屏完整显示、双向剪贴板与 `⌘/Ctrl` 键位生效。
3. **Moonlight 真实跑流 5 秒**：验证解码日志命中硬件加速（如 Apple Silicon `Metal` / `hevc_videotoolbox` 或 `AV1`），确认 **`0` 个 `Unrecoverable frame` 丢帧**、鼠标光标正常可见、退出后被控端分辨率自动还原且原有 `:0` 窗口完好无损。
4. **三档选线与双向剪贴板自检**：
   ```bash
   python3 "<SKILL_DIR>/scripts/smart_moonlight.py" stream --tailscale-ip <TAILSCALE_IP> --dry-run
   python3 "<SKILL_DIR>/scripts/smart_moonlight.py" stream --tailscale-ip <TAILSCALE_IP> --force-relay --dry-run
   python3 "<SKILL_DIR>/scripts/smart_moonlight.py" test-clipboard --ssh-host <SSH_HOST>
   ```

### 步骤 6：生成 `0600` 速查交付单

在本机生成权限 `0600` 的 `<主机名>-远程桌面交付.md`，包含直连地址、连接密码、日常窗口与全屏丝滑双入口说明、按当前键盘印字标注的退出/全屏快捷键表及应急维护命令，并清理安装缓存与临时提权文件。

---

## 三、配套脚本与参考手册索引

- [`scripts/remote_preflight.py`](scripts/remote_preflight.py)：跨平台本机/远端硬件、桌面会话、IPv6 暴露与 Tailscale 带宽只读探针。
- [`scripts/smart_moonlight.py`](scripts/smart_moonlight.py)：跨平台三档智能选线启动器 + Sunshine/Apollo 自动配对器 + SSH 中文双向剪贴板桥。
- [`references/network-and-proxy-tuning.md`](references/network-and-proxy-tuning.md)：Tailscale、Clash `Script.js`、OpenWrt 透明代理、双网卡 NAT 锁死与内核 BBR/GRO 持久化。
- [`references/linux-host-setup.md`](references/linux-host-setup.md)：Linux 独显 `:0` 桌面 `nftables` 前置门禁、RustDesk `whitelist`、Sunshine `NvFBC` 与动态视口完整配置。
- [`references/windows-host-setup.md`](references/windows-host-setup.md)：Windows 端口红线、Apollo `39200`、PowerShell 三档智能启动器、语音输入/虚拟麦与幽灵屏清理。
- [`references/macos-host-setup.md`](references/macos-host-setup.md)：macOS 被控主机 `pf` 子锚点门禁、`pmset` 防休眠、`BetterDisplay` 无头虚拟屏、原生屏幕共享高性能模式（UDP `5900–5902`）与 Sunshine `VideoToolbox` + `BlackHole` 配置。
- [`references/macos-and-mobile-clients.md`](references/macos-and-mobile-clients.md)：macOS Apple Silicon 键名避坑、光标修复、`.app` 启动器封装、快捷键与手机端接入。
