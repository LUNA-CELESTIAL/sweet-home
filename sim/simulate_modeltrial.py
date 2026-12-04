"""Model trial verification (offline).

Checks:
- the request parser (valid, missing model, bad model name,
  non-trial text ignored)
- the starting gates: queue busy / queue unverifiable / hot /
  not enough headroom before the next day job all say no
- the battery's shape with a fake Ollama transport: the named
  trial model runs long + image + compare and unloads; the
  production model runs compare and unloads — one model at a
  time, in that order (no derived -vl variant: the request names
  the exact build to try)
- an image test the model refuses is a recorded gap, not a stop
- a stall (timeout) aborts the battery, the loaded model is
  still unloaded, and later phases never run
- the report and summary carry the measurements
- through run_pending: a shut gate leaves the request pending
  and a later experiment still runs; the production model named
  as the candidate is refused and closed

Run: python3 sim/simulate_modeltrial.py  (stdlib only)
"""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import experiment  # noqa: E402
import modeltrial  # noqa: E402
from modeltrial import (TrialClient, TrialError, TrialTimeout,  # noqa: E402
                        can_start, parse_modeltrial_request, run_battery)

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# --- parser -------------------------------------------------------
req = parse_modeltrial_request(
    "モデル試運転：Qwen4の試運転\nモデル：qwen4-35b-a3b")
check("parse: valid request", req is not None
      and req["kind"] == "modeltrial" and req["model"] == "qwen4-35b-a3b"
      and req["image"] == "fullbody_luna.png")
check("parse: image override",
      parse_modeltrial_request(
          "モデル試運転：x\nモデル：m1\n画像：other.png")["image"] == "other.png")
check("parse: missing model refused",
      parse_modeltrial_request("モデル試運転：x") is None)
check("parse: bad model name refused",
      parse_modeltrial_request("モデル試運転：x\nモデル：Bad Name!") is None)
check("parse: other text ignored",
      parse_modeltrial_request("実験：x\nプロンプト：\ny") is None)

# --- gates --------------------------------------------------------
check("gate: all clear", can_start(15 * 60, False, 60.0, 85.0)[0])
check("gate: queue busy", not can_start(15 * 60, True, 60.0, 85.0)[0])
check("gate: queue unverifiable", not can_start(15 * 60, None, 60.0, 85.0)[0])
check("gate: hot", not can_start(15 * 60, False, 90.0, 85.0)[0])
check("gate: 20 min before the diary is too tight",
      not can_start(21 * 60 + 15, False, 60.0, 85.0)[0])
check("gate: after the diary the night is wide open",
      can_start(22 * 60, False, 60.0, 85.0)[0])

# --- battery over a fake transport --------------------------------
CANNED = "これはテスト応答です。日本語の文章がここに入ります。"


def make_client(behavior):
    """behavior(model, has_images) -> dict | Exception instance."""
    calls = []

    def post_json(url, body, timeout):
        calls.append(body)
        if body.get("keep_alive") == 0:
            return {}
        outcome = behavior(body["model"], "images" in body)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client = TrialClient("http://ollama", post_json=post_json)
    return client, calls


def ok_response(text=CANNED):
    return {"response": text, "eval_count": 100,
            "eval_duration": 2_000_000_000, "prompt_eval_count": 20}


def generated_models(calls):
    return [c["model"] for c in calls if c.get("keep_alive") != 0]


def unloaded_models(calls):
    return [c["model"] for c in calls if c.get("keep_alive") == 0]


REQ = {"kind": "modeltrial", "note": "n", "model": "trial-x",
       "image": "fullbody_luna.png"}

client, calls = make_client(lambda m, img: ok_response())
result = run_battery(REQ, client=client, production_model="house-27b",
                     fetch_image=lambda name: b"\x89PNG")
check("battery: no abort on the happy path", result["abort"] is None)
check("battery: order is trial x3, then production",
      generated_models(calls) == ["trial-x", "trial-x", "trial-x",
                                  "house-27b"])
check("battery: every model unloaded, in order",
      unloaded_models(calls) == ["trial-x", "house-27b"])
check("battery: the image test carried the image",
      any("images" in c for c in calls))
tests = {t["test"] + "/" + t["model"]: t for t in result["tests"]}
long_t = tests["long/trial-x"]
check("battery: stats recorded (tok/s from eval_duration)",
      long_t["tok_per_sec"] == 50.0 and long_t["eval_count"] == 100)
check("battery: long-text health stats",
      long_t["replacement_chars"] == 0 and long_t["jp_ratio"] > 0.5)
report = modeltrial.build_report(REQ, result, "house-27b")
check("report: carries answers and measurements",
      CANNED in report and "50.0 tok/s" in report)

# The model refuses images -> recorded gap, battery completes
def no_images(model, img):
    if img:
        return TrialError("HTTP 400: this model cannot take images")
    return ok_response()

client, calls = make_client(no_images)
result = run_battery(REQ, client=client, production_model="house-27b",
                     fetch_image=lambda name: b"\x89PNG")
img_t = [t for t in result["tests"] if t["test"] == "image"][0]
check("battery: a refused image test is a recorded gap",
      result["abort"] is None and img_t["status"] == "failed")
