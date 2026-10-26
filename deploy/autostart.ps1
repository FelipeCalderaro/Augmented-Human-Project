# Start with Windows as a per-user Task Scheduler logon task (no admin needed). It replaces the plain Run-key
# entry, which Windows starts as early as it can after sign-in and never retries: the task waits 30 s for the
# desktop and LM Studio to settle, and restarts ah-ui up to 3 times if it crashes.
#   autostart.ps1 -Exe "<install>\ah-ui.exe" -State on|off
param([Parameter(Mandatory)][string]$Exe, [ValidateSet("on", "off")][string]$State = "on")
$ErrorActionPreference = "Stop"
$name = "Augmented Human"
$off = Join-Path $env:LOCALAPPDATA "AugmentedHuman\autostart-off"  # the user's choice survives reinstalls

# The old Run-key entry (tauri-plugin-autostart) would start a second copy.
Remove-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name $name -ErrorAction SilentlyContinue
Remove-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" -Name $name -ErrorAction SilentlyContinue

if ($State -eq "off") {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    New-Item -ItemType File -Force $off | Out-Null
    exit 0
}
$user = "$env:USERDOMAIN\$env:USERNAME"
# Quoted: the install folder has a space ("Augmented Human"), and unquoted the task looks for "...\Augmented"
# and fails with 0x80070002 (file not found).
$action = New-ScheduledTaskAction -Execute "`"$Exe`"" -WorkingDirectory (Split-Path $Exe)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = "PT30S"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description "Starts Augmented Human (the avatar, livekit-server and ah-core) when you sign in." -Force | Out-Null
Remove-Item $off -ErrorAction SilentlyContinue
"Start with Windows: on ($Exe, 30 s after sign-in)"
