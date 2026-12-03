# AI_chat 后端启动脚本（本地开发用）
#
# 用法：
#   .\start_backend.ps1                # 用下面默认的解释器启动到 8000 端口
#   .\start_backend.ps1 -Port 8001     # 换端口
#
# 想改用向量检索（需要先在 knowledge_base 里建好索引、装好 transformers）时，
# 把 -Python 换成 GPU 环境：
#   .\start_backend.ps1 -Python 'D:\venvs\pytorch-gpu\Scripts\python.exe'

param(
    [string]$Python = 'D:\anaconda\python.exe',
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendDir = Join-Path $root 'backend'
$dataDir = Join-Path $backendDir 'data'
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null

if (-not (Test-Path -LiteralPath $Python)) {
    Write-Host "找不到解释器：$Python" -ForegroundColor Red
    exit 1
}

# 端口已经在监听就不再启动
$busy = $null
try {
    $client = New-Object System.Net.Sockets.TcpClient
    $client.Connect('127.0.0.1', $Port)
    $busy = $true
    $client.Close()
} catch {
    $busy = $false
}
if ($busy) {
    Write-Host "后端已经在运行（端口 $Port），不用重复启动。" -ForegroundColor Yellow
    exit 0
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

# 等接口真正可用（最多 60 秒；检索器预热期间 status=warming、chunks 还是 0）
$health = $null
for ($i = 1; $i -le 60; $i++) {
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
