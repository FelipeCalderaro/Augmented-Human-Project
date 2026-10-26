# Builds the Windows installer: ui\src-tauri\target\release\bundle\nsis\Augmented Human_<version>_x64-setup.exe
# It holds the app, livekit-server, uv and ah-core's source + uv.lock. Python packages and models are NOT inside:
# on first start the app runs `uv sync` (needs internet, a few minutes); models go in <install>\app\models.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
& (Join-Path $PSScriptRoot "fetch-runtime.ps1")  # sidecars: livekit-server, uv, uvx
# Installed on this PC, the app imports this project's .env, config and data once (post-install.ps1).
Set-Content (Join-Path $PSScriptRoot "import-from.txt") $root -Encoding ascii
Push-Location (Join-Path $root "ui")
try {
    npm install  # not `npm ci`: that deletes node_modules under a running `tauri dev`
    if ($LASTEXITCODE) { throw "npm install failed" }
    npx tauri build
    if ($LASTEXITCODE) { throw "tauri build failed" }
} finally { Pop-Location }
Get-ChildItem (Join-Path $root "ui\src-tauri\target\release\bundle\nsis\*.exe") | Select-Object FullName, Length
