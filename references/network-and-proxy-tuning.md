# 网络组网、代理防冲突与内核加速手册

## 1. Tailscale P2P 直连原理与流量边界

- **UDP 打洞直连**：两端向协调服务器交换公钥与 NAT 端点后直接发起 WireGuard UDP 点对点握手。打洞成功后协调服务器退出，同城宽带直连延迟通常仅 **3–20 ms**，流量完全跑在自有宽带上，零中转限速。
- **移动热点流量提醒**：Wi-Fi/有线包月宽带 0 额外费用；若用手机 4G/5G 热点串流，消耗参考：
  - `1080P @ 8 Mbps` ≈ **3.6 GB / 小时**
  - `2.5K @ 12 Mbps` ≈ **5.4 GB / 小时**
  - `3K/4K @ 15–30 Mbps` ≈ **6.7–13.5 GB / 小时**

---

## 2. Clash Verge Rev v2 / Mihomo 三层精准防冲突补丁

### 两类典型误配灾难
1. **未配排除被代理劫持**：开启 `TUN + Fake-IP` 后，`*.tailscale.com` 解析为 `198.18.x.x` 假 IP 导致 `NoState` 卡死，或远程桌面流量绕道境外代理节点变成“假直连”（延迟 200ms+）。
2. **一刀切直连导致海外 DERP 握手阻断**：若粗暴写入 `PROCESS-NAME,tailscaled.exe,DIRECT` 或 `DOMAIN-SUFFIX,tailscale.com,DIRECT`，在部分阻断海外 DERP（TCP 443）的国内外部 Wi-Fi 下，连最初的 disco 信令都无法经 DERP 交换，导致 `tailscale status` 全部超时（`rx 0`）。

### Windows / Linux 代理端黄金解法（全局扩展脚本 `Script.js`）
> **安全与避坑**：
> 1. Clash Verge Rev v2 的 `Merge.yaml` **不会解析 `prepend-rules`**，必须写入 `profiles/Script.js`。
> 2. **切勿写不绑进程的裸 `DST-PORT,3478,DIRECT`**（否则浏览器 WebRTC STUN 查询也会绕过代理直连泄露本机真实公网 IP）；应通过 `AND` 规则将 UDP 直连严格限定在 `tailscaled` 进程上！

```javascript
function main(config, profileName) {
  const blockedBlanketRules = new Set([
    "PROCESS-NAME,tailscaled.exe,DIRECT",
    "PROCESS-NAME,tailscale-ipn.exe,DIRECT",
    "PROCESS-NAME,tailscaled,DIRECT",
    "DOMAIN-SUFFIX,tailscale.com,DIRECT",
    "DOMAIN-SUFFIX,tailscale.io,DIRECT",
  ]);

  const directRules = [
    "IP-CIDR,100.64.0.0/10,DIRECT,no-resolve",
    "IP-CIDR6,fd7a:115c:a1e0::/48,DIRECT,no-resolve",
    "DOMAIN-SUFFIX,ts.net,DIRECT",
    // 严格按进程仅将 Tailscale 的 UDP（STUN + WireGuard 打洞）直连；TCP 443 放行走代理完成初始 DERP 握手
    "AND,((PROCESS-NAME,tailscaled.exe),(NETWORK,UDP)),DIRECT",
    "AND,((PROCESS-NAME,tailscaled),(NETWORK,UDP)),DIRECT",
    "PROCESS-NAME,RustDesk.exe,DIRECT",
    "PROCESS-NAME,RustDesk,DIRECT",
    "PROCESS-NAME,Moonlight.exe,DIRECT",
    "PROCESS-NAME,Moonlight,DIRECT",
    "PROCESS-NAME,mstsc.exe,DIRECT",
    "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
    "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
  ];

  const existing = (Array.isArray(config.rules) ? config.rules : []).filter(
    (r) => !blockedBlanketRules.has(r)
  );
  const existingSet = new Set(existing);
  config.rules = [...directRules.filter((r) => !existingSet.has(r)), ...existing];

  if (config.tun && typeof config.tun === "object") {
    const excludeCidrs = ["10.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12", "100.64.0.0/10", "fd7a:115c:a1e0::/48"];
    const curEx = Array.isArray(config.tun["route-exclude-address"]) ? config.tun["route-exclude-address"] : [];
    const exSet = new Set(curEx);
    config.tun["route-exclude-address"] = [...curEx, ...excludeCidrs.filter((c) => !exSet.has(c))];
  }

  if (config.dns && typeof config.dns === "object") {
    const filterDomains = ["+.tailscale.com", "+.tailscale.io", "+.ts.net", "*.lan", "*.local"];
    const curF = Array.isArray(config.dns["fake-ip-filter"]) ? config.dns["fake-ip-filter"] : [];
    const fSet = new Set(curF);
    config.dns["fake-ip-filter"] = [...curF, ...filterDomains.filter((d) => !fSet.has(d))];
  }
  return config;
}
```

