# Glossa model update - step 1: pull the new model and measure it on this PC.
# Writes results to model_update_log.txt next to this script. Deletes nothing.
$ErrorActionPreference = 'Continue'
$Model   = 'huihui_ai/Qwen3.8-abliterated:27b-q3_K'
$OldModels = @('huihui_ai/qwen3-abliterated:14b-v2-q4_K_M', 'qwen3:32b', 'qwen2.5vl:7b')
$Here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Log     = Join-Path $Here 'model_update_log.txt'
$Work    = Join-Path $Here 'tmp'
$Api     = 'http://127.0.0.1:11434'
New-Item -ItemType Directory -Force -Path $Work | Out-Null
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function Log([string]$text) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text
    Write-Host $line
    [System.IO.File]::AppendAllText($Log, $line + "`r`n", $Utf8)
}
function LogBlock([string]$title, $value) {
    Log "---- $title ----"
    $text = ($value | Out-String)
    [System.IO.File]::AppendAllText($Log, $text + "`r`n", $Utf8)
    Write-Host $text
}

function Chat([hashtable]$body, [int]$timeoutSec = 1500) {
    $json = $body | ConvertTo-Json -Depth 8 -Compress
    $req = Join-Path $Work 'req.json'
    $res = Join-Path $Work 'res.json'
    [System.IO.File]::WriteAllText($req, $json, $Utf8)
    if (Test-Path $res) { Remove-Item $res -Force }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    & curl.exe -s -m $timeoutSec -H 'Content-Type: application/json; charset=utf-8' --data-binary "@$req" -o $res "$Api/api/chat"
    $sw.Stop()
    if (-not (Test-Path $res)) { return @{ error = "no response (curl exit $LASTEXITCODE)"; wall = $sw.Elapsed.TotalSeconds } }
    $raw = [System.IO.File]::ReadAllText($res, $Utf8)
    try { $obj = $raw | ConvertFrom-Json } catch { return @{ error = "bad json: $($raw.Substring(0, [Math]::Min(300, $raw.Length)))"; wall = $sw.Elapsed.TotalSeconds } }
    if ($obj.error) { return @{ error = $obj.error; wall = $sw.Elapsed.TotalSeconds } }
    $thinking = [string]$obj.message.thinking
    $content  = [string]$obj.message.content
    $evalSec = 0
    if ($obj.eval_duration) { $evalSec = $obj.eval_duration / 1e9 }
    $speed = 0
    if ($evalSec -gt 0) { $speed = [Math]::Round($obj.eval_count / $evalSec, 1) }
    $loadSec = 0
    if ($obj.load_duration) { $loadSec = [Math]::Round($obj.load_duration / 1e9, 1) }
    return @{
        wall = [Math]::Round($sw.Elapsed.TotalSeconds, 1)
        load = $loadSec
        prompt_tokens = $obj.prompt_eval_count
        eval_tokens = $obj.eval_count
        tok_per_s = $speed
        thinking_chars = $thinking.Length
        content = $content
        done_reason = $obj.done_reason
    }
}

function Summ($r) {
    if ($r.error) { return "ERROR: $($r.error) (wall $($r.wall)s)" }
    $c = $r.content -replace "\s+", ' '
    if ($c.Length -gt 160) { $c = $c.Substring(0, 160) + '...' }
    return "wall=$($r.wall)s load=$($r.load)s prompt=$($r.prompt_tokens) eval=$($r.eval_tokens) speed=$($r.tok_per_s)tok/s thinking_chars=$($r.thinking_chars) done=$($r.done_reason) | $c"
}

function GpuMem {
    try { & nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader 2>&1 } catch { 'nvidia-smi unavailable' }
}

[System.IO.File]::WriteAllText($Log, "Glossa model update log`r`n", $Utf8)
Log "Started $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"

# 1. Ollama server
$up = $false
try { $v = Invoke-RestMethod "$Api/api/version" -TimeoutSec 5; $up = $true; Log "Ollama server version: $($v.version)" } catch { Log "Ollama server not reachable, trying to start it..." }
if (-not $up) {
    $app = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama app.exe'
    if (Test-Path $app) { Start-Process $app } else { Start-Process 'ollama' 'serve' -WindowStyle Hidden }
    for ($i = 0; $i -lt 30 -and -not $up; $i++) {
        Start-Sleep 2
        try { $v = Invoke-RestMethod "$Api/api/version" -TimeoutSec 3; $up = $true; Log "Ollama server version: $($v.version)" } catch {}
    }
}
if (-not $up) { Log 'FATAL: Ollama server did not start.'; exit 1 }
LogBlock 'ollama CLI version' (& ollama --version 2>&1)
LogBlock 'OLLAMA_MODELS env' ("user=" + [Environment]::GetEnvironmentVariable('OLLAMA_MODELS','User') + " machine=" + [Environment]::GetEnvironmentVariable('OLLAMA_MODELS','Machine'))
LogBlock 'Disk C: before' (Get-PSDrive C | Select-Object Used, Free)
LogBlock 'ollama list before' (& ollama list 2>&1)
LogBlock 'GPU before' (GpuMem)

# Unload old Glossa models so measurements are clean (does not delete them).
foreach ($m in $OldModels) { & ollama stop $m 2>&1 | Out-Null }

# 2. Pull
Log "Pulling $Model (this is the long part)..."
& ollama pull $Model
$pullCode = $LASTEXITCODE
Log "pull exit code: $pullCode"
if ($pullCode -ne 0) { Log 'FATAL: pull failed.'; exit 1 }
LogBlock 'ollama show' (& ollama show $Model 2>&1)
LogBlock 'Disk C: after pull' (Get-PSDrive C | Select-Object Used, Free)

# 3. VRAM fit and speed at several context sizes (thinking off)
$story = '写一段约200字的秋日黄昏街景描写，只输出正文。'
foreach ($ctx in 16384, 24576, 32768, 40960) {
    $r = Chat @{ model = $Model; stream = $false; think = $false; keep_alive = '10m'
        messages = @(@{ role = 'user'; content = $story })
        options = @{ num_ctx = $ctx; num_predict = 400; temperature = 0.7 } }
    Log "ctx=$ctx think=false : $(Summ $r)"
    LogBlock "ollama ps at ctx=$ctx" (& ollama ps 2>&1)
    LogBlock "GPU at ctx=$ctx" (GpuMem)
}

# 4. Thinking levels (are they honored?)
$puzzle = '数列满足 a1=1，a(n+1)=2a(n)+n。求 a10，最后一行只写数字。'
foreach ($level in 'low', 'medium', $true) {
    $r = Chat @{ model = $Model; stream = $false; think = $level; keep_alive = '10m'
        messages = @(@{ role = 'user'; content = $puzzle })
        options = @{ num_ctx = 32768; num_predict = 16000; temperature = 0.6 } }
    Log "think=$level : $(Summ $r)"
}

# 5. Vision on the same weights
$img = Join-Path (Split-Path -Parent $Here) 'docs\previews\glossa_character_states_preview.png'
if (Test-Path $img) {
    $b64 = [Convert]::ToBase64String([System.IO.File]::ReadAllBytes($img))
    $r = Chat @{ model = $Model; stream = $false; think = $false; keep_alive = '10m'
        messages = @(@{ role = 'user'; content = '用两句话描述这张图里有什么。'; images = @($b64) })
        options = @{ num_ctx = 32768; num_predict = 300; temperature = 0.3 } }
    Log "vision : $(Summ $r)"
} else { Log "vision : preview image not found, skipped" }

LogBlock 'ollama ps final' (& ollama ps 2>&1)
Log 'STEP1 DONE'
