<#
RE Bench hardware bridge on Windows 10/11.

The bridge is Linux software, so this runs it inside WSL2 in its own small Debian called "rebench-bridge"
(your other WSL distros are not touched). USB adapters are handed to it with usbipd-win: see rebench-usb.ps1.

Run in PowerShell AS ADMINISTRATOR, from anywhere:
    powershell -ExecutionPolicy Bypass -File <path>\bridge\windows\setup.ps1

Options:
    -ServerAddress 10.0.0.62   the RE Bench server, allowed through the firewall besides Tailscale (100.64.0.0/10)
    -Address 100.x.y.z         address RE Bench uses to reach this PC (default: its Tailscale address, else its LAN address)
The bridge listens on every interface of the WSL side; the firewall rule only lets Tailscale and the server in.
Re-running it updates the bridge and keeps the token.
#>
param(
    [string]$ServerAddress = "10.0.0.62",
    [string]$Address = "",
    [int]$Port = 8765
)
$ErrorActionPreference = "Stop"
$Distro = "rebench-bridge"
$BridgeDir = Split-Path -Parent $PSScriptRoot

function Step($t) { Write-Host "== $t" -ForegroundColor Cyan }

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw "Run this in PowerShell opened as administrator." }
if (-not (Test-Path (Join-Path $BridgeDir "install.sh"))) { throw "Can't find install.sh next to the windows folder ($BridgeDir)." }
$build = [Environment]::OSVersion.Version.Build
if ($build -lt 22621) {
    Write-Warning "Windows build ${build}: mirrored networking needs Windows 11 22H2 or newer. On older Windows, RE Bench can't reach the bridge without extra port forwarding."
}

Step "WSL"
& wsl.exe --status *> $null
if ($LASTEXITCODE -ne 0) {
    & wsl.exe --install --no-distribution
    Write-Host "WSL was just installed. Restart Windows, then run this script again." -ForegroundColor Yellow
    exit 0
}
& wsl.exe --update *> $null

Step "Debian for the bridge ($Distro)"
$have = (& wsl.exe --list --quiet) -replace "`0", "" | ForEach-Object { $_.Trim() } | Where-Object { $_ }
if ($have -notcontains $Distro) {
    & wsl.exe --install --distribution Debian --name $Distro --no-launch
    if ($LASTEXITCODE -ne 0) { throw "Could not install Debian as '$Distro' (needs a recent WSL: run 'wsl --update')." }
    $have = (& wsl.exe --list --quiet) -replace "`0", "" | ForEach-Object { $_.Trim() } | Where-Object { $_ }
    if ($have -notcontains $Distro) { throw "Debian was downloaded but not registered as '$Distro'. Run 'wsl --update' and try again." }
}
function InDistro([string]$cmd) {
    & wsl.exe -d $Distro -u root -- sh -c $cmd
    if ($LASTEXITCODE -ne 0) { throw "failed inside WSL: $cmd" }
}
# systemd runs the bridge service and udev (which names /dev/serial/by-id)
InDistro "printf '[boot]\nsystemd=true\n[user]\ndefault=root\n[automount]\noptions=metadata\n' > /etc/wsl.conf"

Step "networking (.wslconfig)"
$cfg = Join-Path $env:USERPROFILE ".wslconfig"
$text = if (Test-Path $cfg) { Get-Content $cfg -Raw } else { "" }
if ($text -match '(?im)^\s*networkingMode\s*=\s*mirrored') {
    Write-Host "already mirrored"
} else {
    Write-Host "RE Bench needs to reach the bridge from your network, so WSL is switched to 'mirrored' networking."
    Write-Host "This applies to ALL your WSL distros (and Docker Desktop's WSL backend). It is Microsoft's recommended mode on Windows 11."
    if ((Read-Host "Change $cfg ? (y/n)") -ne "y") { throw "Stopped: the bridge can't be reached without mirrored networking." }
    if (Test-Path $cfg) { Copy-Item $cfg "$cfg.before-rebench" -Force; Write-Host "backup: $cfg.before-rebench" }
    if ($text -match '(?im)^\s*networkingMode\s*=') {
        $text = $text -replace '(?im)^\s*networkingMode\s*=.*$', 'networkingMode=mirrored'
    } elseif ($text -match '(?im)^\[wsl2\][ \t]*$') {
        $text = $text -replace '(?im)^\[wsl2\][ \t]*$', "[wsl2]`r`nnetworkingMode=mirrored"
    } else {
        $text = $text.TrimEnd() + "`r`n[wsl2]`r`nnetworkingMode=mirrored`r`n"
    }
    Set-Content -Path $cfg -Value $text.TrimStart() -Encoding ascii
}
& wsl.exe --shutdown
Start-Sleep 3

