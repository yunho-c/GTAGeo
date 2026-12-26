# Start the local dashboard independently of the capture or its dispatcher.
param(
    [string] $Python = "$PSScriptRoot\..\..\..\GTAGeo-O16W\.venv\Scripts\pythonw.exe",
    [ValidateRange(1024,65535)][int] $Port = 8791,
    [ValidateSet('daylight','1830-rain','0630-foggy','2200-overcast')][string] $DefaultWeather = 'daylight'
)

$ErrorActionPreference = 'Stop'
$url = "http://127.0.0.1:$Port/"
function Test-WeatherMonitor {
    try {
        $live = Invoke-RestMethod -Uri ($url + 'api/live') -TimeoutSec 2
        return ($live.total -eq 18563 -and $live.runs.Count -eq 4 -and $live.condition[0] -eq $DefaultWeather)
    } catch { return $false }
}
if (Test-WeatherMonitor) {
    Write-Output "Already running at $url"
    return
}

$exe = (Resolve-Path -LiteralPath $Python).Path
$monitor = Start-Process -FilePath $exe -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -ArgumentList @('-B', 'server.py', '--port', $Port, '--default-weather', $DefaultWeather)
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 300
    if ($monitor.HasExited) { break }
    if (Test-WeatherMonitor) {
        Write-Output "Weather capture monitor running at $url"
        return
    }
}
throw 'Monitor did not respond. Run server.py in a console to see the startup error.'
