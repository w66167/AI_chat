# AI_chat 后端停止脚本
#
# 用法：.\stop_backend.ps1            停止 8000 端口上的后端
#       .\stop_backend.ps1 -Port 8001 换端口

param([int]$Port = 8000)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8   # 防 chcp 65001 下中文重复/乱码
$killed = @()

# 先按端口找
try {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop
    foreach ($c in $conns) {
        $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
        if ($p -and $p.ProcessName -like 'python*') {
            Stop-Process -Id $p.Id -Force
            $killed += $p.Id
        }
    }
} catch {
    # Get-NetTCPConnection 在某些环境不可用，退回到按命令行找
}

if (-not $killed) {
    $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
        Where-Object { $_.CommandLine -like '*run.py*' -and $_.CommandLine -like "*--port $Port*" }
    foreach ($p in $procs) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        $killed += $p.ProcessId
    }
}

if ($killed) {
    Write-Host ("已停止后端（PID {0}）" -f ($killed -join ', ')) -ForegroundColor Green
} else {
    Write-Host "没有找到在 $Port 端口上运行的后端。" -ForegroundColor Yellow
}
