$ErrorActionPreference = 'Stop'
$taskName = 'GTAGeo full 0630-foggy 18563'
$root = Join-Path $env:LOCALAPPDATA 'GTAGeo\static-foggy-20261226'
$binary = Join-Path $env:USERPROFILE 'GitHub\GTAGeo-O16W\.venv\Scripts'
$python = Join-Path $binary 'python.exe'
$pythonw = Join-Path $binary 'pythonw.exe'
$controller = Join-Path $root 'variant.py'
if ($env:COMPUTERNAME -ne 'O16W' -or $env:USERNAME -ne 'hocbu') { throw 'Expected O16W interactive user' }
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'Task already exists' }
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw 'Expected windowless interpreter' }
& $python -B $controller check
if ($LASTEXITCODE -ne 0) { throw 'Fog preflight failed' }
$arguments = '-B -c "import subprocess,sys;sys.exit(subprocess.call(sys.argv[1:],creationflags=subprocess.CREATE_NO_WINDOW))" "{0}" -B -u "{1}" tick' -f $python, $controller
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $root
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$periodic = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(3) -RepetitionInterval (New-TimeSpan -Minutes 3)
$login = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($periodic,$login) -Settings $settings -Principal $principal -Description 'O16W priority 06:30 FOGGY expansion. Skip known crash locations and verify eligible stations. Resume from verified local receipts, preserve the battery guard, disable after final readback.' | Out-Null
Export-ScheduledTask -TaskName $taskName | Set-Content -LiteralPath (Join-Path $root 'scheduler.xml') -Encoding Unicode
Start-ScheduledTask -TaskName $taskName
Get-ScheduledTask -TaskName $taskName | Select-Object TaskName,State
