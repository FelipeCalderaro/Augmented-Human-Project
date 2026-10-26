# Downloads the pinned livekit-server (into the Tauri sidecar folder) and llama.cpp CUDA build (into runtime\llama).
# Versions come from deploy\versions.toml (PKG-03).
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path $PSScriptRoot -Parent
$v = @{}
Get-Content (Join-Path $PSScriptRoot "versions.toml") | ForEach-Object { if ($_ -match '^(\w+)\s*=\s*"([^"]+)"') { $v[$Matches[1]] = $Matches[2] } }
$tmp = Join-Path $env:TEMP "ah-fetch"; New-Item -ItemType Directory -Force $tmp | Out-Null

function Fetch($url, $dest) {
    $zip = Join-Path $tmp (Split-Path $url -Leaf)
    if (-not (Test-Path $zip)) { Invoke-WebRequest $url -OutFile "$zip.part"; Move-Item "$zip.part" $zip }
    Expand-Archive $zip -DestinationPath $dest -Force
}

$bin = Join-Path $root "ui\src-tauri\binaries"
$lk = Join-Path $bin "livekit-server-x86_64-pc-windows-msvc.exe"
if (-not (Test-Path $lk)) {
    $ver = $v.livekit_server
    Fetch "https://github.com/livekit/livekit/releases/download/v$ver/livekit_${ver}_windows_amd64.zip" (Join-Path $tmp "livekit")
    New-Item -ItemType Directory -Force $bin | Out-Null
    Copy-Item (Join-Path $tmp "livekit\livekit-server.exe") $lk
}

$uv = Join-Path $bin "uv-x86_64-pc-windows-msvc.exe"
if (-not (Test-Path $uv)) {
    Fetch "https://github.com/astral-sh/uv/releases/download/$($v.uv)/uv-x86_64-pc-windows-msvc.zip" (Join-Path $tmp "uv")
    Copy-Item (Join-Path $tmp "uv\uv.exe") $uv
    Copy-Item (Join-Path $tmp "uv\uvx.exe") (Join-Path $bin "uvx-x86_64-pc-windows-msvc.exe")
}

# Smart Turn (6.6, BSD-2) and the WeSpeaker speaker-embedding model (6.4), checked against pinned hashes.
$models = @(
    @{ url = "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/smart-turn-v3.2-cpu.onnx"
       dest = "models\turn\smart-turn-v3.2-cpu.onnx"; sha = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f" },
    @{ url = "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx"
       dest = "models\speaker\voxceleb_resnet34_LM.onnx"; sha = "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068" }
)
foreach ($m in $models) {
    $dest = Join-Path $root $m.dest
    if (Test-Path $dest) { continue }
    New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
    Invoke-WebRequest $m.url -OutFile "$dest.part"
    if ((Get-FileHash "$dest.part" -Algorithm SHA256).Hash -ne $m.sha) { Remove-Item "$dest.part"; throw "hash mismatch: $($m.url)" }
    Move-Item "$dest.part" $dest
}

$llama = Join-Path $root "runtime\llama"
if (-not (Test-Path (Join-Path $llama "llama-server.exe"))) {
    $b = $v.llama_cpp; $cu = $v.llama_cpp_cuda
    Fetch "https://github.com/ggml-org/llama.cpp/releases/download/$b/llama-$b-bin-win-cuda-$cu-x64.zip" $llama
    Fetch "https://github.com/ggml-org/llama.cpp/releases/download/$b/cudart-llama-bin-win-cuda-$cu-x64.zip" $llama
}
Write-Host "runtime ready: $lk, $llama"
