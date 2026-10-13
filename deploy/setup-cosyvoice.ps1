# Sets up the CosyVoice TTS sidecar in runtime\cosyvoice with its own Python 3.10 venv.
# It needs CUDA torch 2.3, which must never enter ah-core's CPU-only env (TTS-01).
# Usage: powershell -File deploy\setup-cosyvoice.ps1 [-Model Fun-CosyVoice3-0.5B-2512]
param([string]$Model = "Fun-CosyVoice3-0.5B-2512")
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$dir = Join-Path $root "runtime\cosyvoice"
$commit = (Select-String -Path (Join-Path $PSScriptRoot "versions.toml") -Pattern '^cosyvoice_commit\s*=\s*"(\w+)"').Matches[0].Groups[1].Value

if (-not (Test-Path $dir)) {
    git clone https://github.com/FunAudioLLM/CosyVoice $dir
}
git -C $dir fetch --quiet origin
git -C $dir checkout --quiet $commit
git -C $dir submodule update --init --recursive

uv venv (Join-Path $dir ".venv") --python 3.10 --allow-existing
$py = Join-Path $dir ".venv\Scripts\python.exe"
# Training-only and Linux-only packages are skipped; the rest is installed as pinned upstream.
$req = Get-Content (Join-Path $dir "requirements.txt") | Where-Object { $_ -notmatch '^(deepspeed|tensorrt|gradio|fastapi|uvicorn|tensorboard|grpcio)' }
$reqFile = Join-Path $dir "requirements.sidecar.txt"
$req += "setuptools<80"  # lightning/Matcha import pkg_resources at runtime
[IO.File]::WriteAllLines($reqFile, $req)
# openai-whisper's sdist imports pkg_resources, which setuptools >= 81 no longer ships.
$buildConstraints = Join-Path $dir "build-constraints.txt"
[IO.File]::WriteAllLines($buildConstraints, @("setuptools<80"))
uv pip install --python $py --index-strategy unsafe-best-match --build-constraints $buildConstraints -r $reqFile
if ($LASTEXITCODE) { throw "CosyVoice dependency install failed" }

$modelDir = Join-Path $root "models\tts\$Model"
# Idempotent and resumable: re-running finishes an interrupted download and skips complete files.
& $py -c "from huggingface_hub import snapshot_download; snapshot_download('FunAudioLLM/$Model', local_dir=r'$modelDir')"
if ($LASTEXITCODE) { throw "CosyVoice model download failed" }
Write-Host "CosyVoice ready: $dir (model $modelDir)"
