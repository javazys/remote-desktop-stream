# AGENTS.md — remote-desktop-stream

本文件面向进入本仓库维护、扩展或调试的 AI 编程代理，明确架构边界、零第三方依赖约束、跨平台兼容约定与公开仓库隐私红线。

---

## 1. 项目定位与硬性约束

- **零第三方依赖与 Python 3.9+ 兼容**：`scripts/` 下全部工具脚本必须坚持纯 Python 3 标准库且声明 `from __future__ import annotations`（确保 macOS 系统自带 `/usr/bin/python3` 3.9 亦能直接运行），严禁引入 `pip` 第三方包。
- **双重身份结构**：仓库根目录同时作为 GitHub 公开开源仓库根与标准 Agent Skill 根目录（包含 `SKILL.md`、`scripts/`、`references/`），调整结构时必须保证相对路径链接 100% 有效。
- **语言规范**：默认使用简体中文撰写文档、脚本说明、CLI 帮助与诊断提示（协议名、命令与代码标识符除外）。

---

## 2. 不可违反的核心工程红线

1. **只读探针先行，严禁盲装破坏活跃会话**：
   - 推荐或部署前，先运行 `scripts/remote_preflight.py` 查清被控端显卡/虚拟化类型、活跃 `:0` 单例 GUI 窗口（微信/Chrome/IDE）、分辨率与 `Xft.dpi` 缩放、公网 IPv6 风险及真实上行吞吐；
   - 被控端 `:0` 存在活跃桌面会话时，**严禁**重启 Display Manager（`lightdm` / `gdm3` / `sddm`）或杀死 `Xorg :0`，也**严禁**误推新建独立虚拟会话的 `xrdp` / `TigerVNC :1` 导致单例锁冲突。
2. **先立门禁再启监听，零公网裸奔**：
   - 家宽常带公网 IPv6（`240e::` / `2408::` / `2409::`），屏幕共享（`5900`）、RustDesk（`*:21118`）与 Sunshine/Apollo 默认双栈监听；必须**先启用系统防火墙私网门禁**（Linux 独立 `nftables` 表避免破坏 Docker 转发链、Windows 禁用宽泛程序规则并限定 `RemoteAddress` 含 `fd7a:115c:a1e0::/48`、macOS 挂载 `com.apple/100.remote_desktop_guard` `pf` 子锚点避免裸调 `pfctl -f` 冲掉系统 `com.apple/*` 规则），同时设置 `origin_web_ui_allowed = lan` 与 RustDesk `whitelist`，再启动服务。
   - 控制端自动配对统一经环境变量、`--password-stdin` 或交互式 `getpass` 传入（防进 shell 历史与 `ps`）；被控端初始化管理口令优先使用本机 `localhost` WebUI/GUI（若在单用户主机调用 `sunshine --creds` / `rustdesk --password` 等仅接受参数的 CLI，须免回显读入变量防进历史并说明短暂 `ps` 可见边界）。
3. **跨平台参数精确性（拒绝跨端脑补）**：
   - **Windows**：防 `49152+` Hyper-V 动态端口抢占（固定 `39200` 端口族），Apollo `dd_resolution_option = auto`（勿写 `automatic`），RustDesk 直连项位于 `RustDesk2.toml` 的 `[options]` 下；
   - **Linux (X11 + NVIDIA)**：使用 `capture = nvfbc`（Xorg 独占下 `kms` 无法枚举平面），并用 `nvidia-settings CurrentMetaMode` 实现动态视口切换（纯 AMD/Intel 主机则改用 `vaapi`）；
   - **macOS（主控端 + 被控端）**：客户端遵守 Moonlight `plist` 全小写键名规范（`mouseacceleration`、`videocfg`、`windowmode`、`packetsize`、`yuv444`、`quitAppAfter`）并调用 `/Applications/Moonlight.app/Contents/MacOS/Moonlight` 原路径；被控端双 Apple Silicon 首推原生屏幕共享高性能模式（须同时放行 TCP `5900` + UDP `5900–5902`），跨平台被控用 RustDesk / Sunshine（`encoder = videotoolbox`、`av1_mode = 0` + `BlackHole 2ch`）并遵守 SIP/TCC 图形会话授权边界（严禁脚本篡改 `TCC.db`）；
   - **硬件编解码真相**：① `av1_nvenc` 不支持 `YUV 4:4:4`（仅 `hevc_nvenc` / `h264_nvenc` 支持）；② Apple Silicon `VideoToolbox` 仅具备 H.264/HEVC 硬件编码（M3+ 的 AV1 仅限硬件解码，无硬件编码器，连 Mac 被控端必须用 `HEVC`）。
4. **隐私与安全零泄露（公开仓库特别红线）**：
   - 严禁向本仓库提交任何真实公网 IP、真实个人 Tailscale IP、完整 IPv6 地址、私有域名、真实设备序列号/UUID、RustDesk ID、个人真实 SSH 别名或任何密码/Token；
   - 文档与脚本示例统一使用 RFC 保留文档地址（`192.168.1.10`、`100.64.0.10`、`203.0.113.10`、`2001:db8::10`）与显式占位符（`<SSH_HOST>`、`<TAILSCALE_IP>`、`<PASSWORD>`）。

---

## 3. 每次改动必跑验证

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -c "import ast, pathlib; [ast.parse(p.read_text()) for p in pathlib.Path('scripts').glob('*.py')]; print('AST OK')"
PYTHONDONTWRITEBYTECODE=1 python3 scripts/remote_preflight.py --help
PYTHONDONTWRITEBYTECODE=1 python3 scripts/remote_preflight.py local --anonymize
PYTHONDONTWRITEBYTECODE=1 python3 scripts/smart_moonlight.py --help
PYTHONDONTWRITEBYTECODE=1 python3 scripts/smart_moonlight.py stream --help
PYTHONDONTWRITEBYTECODE=1 python3 scripts/smart_moonlight.py pair --help
PYTHONDONTWRITEBYTECODE=1 python3 scripts/smart_moonlight.py test-clipboard --help
```
