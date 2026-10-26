# Speech-to-speech testbed (Settings -> Speech -> Speech-to-speech): MiniCPM-o 4.5 (OpenBMB, Apache-2.0, 9B) in
# runtime\minicpmo with its own CUDA Python environment, like the GPU TTS sidecars (TTS-01). Downloads the official
# bf16 weights (~18.7 GB) into models\s2s\MiniCPM-o-4_5; the sidecar loads them in 4 bits (bitsandbytes NF4),
# ~8-10 GB of VRAM. The model card pins transformers 4.51.0 and torch <= 2.8. setuptools<81: the librosa that
# minicpmo-utils pins imports pkg_resources, gone from newer setuptools.
#   powershell -File deploy\setup-s2s.ps1
$ErrorActionPreference = "Continue"  # uv reports progress on stderr; failures are checked through $LASTEXITCODE
$root = Split-Path $PSScriptRoot -Parent
$dir = Join-Path $root "runtime\minicpmo"
$py = Join-Path $dir ".venv\Scripts\python.exe"
$model = Join-Path $root "models\s2s\MiniCPM-o-4_5"
New-Item -ItemType Directory -Force $dir | Out-Null

uv venv (Join-Path $dir ".venv") --python 3.11 --allow-existing
uv pip install --python $py "transformers==4.51.0" accelerate "torch==2.8.*" "torchaudio==2.8.*" `
    "minicpmo-utils[all]>=1.0.5,<=1.0.6" bitsandbytes librosa soundfile "huggingface_hub[hf_xet]" `
    "setuptools<81" --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match
if ($LASTEXITCODE) { throw "MiniCPM-o environment install failed" }
& $py -c "import torch; assert torch.cuda.is_available(), 'CUDA torch missing'; print('torch', torch.__version__, 'cuda ok')"
if ($LASTEXITCODE) { throw "MiniCPM-o environment has no CUDA torch" }
& $py -c "from huggingface_hub import snapshot_download; snapshot_download('openbmb/MiniCPM-o-4_5', local_dir=r'$model')"
if ($LASTEXITCODE) { throw "MiniCPM-o download failed" }
Write-Host "MiniCPM-o ready: $dir (model $model)"