### macOS 特有网络机制与双网卡旧 NAT 五元组锁死排障
1. **不要盲怪 macOS Clash `utun`**：macOS 版 Tailscale（System Extension `NEPacketTunnelProvider`）的外层 WireGuard UDP 套接字天然绑定物理出口绕开 Clash `utun`（可通过 Mihomo `/connections` 规则命中增量 `+0` 核实），无需往 macOS 路由表强塞整表 `geoip-cn`。
2. **真凶：同子网双网卡（有线 + Wi-Fi）切换锁死旧 `41641` NAT 表项**：
   - 笔记本在同一路由器下从 Wi-Fi 切到千兆有线扩展坞（或双开同网段 IP）时，路由器 `nf_conntrack` 中旧内网 IP 的 `41641` UDP 映射在超时前会丢弃回包，表现为两端 `MappingVariesByDestIP: false`（Easy NAT）却死活只能走 DERP 中继。
   - **根治**：可将常驻被控端 `/etc/default/tailscaled` 设为 `PORT="41642"` 避开冲突五元组；**凡修改 `tailscaled` 监听端口，必须同步检查家里主路由透明代理与全网代理订阅白名单，防止新端口掉回透明代理区间**！

---

## 3. 家庭主路由透明代理（OpenWrt Nikki / OpenClash）放行红线

若被控主机位于运行 OpenWrt Nikki / OpenClash（`TPROXY` 接管局域网 UDP）的主路由下：
- 必须在透明代理内核层放行 STUN（`UDP/3478`）与 WireGuard 监听端口（`UDP/41641-41642`），防止被控机 STUN 经海外节点错报代理公网 IP 导致同城 P2P 失效：
  ```sh
  # OpenWrt Nikki 示例（排除 3478 与 41641-41642）
  uci set nikki.proxy.proxy_udp_dport='0-3477 3479-41640 41643-65535'
  uci commit nikki && /etc/init.d/nikki reload
  ```

---

## 4. Linux 被控端内核传输层加速（BBR + 32MB 缓冲 + UDP GRO 持久化）

高分辨率串流（3K/4K 60fps）的 IDR 关键帧瞬时突发可达数十个 UDP 分片，Linux 默认 `4 MB` `wmem_max` 极易产生发送队列溢出丢包：

```bash
# 1. 开启 BBR + fq 与 32MB UDP/TCP 套接字缓冲区（保持单一干净配置文件，避免多文件互相覆盖）
sudo tee /etc/sysctl.d/99-tailscale-tuning.conf >/dev/null <<'EOF'
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr
net.core.rmem_max = 33554432
net.core.wmem_max = 33554432
net.core.rmem_default = 2097152
net.core.wmem_default = 2097152
net.ipv4.tcp_slow_start_after_idle = 0
EOF
sudo sysctl --system

# 2. 通过 systemd 服务持久化开启物理主网卡 UDP GRO 转发加速（重启不失效）
NETDEV=$(ip -4 route show default | awk '{print $5; exit}')
sudo tee /etc/systemd/system/tailscale-udp-gro.service >/dev/null <<EOF
[Unit]
Description=Enable UDP GRO forwarding on primary NIC ($NETDEV) for Tailscale
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/sbin/ethtool -K $NETDEV rx-udp-gro-forwarding on rx-gro-list off
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now tailscale-udp-gro.service
```

---

## 5. 严苛对称 NAT 兜底方案对比（私有 DERP vs EasyTier）

- **首选：国内轻量云服务器自建带 `--verify-clients` 鉴权的私有 Tailscale DERP**：
  - 独立监听高位 HTTPS 端口（如 `18443/tcp`）与 `3478/udp` STUN，与同机 `80/443` Web 服务共存，在两端均为对称 NAT（5G 热点/酒店）时提供 10–30ms 同城中继兜底。
  - **注意轻量机带宽上限**：若私有 DERP 带宽仅 `3–5 Mbps`，Moonlight 必须通过 `smart_moonlight.py` 自动切至 `3.2 Mbps` 保底档或改用动态码率的 RustDesk，否则高码率流必黑屏。
- **备选：EasyTier 国内 P2P 打洞**：
  - 仅在极端跨网对端必须打穿对称 NAT 跑大带宽时加装；跑 Moonlight 时两端**必须启用真虚拟网卡（`no_tun = false`）**，不可用 `--no-tun` 端口映射（RTSP `<LocalIP>` 握手限制）。
