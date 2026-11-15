# Glossa code self-check update: install pyflakes into .venv, report which C
# compiler the self-check found, run the unit tests, then restart Glossa.
$ErrorActionPreference = 'Continue'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $Here
$Log  = Join-Path $Here 'step4_log.txt'
$Utf8 = New-Object System.Text.UTF8Encoding($false)
function Log([string]$text) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text
    Write-Host $line
    [System.IO.File]::AppendAllText($Log, $line + "`r`n", $Utf8)
}
[System.IO.File]::WriteAllText($Log, "Glossa code self-check update`r`n", $Utf8)
$py = Join-Path $Root '.venv\Scripts\python.exe'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'

# 1. Dependency (PyPI first, then a domestic mirror if PyPI is slow or blocked).
$pipOut = Join-Path $Here 'step4_pip.txt'
# (Called directly, not through cmd: the < and > in the version spec would be redirections there.)
& $py -m pip install --disable-pip-version-check --timeout 30 'pyflakes>=3,<4' 2>&1 | Out-File -FilePath $pipOut -Encoding utf8
if ($LASTEXITCODE -ne 0) {
    Log 'PyPI install failed, retrying with the Aliyun mirror...'
    & $py -m pip install --disable-pip-version-check --timeout 30 -i https://mirrors.aliyun.com/pypi/simple/ 'pyflakes>=3,<4' 2>&1 | Out-File -FilePath $pipOut -Encoding utf8 -Append
}
$check = (& $py -c "import pyflakes; print('pyflakes', pyflakes.__version__)" 2>&1 | Out-String).Trim()
Log "dependency: $check"
Push-Location $Root
$compiler = (& $py -c "import code_check as c; p = c.find_c_compiler(); r = c.check_c_family('int f(void) { return 0; }', 'c') if p else None; print(p or 'none', '| works:', bool(r is not None and r.ok))" 2>&1 | Out-String).Trim()
Pop-Location
Log "C compiler for self-check: $compiler"

# 2. Unit tests.
Push-Location $Root
$testOut = Join-Path $Here 'step4_unittest.txt'
cmd /c "$py -m unittest discover -s . -t . -p test_*.py > $testOut 2>&1"
$testCode = $LASTEXITCODE
Pop-Location
$summary = Get-Content $testOut -Encoding UTF8 | Where-Object { $_ -match '^(Ran |OK|FAILED|FAIL:|ERROR:)' }
Log ("unit tests (exit $testCode): " + ($summary -join ' | '))

# 3. Restart Glossa.
try {
    $evt = [System.Threading.EventWaitHandle]::OpenExisting('Local\GlossaShutdownRequested')
    $null = $evt.Set(); $evt.Dispose()
    Log 'Asked the running Glossa to shut down.'
    for ($i = 0; $i -lt 40; $i++) {
        $left = Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
            Where-Object { $_.CommandLine -and $_.CommandLine -like "*$Root*" -and $_.CommandLine -match 'glossa_launcher|glossa_desktop|uvicorn' }
        if (-not $left) { break }
        Start-Sleep -Milliseconds 500
    }
} catch { Log 'Glossa was not running.' }
Start-Process 'wscript.exe' -ArgumentList ('"' + (Join-Path $Root 'start_glossa_hidden.vbs') + '"') -WorkingDirectory $Root
$ok = $false
for ($i = 0; $i -lt 60 -and -not $ok; $i++) {
    Start-Sleep 1
    try { $null = Invoke-WebRequest 'http://127.0.0.1:8765/live' -UseBasicParsing -TimeoutSec 2; $ok = $true } catch {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { $ok = $true }
    }
}
Log "Glossa restarted, backend reachable: $ok"
Log 'STEP4 DONE'
