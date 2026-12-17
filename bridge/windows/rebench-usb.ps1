<#
Hand a USB adapter (USB-serial, CH341A, ST-Link, logic analyzer...) to the RE Bench bridge running in WSL.
While attached, Windows itself can't use the device; run with -Detach to give it back.

Run in PowerShell AS ADMINISTRATOR:
    powershell -ExecutionPolicy Bypass -File rebench-usb.ps1            list devices and pick one
    ... rebench-usb.ps1 -BusId 2-3                                     attach that one
    ... rebench-usb.ps1 -BusId 2-3 -Keep                               re-attach it whenever it is plugged in again
    ... rebench-usb.ps1 -BusId 2-3 -Detach                             give it back to Windows
#>
param([string]$BusId = "", [switch]$Keep, [switch]$Detach)
$ErrorActionPreference = "Stop"
$Distro = "rebench-bridge"
if (-not (Get-Command usbipd -ErrorAction SilentlyContinue)) {
    throw "usbipd-win is not installed. Run: winget install --exact --id dorssel.usbipd-win"
}
if (-not $BusId) {
    & usbipd list
    Write-Host ""
    Write-Host "Never pick your keyboard, mouse, or the drive Windows runs from." -ForegroundColor Yellow
    $BusId = (Read-Host "BUSID of the adapter to hand to the bridge (blank to stop)").Trim()
    if (-not $BusId) { exit 0 }
}
if ($Detach) {
    & usbipd detach --busid $BusId
    Get-ScheduledTask -TaskName "RE Bench USB $BusId" -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false
    Write-Host "$BusId is back with Windows."
    exit 0
}
# make sure the bridge's WSL is running, then share (once) and attach
& wsl.exe -d $Distro -u root -- true
& usbipd bind --busid $BusId
if ($LASTEXITCODE -ne 0) { throw "usbipd bind failed for $BusId" }
if ($Keep) {
    # usbipd's auto-attach loop, started at logon without a window
    $act = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\conhost.exe" `
        -Argument "--headless usbipd attach --wsl --auto-attach --busid $BusId"
    $trg = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
    Register-ScheduledTask -TaskName "RE Bench USB $BusId" -Action $act -Trigger $trg -Settings $set -RunLevel Highest -Force | Out-Null
    Start-ScheduledTask -TaskName "RE Bench USB $BusId"
    Start-Sleep 4
} else {
    & usbipd attach --wsl --busid $BusId
    if ($LASTEXITCODE -ne 0) { throw "usbipd attach failed for $BusId" }
    Start-Sleep 3
}
Write-Host "Attached. What the bridge sees now:" -ForegroundColor Green
& wsl.exe -d $Distro -u root -- sh -c "lsusb; ls /dev/serial/by-id 2>/dev/null"
Write-Host "Reload RE Bench's Hardware page; tick the device in a project to use it."
