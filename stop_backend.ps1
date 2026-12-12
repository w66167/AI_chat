# Stop only a listener started with this project's absolute backend/run.py path.
param([ValidateRange(1, 65535)][int]$Port = 8000)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$entry = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'backend\run.py')).Path
$pattern = '(?:^|\s)"?' + [regex]::Escape($entry) + '"?\s+--port\s+"?' + $Port + '"?(?:\s|$)'
$listeners = Get-NetTCPConnection -State Listen | Where-Object {
    $_.LocalPort -eq $Port -and $_.LocalAddress -eq '127.0.0.1'
}
foreach ($listener in $listeners) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    if ($process.Name -eq 'python.exe' -and $process.CommandLine -match $pattern) {
        Stop-Process -Id $process.ProcessId -ErrorAction Stop
        Write-Host "Campus QA stopped (port $Port)." -ForegroundColor Green
        exit 0
    }
}
Write-Host "No matching Campus QA process on port $Port. No process was stopped." -ForegroundColor Yellow
exit 1
