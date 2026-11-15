# Glossa model update - step 2: run the unit tests, restart Glossa on the new
# model, then remove the old Qwen3-generation models from Ollama.
$ErrorActionPreference = 'Continue'
$NewModel  = 'huihui_ai/Qwen3.8-abliterated:27b-q3_K'
$OldModels = @(
    'huihui_ai/qwen3-abliterated:32b-q4_K_M',
    'huihui_ai/qwen3-abliterated:14b-v2-q4_K_M',
    'qwen3:32b',
    'qwen3:14b',
    'qwen3:8b'
)
$Here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root    = Split-Path -Parent $Here
$Log     = Join-Path $Here 'step2_log.txt'
$Utf8    = New-Object System.Text.UTF8Encoding($false)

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

[System.IO.File]::WriteAllText($Log, "Glossa model update - step 2`r`n", $Utf8)
Log "Started $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"

# 0. The new model must be installed before anything old is removed.
$list = (& ollama list 2>&1 | Out-String)
LogBlock 'ollama list before' $list
if ($list -notmatch [regex]::Escape($NewModel.ToLower()) -and $list -notmatch [regex]::Escape($NewModel)) {
    Log "FATAL: $NewModel is not installed; nothing was changed."
    exit 1
}

# 1. Unit tests (they redirect data to a temp dir and never touch the running Glossa).
$py = Join-Path $Root '.venv\Scripts\python.exe'
Push-Location $Root
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$testOut = Join-Path $Here 'step2_unittest.txt'
# Paths under C:\Gloosa contain no spaces, so no quoting games with cmd.
cmd /c "$py -m unittest discover -s . -t . -p test_*.py > $testOut 2>&1"
$testCode = $LASTEXITCODE
Pop-Location
$tail = Get-Content $testOut -Encoding UTF8 | Where-Object { $_ -match '^(Ran |OK|FAILED|FAIL:|ERROR:)' }
LogBlock "unit tests (exit $testCode)" $tail

# 2. Restart Glossa so the backend reloads config/models.json.
$wasRunning = $false
try {
    $evt = [System.Threading.EventWaitHandle]::OpenExisting('Local\GlossaShutdownRequested')
    $null = $evt.Set()
    $evt.Dispose()
    $wasRunning = $true
    Log 'Asked the running Glossa to shut down.'
} catch { Log 'Glossa was not running.' }
if ($wasRunning) {
    for ($i = 0; $i -lt 40; $i++) {
        $left = Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
            Where-Object { $_.CommandLine -and $_.CommandLine -like "*$Root*" -and $_.CommandLine -match 'glossa_launcher|glossa_desktop|uvicorn' }
        if (-not $left) { break }
        Start-Sleep -Milliseconds 500
    }
    if ($left) { Log "Warning: Glossa processes still running: $($left.ProcessId -join ', ')" } else { Log 'Glossa stopped.' }
}

# 3. Remove old models (frees disk space under the Ollama models folder).
LogBlock 'Disk C: before cleanup' (Get-PSDrive C | Select-Object Used, Free)
foreach ($m in $OldModels) {
    if ($list -match [regex]::Escape($m)) {
        & ollama stop $m 2>&1 | Out-Null
        $out = (& ollama rm $m 2>&1 | Out-String).Trim()
        Log "rm $m -> $out"
    } else {
        Log "skip $m (not installed)"
    }
}
LogBlock 'ollama list after' (& ollama list 2>&1)
LogBlock 'Disk C: after cleanup' (Get-PSDrive C | Select-Object Used, Free)

# 4. Start Glossa again on the new model.
Start-Process 'wscript.exe' -ArgumentList ('"' + (Join-Path $Root 'start_glossa_hidden.vbs') + '"') -WorkingDirectory $Root
Log 'Started Glossa.'
$ok = $false
for ($i = 0; $i -lt 60 -and -not $ok; $i++) {
    Start-Sleep 1
    try { $null = Invoke-WebRequest 'http://127.0.0.1:8765/live' -UseBasicParsing -TimeoutSec 2; $ok = $true } catch {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { $ok = $true }
    }
}
Log "Glossa backend reachable: $ok"
Log 'STEP2 DONE'
