param([Parameter(Mandatory=$true)][ValidatePattern('^\d{8}$')][string]$Stamp)
$ErrorActionPreference = 'Stop'
$taskName = 'GTAGeo full 2200-overcast 18563'
$root = Join-Path $env:LOCALAPPDATA "GTAGeo\static-overcast-$Stamp"
$binary = Join-Path $env:USERPROFILE 'GitHub\GTAGeo-O16W\.venv\Scripts'
$python = Join-Path $binary 'python.exe'
$pythonw = Join-Path $binary 'pythonw.exe'
$controller = Join-Path $root 'variant.py'
if ($env:COMPUTERNAME -ne 'O16W' -or $env:USERNAME -ne 'hocbu') { throw 'Expected O16W interactive user' }
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'Task already exists' }
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw 'Expected windowless interpreter' }
$job = Get-Content -LiteralPath (Join-Path $root 'queued.json') -Raw | ConvertFrom-Json
if ($job.task -ne $taskName -or $job.after -ne 'static-foggy-20261226' -or $job.reserve_bytes -ne 2GB) {
    throw 'Expected a space-limited overcast pass after fog'
}
& $python -B $controller check
if ($LASTEXITCODE -ne 0) { throw 'Overcast preflight failed' }
$arguments = '-B -c "import subprocess,sys;sys.exit(subprocess.call(sys.argv[1:],creationflags=subprocess.CREATE_NO_WINDOW))" "{0}" -B -u "{1}" tick' -f $python, $controller
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $root
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$periodic = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(3) -RepetitionInterval (New-TimeSpan -Minutes 3)
$login = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
$description = 'O16W priority 22:00 OVERCAST after verified 06:30 fog closeout. Skip recurring crashes. Disable at the E: reserve or after final verification.'
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($periodic,$login) -Settings $settings -Principal $principal -Description $description | Out-Null
Export-ScheduledTask -TaskName $taskName | Set-Content -LiteralPath (Join-Path $root 'scheduler.xml') -Encoding Unicode
Start-ScheduledTask -TaskName $taskName
Get-ScheduledTask -TaskName $taskName | Select-Object TaskName,State
