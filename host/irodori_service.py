"""Host-side Irodori-TTS service (2026-12-21).

Runs on Ruru's PC next to Ollama/ComfyUI/VOICEVOX. The house
container has no torch/GPU, so duty voice generation crosses
host.docker.internal like every other host service: the house
POSTs {member, text, seed} and gets wav bytes back. Reference
voices live on the host in REF_DIR as <member>.wav, never in git.

Run (from the sweet-home checkout on the host):
  IRODORI_DIR=./Irodori-TTS IRODORI_REF_DIR=./irodori-refs \
    python3 host/irodori_service.py
Env: IRODORI_PORT (8899), IRODORI_CHECKPOINT
     (Aratako/Irodori-TTS-v5-Small)
"""
import json
import os
import shutil
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

IRODORI_DIR = Path(os.environ.get("IRODORI_DIR", "./Irodori-TTS"))
REF_DIR = Path(os.environ.get("IRODORI_REF_DIR", "./irodori-refs"))
CHECKPOINT = os.environ.get("IRODORI_CHECKPOINT",
                            "Aratako/Irodori-TTS-v5-Small")
PORT = int(os.environ.get("IRODORI_PORT", "8899"))
MEMBERS = {"luna", "sirius", "spica", "stella", "selene", "nano",
           "hina", "kohaku"}


def generate(member: str, text: str, seed: int) -> bytes:
    ref = REF_DIR / f"{member}.wav"
    if member not in MEMBERS or not ref.exists():
        raise ValueError(f"no reference voice for {member}")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.wav"
        uv = shutil.which("uv") or str(
            Path.home() / ".local" / "bin" / "uv")
        subprocess.run(
            [uv, "run", "--no-sync", "python", "infer.py",
             "--hf-checkpoint", CHECKPOINT,
             "--ref-wav", str(ref.resolve()),
             "--text", text,
             "--seed", str(seed),
             "--num-candidates", "1",
             "--output-wav", str(out)],
            cwd=IRODORI_DIR, check=True, timeout=600,
            capture_output=True,
            env={**os.environ, "HF_HUB_DISABLE_XET": "1",
                 # GB10 (sm121): JIT fusion calls nvrtc with an
                 # arch this torch does not know; eager works.
                 "PYTORCH_JIT": "0"})
        return out.read_bytes()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/generate":
            self.send_response(404); self.end_headers(); return
        try:
            body = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length", 0))))
            wav = generate(body["member"], body["text"],
                           int(body.get("seed", 20261221)))
        except Exception as e:
            print(f"irodori: generate failed: {e!r}", flush=True)
            self.send_response(500); self.end_headers()
            self.wfile.write(str(e).encode()); return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(wav)))
        self.end_headers()
        self.wfile.write(wav)

    def log_message(self, fmt, *args):
        print("irodori:", fmt % args, flush=True)


if __name__ == "__main__":
    print(f"irodori service on :{PORT} "
          f"(dir={IRODORI_DIR} refs={REF_DIR})", flush=True)
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
