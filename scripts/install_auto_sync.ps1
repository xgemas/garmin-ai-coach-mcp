param(
    [ValidatePattern('^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')]
    [string]$DailyAt = '10:00'
)
$ErrorActionPreference = 'Stop'
$coachRoot = Split-Path -Parent $PSScriptRoot
$coachPython = Join-Path $coachRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $coachPython)) { throw 'Install the project virtual environment first.' }
$coachTaskName = 'Garmin AI Coach Auto Sync'
$coachUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$coachExisting = Get-ScheduledTask -TaskName $coachTaskName -ErrorAction SilentlyContinue
if ($coachExisting) {
    if ($coachExisting.Actions.Execute -ne $coachPython -or $coachExisting.Actions.Arguments -ne '-m garmin_ai_coach.autosync') {
        throw 'An unrelated task uses this name; it was not changed.'
    }
}
$coachAction = New-ScheduledTaskAction -Execute $coachPython -Argument '-m garmin_ai_coach.autosync' -WorkingDirectory $coachRoot
$coachDaily = New-ScheduledTaskTrigger -Daily -At $DailyAt
$coachPrincipal = New-ScheduledTaskPrincipal -UserId $coachUser -LogonType Interactive -RunLevel Limited
$coachSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $coachTaskName -Action $coachAction -Trigger $coachDaily -Principal $coachPrincipal -Settings $coachSettings -Description "Daily at $DailyAt in the host local timezone: refresh this local Garmin installation." -Force | Out-Null
Get-ScheduledTask -TaskName $coachTaskName | Select-Object TaskName, State
