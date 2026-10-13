import os
import subprocess
import sys

# C-4 / 5.1: the voice stack may take 2-3 cores at most. Native math libraries otherwise start one thread
# per core (numpy's OpenBLAS, OpenMP inside torch and onnxruntime) and spike every core on small jobs.
# Set before numpy or torch is imported, which happens after this package is.
for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_var, "2")


def ensure_utf8(module: str) -> None:
    """Re-run in Python UTF-8 mode: some dependencies (pocket-tts) open text files with the locale
    encoding, which is cp1252 on Windows."""
    if not sys.flags.utf8_mode:
        os.environ["PYTHONUTF8"] = "1"
        sys.exit(subprocess.call([sys.executable, "-X", "utf8", "-m", module, *sys.argv[1:]]))
