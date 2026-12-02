# Windows 高性能主力机部署、智能启动器与进阶补丁手册

## 1. 端口规划红线与隐性占用检测（必做）

在开启了 Hyper-V / WSL2 / Docker Desktop 的 Windows 主机上，**切勿使用默认端口（`47984–48010`）或 `49152–65535` 动态区**：
- **Hyper-V 随机保留区（`49152–65535`）**：每次重启随机锁死若干 100 端口块（`excludedportrange`），一旦撞上串流 UDP 端口，Apollo/Sunshine 在 RTSP 阶段触发崩溃（`0xc0000005`），Moonlight 报 `Starting RTSP handshake failed: Error -1`。
- **第三方软件隐性占坑（`44500–48700`）**：部分云桌面/PCDN/虚拟化组件隐性绑定，`netstat` 不可见但 `bind` 直接报错。

### 推荐黄金端口规划：`39200` 端口族
- **Apollo 主力串流**：`port = 39200`（自动派生 TCP `39195, 39200, 39201, 39221`；UDP `39209–39211, 39213`）
- **RustDesk IP 直连**：TCP `21118`
- **Windows RDP（专业版可选）**：TCP `3389`

### 部署前 PowerShell 真实 `bind` 自检脚本
```powershell
netsh int ipv4 show excludedportrange protocol=tcp
netsh int ipv4 show excludedportrange protocol=udp

foreach ($p in @(39195,39200,39201,39221,21118)) {
    try {
        $l = New-Object System.Net.Sockets.TcpListener ([System.Net.IPAddress]::Any, $p)
        $l.Start(); $l.Stop()
        Write-Host "TCP $p -> 可用" -ForegroundColor Green
    } catch { Write-Host "TCP $p -> 被占用! ($($_.Exception.Message))" -ForegroundColor Red }
}
foreach ($p in @(39209,39210,39211,39213)) {
    try {
        $u = New-Object System.Net.Sockets.UdpClient $p
        $u.Close()
        Write-Host "UDP $p -> 可用" -ForegroundColor Green
    } catch { Write-Host "UDP $p -> 被占用! ($($_.Exception.Message))" -ForegroundColor Red }
}
```

---

## 2. Apollo 0.4.6+ 生产级配置（`C:\Program Files\Apollo\config\sunshine.conf`）

