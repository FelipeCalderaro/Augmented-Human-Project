# Builds the Windows installer: ui\src-tauri\target\release\bundle\nsis\Augmented Human_<version>_x64-setup.exe
# It holds the app, livekit-server, uv and ah-core's source + uv.lock. Python packages and models are NOT inside:
# on first start the app runs `uv sync` (needs internet, a few minutes); models go in <install>\app\models.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
& (Join-Path $PSScriptRoot "fetch-runtime.ps1")  # sidecars: livekit-server, uv, uvx
# Installed on this PC by this Windows user, the app imports this project's .env, config and data once
# (post-install.ps1). Anywhere else (a friend's PC, another account) the same installer is a fresh install: the
# second line is a hash of this machine's id and user name, never the id itself.
$id = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Cryptography").MachineGuid + "|" + $env:USERNAME
$id = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($id)))
Set-Content (Join-Path $PSScriptRoot "import-from.txt") $root, $id -Encoding ascii
# The companion app (android/) ships inside the installer as deploy\ah-senses.apk, for Settings → Phone → Install.
# Skipped without an Android SDK: Settings then says the app isn't in this install.
$sdk = @($env:ANDROID_HOME, (Join-Path $env:LOCALAPPDATA "Android\Sdk")) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if ($sdk) {
    $studioJbr = "C:\Program Files\Android\Android Studio\jbr"
    if (-not $env:JAVA_HOME -and (Test-Path $studioJbr)) { $env:JAVA_HOME = $studioJbr }
    Push-Location (Join-Path $root "android")
    try {
        .\gradlew.bat -q assembleDebug
        if ($LASTEXITCODE) { throw "companion app build failed" }
        Copy-Item "build\outputs\apk\debug\ah-senses-debug.apk" (Join-Path $PSScriptRoot "ah-senses.apk") -Force
    } finally { Pop-Location }
}
Push-Location (Join-Path $root "ui")
try {
    npm install  # not `npm ci`: that deletes node_modules under a running `tauri dev`
    if ($LASTEXITCODE) { throw "npm install failed" }
    npx tauri build
    if ($LASTEXITCODE) { throw "tauri build failed" }
} finally { Pop-Location }
Get-ChildItem (Join-Path $root "ui\src-tauri\target\release\bundle\nsis\*.exe") | Select-Object FullName, Length
