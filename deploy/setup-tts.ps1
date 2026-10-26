# Sets up a GPU TTS engine as a sidecar in runtime\<engine> with its own CUDA Python environment (CUDA torch never
# enters ah-core's env, TTS-01), downloads its weights and warms it up once. All three clone a voice.
#   powershell -File deploy\setup-tts.ps1 -Engine chatterbox|indextts2|qwen3
# chatterbox: Chatterbox Turbo (Resemble AI, MIT, 350M, English, ~4-8 GB VRAM).
# indextts2:  IndexTTS-2 (bilibili, custom licence: check it before any non-personal use), emotion vectors.
# qwen3:      Qwen3-TTS 12Hz 1.7B Base (Apache-2.0), 10 languages, needs the clip's transcript.
# ming:       Ming-3.0-tts 0.5B (inclusionAI, MIT), 7 languages (no Portuguese), streamed; needs the transcript.
# Then: Settings -> Speech -> Main engine.
param([Parameter(Mandatory)][ValidateSet("chatterbox", "indextts2", "qwen3", "ming")][string]$Engine)
$ErrorActionPreference = "Continue"  # uv reports progress on stderr; failures are checked through $LASTEXITCODE
$root = Split-Path $PSScriptRoot -Parent
$dir = Join-Path $root "runtime\$Engine"
$py = Join-Path $dir ".venv\Scripts\python.exe"
$cuda = "--extra-index-url", "https://download.pytorch.org/whl/cu128", "--index-strategy", "unsafe-best-match"
New-Item -ItemType Directory -Force $dir | Out-Null

switch ($Engine) {
    "chatterbox" {
        uv venv (Join-Path $dir ".venv") --python 3.11 --allow-existing
        # chatterbox-tts pins torch 2.6.0 exactly: its CUDA 12.4 build.
        # setuptools<81: its watermarker (resemble-perth) imports pkg_resources, gone from newer setuptools.
        uv pip install --python $py chatterbox-tts "torch==2.6.0" "torchaudio==2.6.0" "setuptools<81" --extra-index-url https://download.pytorch.org/whl/cu124 --index-strategy unsafe-best-match
        $model = ""  # weights come from Hugging Face (ResembleAI/chatterbox-turbo) into its cache
    }
    "indextts2" {
        if (-not (Test-Path "$dir\.git")) { git clone https://github.com/index-tts/index-tts $dir }
        git -C $dir pull --quiet
        Push-Location $dir
        try { uv sync } finally { Pop-Location }  # no DeepSpeed: it doesn't build on Windows (upstream README)
        $model = Join-Path $root "models\tts\IndexTTS-2"
        & $py -c "from huggingface_hub import snapshot_download; snapshot_download('IndexTeam/IndexTTS-2', local_dir=r'$model')"
    }
    "qwen3" {
        uv venv (Join-Path $dir ".venv") --python 3.12 --allow-existing
        uv pip install --python $py qwen-tts "torch==2.8.*" "torchaudio==2.8.*" @cuda
        $model = Join-Path $root "models\tts\Qwen3-TTS-12Hz-1.7B-Base"
        & $py -c "from huggingface_hub import snapshot_download; snapshot_download('Qwen/Qwen3-TTS-12Hz-1.7B-Base', local_dir=r'$model')"
    }
    "ming" {
        if (-not (Test-Path "$dir\.git")) { git clone https://github.com/inclusionAI/Ming-3.0-tts $dir }
        git -C $dir pull --quiet
        uv venv (Join-Path $dir ".venv") --python 3.10 --allow-existing
        # Its requirements pin torch 2.6.0 (CUDA 12.4 build). No pynini (no Windows wheel: text normalization off)
        # and no flash-attn (Linux wheels only; it falls back to SDPA).
        uv pip install --python $py -r "$dir\requirements.txt" --extra-index-url https://download.pytorch.org/whl/cu124 --index-strategy unsafe-best-match
        $model = Join-Path $root "models\tts\Ming-3.0-tts-0.5b"
        & $py -c "from huggingface_hub import snapshot_download; snapshot_download('inclusionAI/Ming-3.0-tts-0.5b', local_dir=r'$model')"
    }
}
if ($LASTEXITCODE) { throw "$Engine install failed" }
& $py -c "import torch; assert torch.cuda.is_available(), 'CUDA torch missing'; print('torch', torch.__version__, 'cuda ok')"
if ($LASTEXITCODE) { throw "$Engine has no CUDA torch" }
Write-Host "$Engine ready: $dir $(if ($model) { "(model $model)" })"
