"""ComfyUI client + multipart poster verification with stubs (stdlib).

A tiny HTTP server answers /prompt, /history/<id> and /view like
ComfyUI. Checks: the workflow template got the built prompt and seed,
the video bytes land on disk, and the poster's multipart body carries
both the payload_json and the file bytes.
Run: python3 sim/simulate_video.py
"""

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from poster import build_multipart  # noqa: E402
from video import ComfyUIClient  # noqa: E402

SEEN = {}


class Stub(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        SEEN["prompt"] = json.loads(self.rfile.read(length))
        body = json.dumps({"prompt_id": "abc123"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path.startswith("/history/"):
            body = json.dumps({"abc123": {"outputs": {"9": {"videos": [
                {"filename": "duty.mp4", "subfolder": "", "type": "output"}]}}}}).encode()
            ctype = "application/json"
        elif u.path == "/view":
            assert parse_qs(u.query)["filename"][0] == "duty.mp4"
            body = b"\x00\x00\x00\x18ftypmp42-stub"
            ctype = "video/mp4"
        else:
            body, ctype = b"{}", "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    server = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    with tempfile.TemporaryDirectory() as td:
        wf = Path(td) / "workflow.json"
        wf.write_text(json.dumps({"1": {"inputs": {"text": "{prompt}", "seed": "{seed}",
                                                   "image": "{image}", "duration": "{duration}"}}}),
                      encoding="utf-8")
        client = ComfyUIClient(base, str(wf), poll_seconds=0)
        from personas import by_id
        out = client.generate(by_id("stella"), "evening", 42, Path(td) / "out.mp4")
        assert out.read_bytes().endswith(b"stub")
        sent = SEEN["prompt"]["prompt"]["1"]["inputs"]
        assert "silver braided hair" in sent["text"] and sent["seed"] == 42, sent
        assert sent["image"] == "deformer_stella.png", sent

        body, ctype = build_multipart({"content": "こんばんは"}, out)
        assert b"payload_json" in body and b"ftypmp42" in body and "multipart" in ctype

        # Speaking videos: the duty line is embedded in the prompt,
        # and the situation follows the weather (morning) / night.
        from video import build_video_prompt, situation_for
        rainy = {"area": "東京地方", "raw": "雨", "rainy": True, "pop": "80"}
        cloudy = {"area": "東京地方", "raw": "くもり", "rainy": False, "pop": "20"}
        assert situation_for("morning", rainy) == "rainy"
        assert situation_for("morning", cloudy) == "cloudy"
        assert situation_for("morning", None) == "sunny"
        assert situation_for("evening", rainy) == "night"
        p = build_video_prompt(by_id("luna"), "morning", speech="おはよう。傘を持ってね。",
                               weather=rainy)
        assert 'speaking the phrase: "おはよう。傘を持ってね。"' in p, p
        assert "lip sync" in p and "rain droplets" in p, p
        # Opening guard: never linger on the reference as a sheet.
        assert "first frame is already inside the scene" in p, p
        assert "character sheet" in p and "white background" in p, p
        out2 = client.generate(by_id("luna"), "morning", 7, Path(td) / "out2.mp4",
                               speech="おはよう。傘を持ってね。", weather=rainy, duration=10)
        sent2 = SEEN["prompt"]["prompt"]["1"]["inputs"]
        assert "傘を持ってね" in sent2["text"], sent2
        assert sent2["duration"] == 10, sent2
        assert "[0.00s-7.00s]" in sent2["text"] and "[7.00s-10.00s]" in sent2["text"], sent2["text"]
        # Queue courtesy: while someone else's job occupies ComfyUI,
        # the house waits; a broken queue check never blocks.
        import video as video_mod
        seq = [{"queue_running": [[1, "x"]], "queue_pending": []},
               {"queue_running": [], "queue_pending": [[2, "y"]]},
               {"queue_running": [], "queue_pending": []}]
        client._json = lambda path, payload=None: seq.pop(0)
        slept_q: list[float] = []
        orig_sleep = video_mod.time.sleep
        video_mod.time.sleep = slept_q.append
        try:
            client._wait_queue_clear()
        finally:
            video_mod.time.sleep = orig_sleep
        assert slept_q == [15, 15], slept_q
        client._json = lambda path, payload=None: 1 / 0
        client._wait_queue_clear()  # must simply return
    server.shutdown()
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