Step "address"
if (-not $Address) {
    $ts = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -like "100.*" -and $_.InterfaceAlias -like "*Tailscale*" } | Select-Object -First 1
    if ($ts) { $Address = $ts.IPAddress }
    else {
        $r = Get-NetRoute -DestinationPrefix "0.0.0.0/0" | Sort-Object RouteMetric | Select-Object -First 1
        $Address = (Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $r.InterfaceIndex | Select-Object -First 1).IPAddress
    }
}
Write-Host "RE Bench will reach this PC at ${Address}:$Port"

Step "install the bridge inside WSL"
$wslPath = (& wsl.exe -d $Distro -u root -- wslpath -a ($BridgeDir -replace '\\', '/')).Trim()
InDistro "cd '$wslPath' && LISTEN=0.0.0.0 PORT=$Port ADVERTISE=${Address}:$Port sh install.sh"

Step "firewall"
# Mirrored WSL traffic goes through the Hyper-V firewall: allow the bridge port only from Tailscale and the server
$vmId = "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}"
Get-NetFirewallHyperVRule -Name "RebenchBridge" -ErrorAction SilentlyContinue | Remove-NetFirewallHyperVRule
New-NetFirewallHyperVRule -Name "RebenchBridge" -DisplayName "RE Bench hardware bridge" -Direction Inbound `
    -VMCreatorId $vmId -Protocol TCP -LocalPorts $Port -RemoteAddresses @("100.64.0.0/10", $ServerAddress) -Action Allow | Out-Null

Step "start with Windows"
# WSL stops a distro when nothing uses it; this keeps it running from logon, without a window
$act = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\conhost.exe" `
    -Argument "--headless $env:WINDIR\System32\wsl.exe -d $Distro -u root -- sleep infinity"
$trg = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "RE Bench bridge" -Action $act -Trigger $trg -Settings $set -Force | Out-Null
Start-ScheduledTask -TaskName "RE Bench bridge"
Start-Sleep 5

Step "check"
$tok = (& wsl.exe -d $Distro -u root -- python3 -c "import json;print(json.load(open('/etc/rebench-bridge/config.json'))['token'])").Trim()
try {
    $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -Headers @{ Authorization = "Bearer $tok" } -TimeoutSec 10
    Write-Host "bridge $($h.version) answering as $($h.host)" -ForegroundColor Green
} catch {
    Write-Warning "The bridge did not answer yet: $($_.Exception.Message)"
    Write-Warning "Look at: wsl -d $Distro -u root -- journalctl -u rebench-bridge -n 30"
}
if (-not (Get-Command usbipd -ErrorAction SilentlyContinue)) {
    Write-Host "Installing usbipd-win (hands USB adapters to the bridge)..."
    winget install --exact --id dorssel.usbipd-win --accept-source-agreements --accept-package-agreements
}
Write-Host ""
Write-Host "Done. In RE Bench open Hardware > Add a bridge:" -ForegroundColor Green
Write-Host "  Name:    $($env:COMPUTERNAME.ToLower() -replace '[^a-z0-9-]', '-')"
Write-Host "  Address: http://${Address}:$Port"
Write-Host "  Token:   $tok"
Write-Host "Plug in an adapter, then run rebench-usb.ps1 (as administrator) to hand it to the bridge."
