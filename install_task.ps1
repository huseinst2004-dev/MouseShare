# Run in an ADMIN PowerShell. Starts MouseShare at logon with highest privileges
# (so it can also control elevated windows / UAC prompts on the interactive desktop).
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this script as Administrator."
}
$py = (Get-Command pythonw.exe -ErrorAction Stop).Source
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$PSScriptRoot\main.py`" --autostart" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "MouseShare" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force
Write-Host "Installed. Remove with: Unregister-ScheduledTask -TaskName MouseShare -Confirm:`$false"