check("battery: production compare still ran after the image gap",
      generated_models(calls)[-1] == "house-27b")

# A stall aborts: unload still happens, later phases never run
def stall(model, img):
    return TrialTimeout("TimeoutError: timed out")

client, calls = make_client(stall)
result = run_battery(REQ, client=client, production_model="house-27b",
                     fetch_image=lambda name: b"\x89PNG")
check("battery: a stall aborts with a reason",
      result["abort"] is not None and "詰まった" in result["abort"])
check("battery: the stalled model was still unloaded",
      unloaded_models(calls) == ["trial-x"])
check("battery: nothing ran after the stall",
      generated_models(calls) == ["trial-x"] and len(result["tests"]) == 0)

# --- through run_pending ------------------------------------------
class RecordingPoster:
    def __init__(self):
        self.posts = []

    def post(self, channel, name, text, file_path=None):
        self.posts.append(text)


class FakeVideo:
    def generate_raw(self, prompt, seed, out, image, duration):
        out.write_bytes(b"video")


def write_req(out_dir, msg_id, content):
    req_dir = out_dir / "experiments"
    req_dir.mkdir(parents=True, exist_ok=True)
    parsed = parse_modeltrial_request(content) or \
        experiment.parse_request(content)
    parsed["id"] = msg_id
    (req_dir / f"{msg_id}.json").write_text(
        json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
    return req_dir / f"{msg_id}.json"


CTX = {"ollama_base": "http://ollama", "production_model": "house-27b",
       "comfy_base": "http://comfy", "temp_c": lambda: 60.0,
       "temp_limit": 85.0, "now_minutes": lambda: 15 * 60}

with tempfile.TemporaryDirectory() as td:
    out_dir = Path(td)
    # Gate shut (15 min before the evening duty): the trial waits,
    # and the video experiment behind it still runs.
    trial_path = write_req(out_dir, "101",
                           "モデル試運転：x\nモデル：trial-x")
    video_path = write_req(out_dir, "102", "実験：v\nプロンプト：\np")
    ctx_late = dict(CTX, now_minutes=lambda: 19 * 60 + 50)
    poster = RecordingPoster()
    ran = experiment.run_pending(out_dir, FakeVideo(), poster,
                                 trial_ctx=ctx_late)
    check("pending: a gated trial defers and the next request runs", ran)
    check("pending: the deferred trial is still pending",
          not (trial_path.parent / "101.done").exists())
    check("pending: the video experiment closed",
          (video_path.parent / "102.done").exists())

with tempfile.TemporaryDirectory() as td:
    out_dir = Path(td)
    # The production model named as the candidate: refused, closed.
    path = write_req(out_dir, "201", "モデル試運転：x\nモデル：house-27b")
    poster = RecordingPoster()
    ran = experiment.run_pending(out_dir, FakeVideo(), poster, trial_ctx=CTX)
    check("pending: production-as-candidate refused and closed",
          ran and (path.parent / "201.done").exists()
          and any("現行モデル" in p for p in poster.posts))


class DiscordRulePoster:
    """Refuses any post over Discord's 2,000-character limit, the
    way the real channel did on the first live trial."""

    def __init__(self):
        self.posts = []

    def post(self, channel, name, text, file_path=None):
        if text and len(text) > 2000:
            raise RuntimeError("HTTP Error 400: Bad Request")
        self.posts.append((text, file_path))


with tempfile.TemporaryDirectory() as td:
    out_dir = Path(td)
    path = write_req(out_dir, "301", "モデル試運転：x\nモデル：trial-x")

    def long_post_json(url, body, timeout):
        if body.get("keep_alive") == 0:
            return {}
        return {"response": "あ" * 2500, "eval_count": 100,
                "eval_duration": 2_000_000_000, "prompt_eval_count": 20}

    orig_client = modeltrial.TrialClient
    orig_queue = modeltrial.comfy_queue_busy
    orig_fetch = modeltrial.fetch_comfy_image
    modeltrial.TrialClient = \
        lambda base: TrialClient(base, post_json=long_post_json)
    modeltrial.comfy_queue_busy = lambda base: False
    modeltrial.fetch_comfy_image = lambda base, name: b"\x89PNG"
    try:
        poster = DiscordRulePoster()
        ran = experiment.run_pending(out_dir, FakeVideo(), poster,
                                     trial_ctx=CTX)
    finally:
        modeltrial.TrialClient = orig_client
        modeltrial.comfy_queue_busy = orig_queue
        modeltrial.fetch_comfy_image = orig_fetch
    texts = [t for t, _ in poster.posts]
    check("pending: an over-limit long text still completes the trial",
          ran and (path.parent / "301.done").exists())
    check("pending: the report attachment went up",
          any(f is not None and str(f).endswith("-modeltrial.md")
              for _, f in poster.posts))
    check("pending: the long text arrived in chunks under the limit",
          sum(1 for t in texts if "長文テストの全文" in t) == 2)

print()
if fails:
    print(f"{len(fails)} FAILURES")
    sys.exit(1)
print("all modeltrial checks passed")
