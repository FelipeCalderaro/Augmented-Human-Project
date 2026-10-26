# Sets up Fish Speech (github.com/fishaudio/fish-speech) as a TTS sidecar in runtime\fish-speech with its own
# CUDA Python environment (CUDA torch never enters ah-core's env, TTS-01), and downloads the weights.
#   powershell -File deploy\setup-fishspeech.ps1 [-Model s1-mini|s2-pro]
# s1-mini (default): OpenAudio S1-mini, 3.4 GB, fits next to the LLM on a 24 GB GPU. Gated: accept its terms on
#   https://huggingface.co/fishaudio/openaudio-s1-mini and sign in once with `hf auth login` (your own token).
# s2-pro: 10.3 GB of weights, ~24 GB VRAM recommended; only with the LLM unloaded or a bigger GPU.
# Then: Settings -> Speech -> Main engine = Fish Speech, and set tts.fishspeech_model if you chose s2-pro.
# Licence: the weights are non-commercial (CC BY-NC-SA 4.0 for S1-mini): personal use only.
param([ValidateSet("s1-mini", "s2-pro")][string]$Model = "s1-mini")
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$dir = Join-Path $root "runtime\fish-speech"
$pin = { param($k) (Select-String -Path (Join-Path $PSScriptRoot "versions.toml") -Pattern "^$k\s*=\s*`"([^`"]+)`"").Matches[0].Groups[1].Value }
$s1 = $Model -eq "s1-mini"
$tag = & $pin ($(if ($s1) { "fishspeech_s1_tag" } else { "fishspeech_s2_tag" }))
$repo = & $pin ($(if ($s1) { "fishspeech_s1_model" } else { "fishspeech_s2_model" }))

if (-not (Test-Path $dir)) { git clone https://github.com/fishaudio/fish-speech $dir }
git -C $dir fetch --quiet --tags origin
git -C $dir checkout --quiet $tag

$py = Join-Path $dir ".venv\Scripts\python.exe"
Push-Location $dir
try {
    # Both pins declare CUDA PyTorch as a uv extra (cu128 runs on any RTX 30/40/50).
    uv sync --python 3.12 --extra $(if ($s1) { "cu128" } else { "cu129" })
    if ($LASTEXITCODE) { throw "Fish Speech dependency install failed" }
    # torch.compile on Windows needs Triton's Windows build: without it Fish runs ~4x slower than speech.
    uv pip install --python $py "triton-windows<3.5"
    if ($LASTEXITCODE) { throw "triton-windows install failed" }
} finally { Pop-Location }

$modelDir = Join-Path $root "models\tts\fish-speech\$($repo.Split('/')[1])"
# Resumable; a gated repo fails here until its terms are accepted and `hf auth login` was run.
& $py -c "from huggingface_hub import snapshot_download; snapshot_download('$repo', local_dir=r'$modelDir')"
if ($LASTEXITCODE) { throw "Download of $repo failed (gated? accept its terms on Hugging Face, then run: hf auth login)" }
Write-Host "Fish Speech ready: $dir (model $modelDir)"
if (-not $s1) { Write-Host "Set tts.fishspeech_model = `"tts\\fish-speech\\s2-pro`" in config\ah.toml" }
