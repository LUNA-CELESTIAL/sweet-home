"""House-side client for the host Irodori service.

Wired through IRODORI_CMD, e.g.:
  IRODORI_CMD=python3 src/irodori_client.py --member {member} \
      --seed {seed} --out {out} --text "{text}"
  IRODORI_REF_DIR=/app/irodori-refs   (mounted read-only, F0 gate)
  IRODORI_URL=http://host.docker.internal:8899/generate
"""
import argparse
import json
import os
import urllib.request
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--member", required=True)
    ap.add_argument("--text", required=True)
    ap.add_argument("--seed", type=int, default=20261221)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    url = os.environ.get(
        "IRODORI_URL", "http://host.docker.internal:8899/generate")
    body = json.dumps({"member": args.member, "text": args.text,
                       "seed": args.seed}).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as res:
        wav = res.read()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_bytes(wav)


if __name__ == "__main__":
    main()