从 [ClassicOldSong/Apollo Releases](https://github.com/ClassicOldSong/Apollo/releases) 安装 Windows 版（内置 SudoVDA 虚拟显示器与客户端分辨率自适应），停止 `ApolloService` 后写入 UTF-8 无 BOM 配置：

```ini
port = 39200
sunshine_name = Win-Apollo
encoder = nvenc
nvenc_preset = 4
nvenc_twopass = quarter_res
hevc_mode = 2
av1_mode = 2
virtual_sink =
headless_mode = disabled
origin_web_ui_allowed = lan
dd_configuration_option = ensure_only_display
dd_resolution_option = auto
dd_refresh_rate_option = auto
```

### 四条血泪避坑
1. **`origin_web_ui_allowed = lan`（严禁设 `wan`！）**：上游源码中 `lan` 已包含回环、RFC1918 私网与 Tailscale 双栈网段（`100.64.0.0/10`、`fc00::/7`），设 `wan` 会将 WebUI 登录口向公网 IPv6 全敞开！
2. **`dd_resolution_option` 与 `dd_refresh_rate_option` 必须写 `auto`**：误写成 `automatic` 会被静默回落为 `disabled` 导致不切分辨率。
3. **`virtual_sink =` 留空**：防止劫持静音主机本地物理音箱；核显+独显双卡机器末尾追加 `adapter_name = <独显精确名称>`。
4. **`apps.json` 自动还原**：确认 `"Desktop"` 含 `"terminate-on-pause": true`；无头主机或物理屏不支持目标宽高比时串流 `"Virtual Desktop"`。

### 免回显设凭据、收紧宽规则与私网双栈防火墙白名单
```powershell
Stop-Service ApolloService -ErrorAction SilentlyContinue
$sec = Read-Host "输入 Apollo WebUI 管理员密码" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
& "C:\Program Files\Apollo\sunshine.exe" --creds admin $plain
$plain = $null

# 先禁用系统安全中心弹窗可能自动生成的宽泛程序入站 Allow 规则，再建严格私网双栈白名单
Get-NetFirewallApplicationFilter -Program "*\Apollo\sunshine.exe" -ErrorAction SilentlyContinue |
  Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.Direction -eq "Inbound" } | Disable-NetFirewallRule

$subnets = @("192.168.0.0/16","10.0.0.0/8","172.16.0.0/12","100.64.0.0/10","127.0.0.1","::1","fd7a:115c:a1e0::/48")
Remove-NetFirewallRule -DisplayName "Apollo-TCP-In","Apollo-UDP-In","Apollo-Block-mDNS" -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName "Apollo-TCP-In" -Direction Inbound -Action Allow `
  -Protocol TCP -LocalPort @(39195,39200,39201,39221) -RemoteAddress $subnets -Profile Any | Out-Null
New-NetFirewallRule -DisplayName "Apollo-UDP-In" -Direction Inbound -Action Allow `
  -Protocol UDP -LocalPort @(39209,39210,39211,39213) -RemoteAddress $subnets -Profile Any | Out-Null

# 屏蔽 mDNS 出站广播，防止 Clash Fake-IP 解析 198.18.x.x 引发 Moonlight 每 70 秒在线/离线振荡
New-NetFirewallRule -DisplayName "Apollo-Block-mDNS" -Direction Outbound -Action Block `
  -Program "C:\Program Files\Apollo\sunshine.exe" -Protocol UDP -RemotePort 5353 | Out-Null

Start-Service ApolloService
```

---

## 3. Windows RustDesk `21118` 直连配置与防火墙收紧

1. **服务账户决定配置目录**：
   - `LocalService`：`C:\Windows\ServiceProfiles\LocalService\AppData\Roaming\RustDesk\config\`
   - `LocalSystem`：`C:\Windows\System32\config\systemprofile\AppData\Roaming\RustDesk\config\`
   - 推荐直接用被控端 GUI「设置 → 安全」设置固定密码、开启「允许 IP 直接访问（21118）」并填入 IP 白名单；若手动编辑配置，`direct-server = 'Y'`、`direct-access-port = '21118'`、`whitelist = '...'` 位于 **`RustDesk2.toml` 的 `[options]` 节下**。
2. **清理残留进程并收紧入站防火墙**：
   ```powershell
   taskkill /F /IM RustDesk.exe 2>$null
   Restart-Service RustDesk
   Get-NetFirewallApplicationFilter -Program "*\RustDesk\rustdesk.exe" -ErrorAction SilentlyContinue |
     Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.Direction -eq "Inbound" } | Disable-NetFirewallRule
   New-NetFirewallRule -DisplayName "RustDesk-Direct-In" -Direction Inbound -Action Allow `
     -Protocol TCP -LocalPort 21115-21119 `
     -RemoteAddress @("100.64.0.0/10","192.168.0.0/16","10.0.0.0/8","172.16.0.0/12","fd7a:115c:a1e0::/48") -Profile Any | Out-Null
   ```

---

## 4. Windows 控制端三档智能选线启动器（`C:\Tools\smart_stream.ps1`）

若控制端为 Windows 笔记本且未装 Python，可直接使用以下原生 PowerShell 启动器（内置非虚拟网卡网段校验 + HTTP `GET /serverinfo` 防 Clash TUN 假握手 + 局域网/P2P/DERP 三档自适应）：

```powershell
param(
    [ValidateSet("Game", "Game4K", "Video")][string]$Mode = "Game",
    [switch]$ForceRemote,
    [switch]$DryRun
)
$ApolloUUID     = "<替换为 HKCU:\Software\Moonlight Game Streaming Project\Moonlight\hosts 下的 uuid>"
$ApolloPort     = 39200
$LanIP          = "192.168.1.10"
$LanPrefix      = "192.168.1."
$TailscaleIP    = "100.64.0.10"
$VideoCodec     = "AV1"
$DefaultRes     = "2560x1600"
$AppName        = "Desktop"
$WanBitrateKbps = 15000
$MoonlightExe   = "C:\Program Files\Moonlight Game Streaming\Moonlight.exe"

function Has-PhysicalLanSubnet([string]$Prefix) {
    $nics = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
      Where-Object { $_.InterfaceAlias -notmatch 'Tailscale|Clash|Mihomo|Wintun|Virtual|WSL|Hyper-V|VPN' }
    foreach ($n in $nics) { if ($n.IPAddress -like "$Prefix*") { return $true } }
    return $false
}

