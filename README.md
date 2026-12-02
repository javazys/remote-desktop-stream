# remote-desktop-stream

> **跨设备远程桌面与超低延迟 2.5K/4K 串流一站式诊断与部署 Skill（macOS · Windows · Linux · iOS · Android）**  
> 零公网 IP、零端口映射、零额外流量费：基于 **Tailscale P2P 加密直连**，采用 **「日常窗口办公用 RustDesk（IP 直连 + 真彩文字） + 高帧率沉浸操控用 Sunshine/Apollo + Moonlight（NVENC/AV1/HEVC 硬编）」** 双引擎分离架构，内置防代理劫持、防公网 IPv6 裸奔、三档网络自适应选线与中文双向剪贴板桥全套实战补丁。

---

## 核心能力与实战解决的痛点

| 维度 | 传统装法的典型翻车现象 | 本 Skill 的工程级根治方案 |
| :--- | :--- | :--- |
| **会话选型** | 给跑着微信/Chrome 的 Linux `:0` 桌面盲装 `xrdp` / `TigerVNC :1`，新开空桌面且单例锁报错打不开 | 只读探针先扫 `:0` 窗口，100% 原生镜像接管物理 `:0` 会话，零中断现有登录态 |
| **网络与代理冲突** | Clash TUN 劫持打洞或锁死海外 DERP TCP 443 致全网失联；macOS 双网卡切换锁死旧 `41641` NAT 五元组 | Clash v2 `Script.js` 进程级 UDP/TCP 精准分流 + OpenWrt 透明代理与订阅端口同源对齐 |
| **移动网络黑屏** | 在办公室 P2P 直连设了 30Mbps，出门掉进 5Mbps DERP 中继时 IDR 关键帧丢片，**持续黑屏报 `-101`** | 内置三档智能选线器 `smart_moonlight.py`（自动识别 **局域网 80Mbps HEVC 4:4:4 / 外网 P2P 30Mbps AV1 / 中继 3.2Mbps 保底**） |
| **文字发糊与色边** | 不区分编码器盲开 `AV1 + YUV 4:4:4`（`av1_nvenc` 不支持 4:4:4 静默降级 `4:2:0`）；4K 200% HiDPI 被砍半压缩 | 外网限带宽用 `AV1 (4:2:0)` 保流畅；局域网/充裕带宽用 `HEVC + YUV 4:4:4`（`HEVC Rext`）实现代码红蓝细字像素级无损 |
| **跨系统交互断层** | macOS Moonlight 写驼峰键失效致**光标彻底消失**；Moonlight 原生不支持粘中文与双向剪贴板；Windows 重启撞 `49152+` 端口崩溃 | macOS 全小写 `plist` 键表校准（`mouseacceleration=1`）+ 随行单连接 SSH 中文双向剪贴板桥；Windows Apollo 固定 `39200` 端口族 |
| **公网 IPv6 安全** | 家宽默认带公网 IPv6（`240e::/2408::`），RustDesk `*:21118` 与 Sunshine 双栈监听或 `origin_web_ui_allowed=wan` 裸奔 | 先立防火墙门禁再启服务：统一 `origin_web_ui_allowed=lan` + RustDesk `whitelist` + Linux 独立 `nftables` 表 / Windows 私网规则 |

---

## 快速安装（给你的 AI 助手装上这个 Skill）

适用于 **Antigravity / Claude Code / Codex / OpenCode / Cursor** 等支持 `SKILL.md` 的 Agent：

```bash
# 1. 克隆到通用 Skills 目录
git clone https://github.com/javazys/remote-desktop-stream.git ~/.agents/skills/remote-desktop-stream

# 2. 若使用 Antigravity，同步软链到 ~/.gemini/config/skills/
mkdir -p ~/.gemini/config/skills
ln -sfn ~/.agents/skills/remote-desktop-stream ~/.gemini/config/skills/remote-desktop-stream
```

安装后直接对 AI 说：
> **「我想在这台电脑上远程看到另一台 Linux / Windows 主机的桌面，帮我探测环境并一步到位配好最优方案。」**

---

## 内置零依赖 CLI 工具（仅需 Python 3.9+ 标准库）

### 1. 只读硬件、桌面会话与上行带宽探针（`remote_preflight.py`）

```bash
# 检查本机显卡、显示会话、公网 IPv6 风险与代理状态（--anonymize 自动脱敏 IP 与主机标识）
python3 scripts/remote_preflight.py local --anonymize

# 经 SSH 探测远端 Linux 主机 + Tailscale 路由状态 + 锁定 Tailscale 路径执行 3 秒真实上行吞吐测速
python3 scripts/remote_preflight.py remote <SSH_HOST> --tailscale-ip 100.64.0.10
```

### 2. 三档智能多线路启动器 + 自动配对 + 中文双向剪贴板桥（`smart_moonlight.py`）

```bash
# 免手动输码配对（自动兼容 Sunshine Basic API 与 Apollo 登录会话 API，密码经环境变量或交互输入免留历史）
SUNSHINE_PASS='<PASSWORD>' python3 scripts/smart_moonlight.py pair \
  --host 100.64.0.10 --port 47989 --user admin

# Dry-Run 预览当前网络命中的档位（局域网 80Mbps 4:4:4 / 外网 P2P 30Mbps AV1 / 中继 3.2Mbps 保底）
python3 scripts/smart_moonlight.py stream \
  --tailscale-ip 100.64.0.10 --lan-ip 192.168.1.10 \
  --resolution 3024x1890 --app "Desktop (自适应满屏)" \
  --ssh-clipboard-host <SSH_HOST> --dry-run

# 执行非破坏性 macOS <-> Linux X11 中文双向剪贴板回传自检
python3 scripts/smart_moonlight.py test-clipboard --ssh-host <SSH_HOST>

# 正式启动（macOS 控制 Linux 时自动挂载单连接 SSH UTF-8 中文双向剪贴板同步，退出即清理）
python3 scripts/smart_moonlight.py stream \
  --tailscale-ip 100.64.0.10 --lan-ip 192.168.1.10 \
  --resolution 3024x1890 --app "Desktop (自适应满屏)" \
  --ssh-clipboard-host <SSH_HOST>
```

---

## 仓库目录结构与专项手册

- [`SKILL.md`](SKILL.md)：Agent 主工作流、选型决策树、六步落地闭环与验收标准。
- [`references/network-and-proxy-tuning.md`](references/network-and-proxy-tuning.md)：Tailscale P2P 打洞、Clash Verge v2 `Script.js` 进程级防冲突、OpenWrt 透明代理放行、双网卡 NAT 锁死与 Linux BBR/UDP GRO 持久化。
- [`references/linux-host-setup.md`](references/linux-host-setup.md)：Linux 物理独显主机（`:0` X11）`nftables` 前置门禁、RustDesk `whitelist` 直连、Sunshine `NvFBC` + `CurrentMetaMode` 动态视口与 Cinnamon 自启。
- [`references/windows-host-setup.md`](references/windows-host-setup.md)：Windows 端口红线自检、Apollo `39200` 生产配置、PowerShell 三档智能启动器、语音输入/虚拟麦与 SudoVDA 幽灵屏清理。
- [`references/macos-and-mobile-clients.md`](references/macos-and-mobile-clients.md)：macOS Apple Silicon 全小写 `plist` 键表、防光标消失、原生 `.app` 封装、Mac 键盘印字快捷键速查与 iOS/Android 接入。

---

## License

[MIT](LICENSE)
