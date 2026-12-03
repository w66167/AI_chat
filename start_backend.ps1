# AI_chat 后端启动脚本（本地开发用）
#
# 注意：本文件必须保存为「UTF-8 带 BOM」，否则 Windows PowerShell 5.1 会把中文读成乱码并报语法错。
#       VS Code / PyCharm 另存时会保留原编码；用脚本改过这个文件后请检查 BOM 还在。
#
# 用法：
#   .\start_backend.ps1                # 用下面默认的解释器启动到 8000 端口
#   .\start_backend.ps1 -Port 8001     # 换端口
#   .\start_backend.ps1 -Restart       # 已在跑就先停掉再启动（改完代码一键重启）
#
# 想改用向量检索（需要先在 knowledge_base 里建好索引、装好 transformers）时，
# 把 -Python 换成 GPU 环境：
#   .\start_backend.ps1 -Python 'D:\venvs\pytorch-gpu\Scripts\python.exe'
# 不传 -Python 时脚本会自己判断：索引已建好 → 用 GPU 环境；否则用 Anaconda。

param(
    [string]$Python = '',
    [int]$Port = 8000,
    [switch]$Restart
)

$ErrorActionPreference = 'Stop'
# PowerShell 5.1 在 chcp 65001 控制台下中文会重复/乱码（「正正在在启启动动」），
# 把输出编码对齐成 UTF-8 就正常了。
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendDir = Join-Path $root 'backend'
$dataDir = Join-Path $backendDir 'data'
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null

# 自动挑解释器：向量索引要配 torch + transformers，只有 GPU 环境里有
$venvPython = 'D:\venvs\pytorch-gpu\Scripts\python.exe'
$indexFile = Join-Path $root 'knowledge_base\data\indexes\bge-large-zh-v1.5.npz'
if (-not $Python) {
    if ((Test-Path -LiteralPath $indexFile) -and (Test-Path -LiteralPath $venvPython)) {
        $Python = $venvPython
        Write-Host "检测到向量索引 → 用 GPU 环境启动（向量检索 + 重排）" -ForegroundColor Cyan
    } else {
        $Python = 'D:\anaconda\python.exe'
        if (Test-Path -LiteralPath $indexFile) {
            Write-Host "索引已存在但找不到 GPU 环境，只能用 Anaconda 起（会退回关键词检索）" -ForegroundColor Yellow
        } else {
            Write-Host "没有向量索引 → 用 Anaconda 启动（关键词检索）" -ForegroundColor Cyan
        }
    }
}

if (-not (Test-Path -LiteralPath $Python)) {
    Write-Host "找不到解释器：$Python" -ForegroundColor Red
    exit 1
}

# 已经在跑就不再启动（-Restart 时先停掉旧的再往下走）。
# 注意：Windows 上 SO_REUSEADDR 允许两个进程绑同一个端口，重复启动会出现
# 「两个后端都在监听、请求随机打到还在预热的那个 → 连接被重置」，所以这里
# 除了探端口，还要看有没有残留的 run.py 进程。
$busy = $false
try {
    $client = New-Object System.Net.Sockets.TcpClient
    $client.Connect('127.0.0.1', $Port)
    $busy = $true
    $client.Close()
} catch {
    $busy = $false
}
$stale = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*run.py*' -and $_.CommandLine -like "*--port $Port*" }
if ($busy -or $stale) {
    if (-not $Restart) {
        $pids = ($stale | Select-Object -ExpandProperty ProcessId) -join ', '
        Write-Host ("后端已经在运行（端口 {0}{1}），不用重复启动。想加载新代码请用 -Restart（或双击 restart_backend.bat）。" -f $Port, $(if ($pids) { "，PID $pids" } else { '' })) -ForegroundColor Yellow
        exit 0
    }
    & (Join-Path $root 'stop_backend.ps1') -Port $Port
    # 等端口释放、残留进程退干净，否则紧接着启动会撞上「两个后端绑同一端口」
    for ($i = 1; $i -le 20; $i++) {
        Start-Sleep -Milliseconds 500
        $busy = $false
        try {
            $client = New-Object System.Net.Sockets.TcpClient
            $client.Connect('127.0.0.1', $Port)
            $busy = $true
            $client.Close()
        } catch { }
        $stale = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -like '*run.py*' -and $_.CommandLine -like "*--port $Port*" }
        if (-not $busy -and -not $stale) { break }
    }
    if ($busy -or $stale) {
        Write-Host "旧后端停不掉（端口 $Port 仍被占用），请手动检查。" -ForegroundColor Red
        exit 1
    }
}

$log = Join-Path $dataDir 'backend.log'
$errLog = Join-Path $dataDir 'backend.err.log'
$env:PYTHONIOENCODING = 'utf-8'      # 否则日志按 GBK 写，记事本/编辑器里是乱码

Write-Host "正在启动后端（端口 $Port）……"
Start-Process -FilePath $Python `
    -ArgumentList 'run.py', '--port', $Port `
    -WorkingDirectory $backendDir `
    -RedirectStandardOutput $log `
    -RedirectStandardError $errLog `
    -WindowStyle Hidden | Out-Null

# 等接口真正可用（最多 180 秒；检索器预热期间 status=warming、chunks 还是 0）
# 用向量检索时启动要加载嵌入模型 + 重排模型（约 3.5 GB），慢一点是正常的
$health = $null
for ($i = 1; $i -le 180; $i++) {
    Start-Sleep -Seconds 1
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/v1/health" -UseBasicParsing -TimeoutSec 3
        if ($resp.StatusCode -eq 200) {
            $h = $resp.Content | ConvertFrom-Json
            if ($h.status -eq 'ok' -and $h.chunks -gt 0) { $health = $h; break }
        }
    } catch {
        # 还没起来，继续等
    }
}

if ($health) {
    Write-Host "启动成功 ✔" -ForegroundColor Green
    Write-Host ("  地址     http://127.0.0.1:{0}" -f $Port)
    Write-Host ("  检索方式 {0}（向量索引没建时是 lexical，属正常）" -f $health.retrieval)
    if ($health.llm.enabled) {
        Write-Host ("  生成模型 {0} / {1}" -f $health.llm.provider, $health.llm.model)
    } else {
        Write-Host "  生成模型 未配置密钥 → 回答直接贴条文原文（backend\secrets.json 填 llm_api_key 可开启）" -ForegroundColor Yellow
    }
    Write-Host ("  知识块   {0}" -f $health.chunks)
    Write-Host ("  日志     {0}" -f $log)
    Write-Host "关掉后端：双击 stop_backend.bat"
} else {
    Write-Host "启动后 60 秒仍打不开接口，看看日志尾部：" -ForegroundColor Red
    if (Test-Path $log) { Get-Content $log -Tail 15 -Encoding UTF8 }
    if (Test-Path $errLog) { Get-Content $errLog -Tail 15 -Encoding UTF8 }
    exit 1
}