function Test-ApolloHttp([string]$TargetHost, [int]$Port, [int]$TimeoutMs = 800) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $ar = $c.BeginConnect($TargetHost, $Port, $null, $null)
        if (-not $ar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) { $c.Close(); return @{ Ok=$false; Ms=9999 } }
        $c.EndConnect($ar); $c.ReceiveTimeout = $TimeoutMs; $ns = $c.GetStream()
        $req = [Text.Encoding]::ASCII.GetBytes("GET /serverinfo HTTP/1.1`r`nHost: ${TargetHost}:${Port}`r`nConnection: close`r`n`r`n")
        $ns.Write($req, 0, $req.Length)
        $ms_mem = New-Object IO.MemoryStream; $buf = New-Object byte[] 2048
        while (($r = $ns.Read($buf, 0, $buf.Length)) -gt 0) { $ms_mem.Write($buf, 0, $r); if ($ms_mem.Length -gt 8192) { break } }
        $sw.Stop(); $c.Close()
        $body = [Text.Encoding]::UTF8.GetString($ms_mem.ToArray())
        if ($body -match 'status_code="200"') { return @{ Ok=$true; Ms=[math]::Round($sw.Elapsed.TotalMilliseconds,1) } }
    } catch {}
    return @{ Ok=$false; Ms=9999 }
}

$sel = $null
if (-not $ForceRemote -and (Has-PhysicalLanSubnet $LanPrefix)) {
    $lan = Test-ApolloHttp $LanIP $ApolloPort 600
    if ($lan.Ok) {
        $res = if ($Mode -eq "Game4K") { "3840x2160" } else { $DefaultRes }
        $br  = if ($Mode -eq "Game4K") { 100000 } else { 60000 }
        $sel = @{ Tag="局域网高速直连"; Host=$LanIP; Res=$res; Fps=60; Br=$br; Pkt=1392 }
    }
}
if (-not $sel) {
    $ping = & tailscale ping -c 4 --timeout=2s $TailscaleIP 2>$null
    $isDirect = ($ping | Where-Object { $_ -match 'pong from .* via (?!DERP|peer-relay)' }).Count -gt 0
    $tsOk = (Test-ApolloHttp $TailscaleIP $ApolloPort 2000).Ok
    if (-not $tsOk) { Write-Error "无法连接 $TailscaleIP`:$ApolloPort"; exit 1 }
    if ($isDirect) {
        $res = if ($Mode -eq "Game4K") { "3840x2160" } else { $DefaultRes }
        $sel = @{ Tag="Tailscale P2P 直连"; Host=$TailscaleIP; Res=$res; Fps=60; Br=$WanBitrateKbps; Pkt=1024 }
    } else {
        $sel = @{ Tag="Tailscale 中继保底档"; Host=$TailscaleIP; Res="1920x1080"; Fps=30; Br=3200; Pkt=1024 }
    }
}

$argsList = @(
    "--resolution", $sel.Res, "--fps", "$($sel.Fps)", "--bitrate", "$($sel.Br)",
    "--packet-size", "$($sel.Pkt)", "--video-codec", $VideoCodec, "--video-decoder", "hardware",
    "--display-mode", $(if ($Mode -eq "Video") { "windowed" } else { "borderless" }),
    "--frame-pacing", "--keep-awake", "--quit-after", "--capture-system-keys", "never",
    "stream", "$($sel.Host):$ApolloPort", "`"$AppName`""
)
Write-Host "[$($sel.Tag)] $($sel.Res)@$($sel.Fps)fps | $($sel.Br/1000) Mbps" -ForegroundColor Green
if ($DryRun) { Write-Host "`"$MoonlightExe`" $($argsList -join ' ')"; exit 0 }
Start-Process -FilePath $MoonlightExe -ArgumentList $argsList
```

---

## 5. 进阶补丁：蓝牙耳机防冲突、语音直投思路与 SudoVDA 幽灵屏清理

- **戴蓝牙耳机（Bose / Sony / AirPods）语音输入失灵**：在经典「声音」面板中，**播放**保持蓝牙 Stereo 立体声；**录制**取消笔记本内置「麦克风阵列」静音，并同时设为 **默认设备** 与 **默认通信设备**，防止蓝牙 HFP 抢占。
- **清理 SudoVDA（固定驱动硬件 ID `SMKD1CE`）幽灵虚拟显示器残留**：
  ```powershell
  Stop-Service ApolloService -Force -ErrorAction SilentlyContinue
  foreach ($root in @(
    "HKLM:\SYSTEM\CurrentControlSet\Control\GraphicsDrivers\Configuration",
    "HKLM:\SYSTEM\CurrentControlSet\Control\GraphicsDrivers\Connectivity",
    "HKLM:\SYSTEM\CurrentControlSet\Control\GraphicsDrivers\ScaleFactors"
  )) {
    Get-ChildItem $root -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -like '*SMKD1CE*' } |
      Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
  }
  Get-PnpDevice -Class Monitor -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'DISPLAY\SMKD1CE*' } |
    ForEach-Object { & pnputil.exe /remove-device $_.InstanceId }
  Start-Service ApolloService
  ```
