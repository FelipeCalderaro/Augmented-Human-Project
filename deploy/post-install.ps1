# Runs at the end of the installer (NSIS hook), and again by hand if a step failed:
#   powershell -ExecutionPolicy Bypass -File "<install>\app\deploy\post-install.ps1"
# 1. ah-core's Python environment in <install>\app\.venv (from the bundled uv.lock; packages come from uv's cache,
#    or the internet the first time on a machine).
# 2. Once, only on the PC and Windows user that built the installer: your .env, config and data copied from the
#    project it was built from (deploy\import-from.txt), and its models, runtime and workspace folders linked, not
#    copied. Never overwrites what the install already has. Anywhere else it's a fresh install.
# 3. Start with Windows (autostart.ps1), unless you turned it off before.
param([string]$App = (Split-Path $PSScriptRoot -Parent))
# Not "Stop": uv and robocopy report progress on stderr, which Windows PowerShell would turn into errors.
$ErrorActionPreference = "Continue"
$install = Split-Path $App -Parent
$logs = Join-Path $env:LOCALAPPDATA "AugmentedHuman\logs"
New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs "setup.log"
function Say($m) { $line = "$(Get-Date -Format s) $m"; $line; Add-Content $log $line -Encoding utf8 }

Say "setting up $App"
$uv = Join-Path $install "uv.exe"
if (-not (Test-Path $uv)) { $uv = "uv" }
Push-Location $App
try {
    Say "Python environment (uv sync), a few minutes the first time"
    & $uv sync --frozen --no-dev 2>&1 | ForEach-Object { Add-Content $log "$_" -Encoding utf8 }
    if ($LASTEXITCODE) { Say "uv sync failed ($LASTEXITCODE); details above in setup.log"; exit 1 }
} finally { Pop-Location }
$py = Join-Path $App ".venv\Scripts\python.exe"

$fromFile = Join-Path $PSScriptRoot "import-from.txt"
$lines = if (Test-Path $fromFile) { @(Get-Content $fromFile) } else { @() }
$from, $built = "$($lines[0])".Trim(), "$($lines[1])".Trim()
$id = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Cryptography").MachineGuid + "|" + $env:USERNAME
$id = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($id)))
# Only the PC and Windows user that built the installer get its data; a shared installer starts fresh.
if ($built -ne $id) { if ($from) { Say "fresh install: built on another PC or for another user, nothing imported" }; $from = "" }
if ($from -and (Test-Path (Join-Path $from "pyproject.toml")) -and ($from -ne $App)) {
    Say "importing settings and data from $from (only what this install doesn't have yet)"
    foreach ($f in ".env", "config\ah.toml", "config\mcp.json") {
        $src, $dst = (Join-Path $from $f), (Join-Path $App $f)
        if ((Test-Path $src) -and -not (Test-Path $dst)) {
            New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
            Copy-Item $src $dst
            Say "  copied $f"
        }
    }
    if (Test-Path "$from\data") {
        # /XC /XN /XO: never replace a file the install already has. The database goes through SQLite below.
        robocopy "$from\data" "$App\data" /E /XC /XN /XO /XF agent.db agent.db-wal agent.db-shm /NFL /NDL /NJH /NJS /NP | Out-Null
        Say "  copied data"
        if ((Test-Path "$from\data\agent.db") -and -not (Test-Path "$App\data\agent.db")) {
            # The backup API gives a consistent copy even while a dev ah-core has the database open.
            & $py -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close()" "$from\data\agent.db" "$App\data\agent.db"
            Say "  copied conversation history (agent.db)"
        }
    }
    foreach ($d in "models", "runtime", "workspace") {
        if ((Test-Path "$from\$d") -and -not (Test-Path "$App\$d")) {
            New-Item -ItemType Junction -Path "$App\$d" -Target "$from\$d" | Out-Null
            Say "  linked $d -> $from\$d"
        }
    }
}

# A fresh PC (nothing imported) starts with the shipped MCP servers: web search and files (in safe folders only).
$mcp = Join-Path $App "config\mcp.json"
if (-not (Test-Path $mcp)) { Copy-Item (Join-Path $App "config\mcp.example.json") $mcp; Say "MCP servers from mcp.example.json" }
if (-not (Test-Path "$App\workspace")) { New-Item -ItemType Directory "$App\workspace" | Out-Null }
& (Join-Path $PSScriptRoot "sandbox-files.ps1") -App $App | ForEach-Object { Say $_ }

if (Test-Path (Join-Path $env:LOCALAPPDATA "AugmentedHuman\autostart-off")) {
    Say "Start with Windows stays off (you turned it off)"
} else {
    & (Join-Path $PSScriptRoot "autostart.ps1") -Exe (Join-Path $install "ah-ui.exe") -State on | ForEach-Object { Say $_ }
}
Say "setup done"
exit 0
