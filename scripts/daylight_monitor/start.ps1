# Start the local dashboard independently of the capture or its dispatcher.
param(
    [string] $Python = "$PSScriptRoot\..\..\..\GTAGeo-O16W\.venv\Scripts\pythonw.exe",
    [ValidateRange(1024,65535)][int] $Port = 8791
)

$ErrorActionPreference = 'Stop'
$url = "http://127.0.0.1:$Port/"
function Test-DaylightMonitor {
    try {
        $live = Invoke-RestMethod -Uri ($url + 'api/live') -TimeoutSec 2
        return ($live.total -eq 18563 -and $null -ne $live.done -and $null -ne $live.phases)
    } catch { return $false }
}
if (Test-DaylightMonitor) {
    Write-Output "Already running at $url"
    return
}

$exe = (Resolve-Path -LiteralPath $Python).Path
$monitor = Start-Process -FilePath $exe -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -ArgumentList @('-B', 'server.py', '--port', $Port)
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 300
    if ($monitor.HasExited) { break }
    if (Test-DaylightMonitor) {
        Write-Output "Daylight capture monitor running at $url"
        return
    }
}
throw 'Monitor did not respond. Run server.py in a console to see the startup error.'
