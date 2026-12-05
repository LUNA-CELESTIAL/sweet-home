"""Shadow comparison verification (offline).

Checks:
- the request parser
- the battery over a fake Ollama transport: three configs
  (production as-run, candidate default, candidate think-off),
  the candidate's two configs under one load, every model
  unloaded at the end
- per-call health is the house's own: a first-attempt broken
  line is counted broken AND marked retried (the house's net),
  an English thinking run in the raw reply is a leak, extraction
  still finds the quoted line
- think=False actually reaches the request body
- through run_pending: with 25 minutes to the next job the
  shadow (30-minute headroom) defers while a model trial
  (20-minute headroom) behind it still runs

Run: python3 sim/simulate_shadow.py  (stdlib only)
"""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import experiment  # noqa: E402
import modeltrial  # noqa: E402
import shadow  # noqa: E402
from modeltrial import TrialClient  # noqa: E402
from shadow import parse_shadow_request, run_shadow_battery  # noqa: E402

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# --- parser -------------------------------------------------------
req = parse_shadow_request("影比べ：実材料で比べる\nモデル：trial-x")
check("parse: valid request", req is not None
      and req["kind"] == "shadow" and req["model"] == "trial-x")
check("parse: missing model refused",
      parse_shadow_request("影比べ：x") is None)
check("parse: other text ignored",
      parse_shadow_request("モデル試運転：x\nモデル：trial-x") is None)

# --- battery over a fake transport --------------------------------
living_counts: dict = {}


def script(model, think, prompt):
    if "当番の挨拶" in prompt:
        return "「おはよう、ルナです。今日は晴れで、いい朝だよ」"
    if "日記の「" in prompt and "節を書いてください" in prompt:
        return ("スピカは窓際の光について話していた。"
                "昨日と色が違って見えた、という言葉が残った。")
    # a living-room line prompt
    key = (model, think)
    living_counts[key] = living_counts.get(key, 0) + 1
    n = living_counts[key]
    if key == ("trial-x", None) and n == 1:
        return "…"  # broken first attempt; the retry answers well
    if key == ("trial-x", None) and n == 2:
        return "「光って、朝ごとに違う顔をしてるよね」"
    if key == ("trial-x", None) and n == 3:
        return ("Let me think about how she would answer this "
                "naturally and in character before replying "
                "「測るって、比べることだと思うな」")
    return "「うん、わかる気がする」"


def make_client():
    calls = []

    def post_json(url, body, timeout):
        calls.append(body)
        if body.get("keep_alive") == 0:
            return {}
        outcome = script(body["model"], body.get("think"),
                         body.get("prompt", ""))
        if isinstance(outcome, Exception):
            raise outcome
        return {"response": outcome, "eval_count": 40,
                "eval_duration": 1_000_000_000, "prompt_eval_count": 10}

    return TrialClient("http://ollama", post_json=post_json), calls


client, calls = make_client()
REQ = {"kind": "shadow", "note": "n", "model": "trial-x"}
result = run_shadow_battery(REQ, client=client,
                            production_model="house-27b")
check("battery: no abort", result["abort"] is None)
check("battery: three configs", len(result["configs"]) == 3)
prod, cand, cand_off = result["configs"]
check("battery: production ran the full material",
      prod["duty"]["line"].startswith("おはよう")
      and len(prod["living"]) == 8 and prod["diary"]["text"])
check("battery: production is clean",
      not any(h["broken"] or h["leak"] for h in prod["living"])
      and not prod["duty"]["broken"])
first = cand["living"][0]
check("battery: a broken first attempt is counted and retried",
      first["broken"] and first["retried"])
leak_row = cand["living"][1]  # the retry consumed script call 2
check("battery: thinking in the raw reply is a leak, line survives",
      leak_row["leak"] and not leak_row["broken"]
      and leak_row["line"].startswith("測るって"))
check("battery: think-off config ran clean",
      not any(h["broken"] or h["leak"] for h in cand_off["living"]))
off_bodies = [c for c in calls if c.get("think") is False]
check("battery: think=False reached the request bodies",
      len(off_bodies) == 10
      and all(c["model"] == "trial-x" for c in off_bodies))
unloaded = [c["model"] for c in calls if c.get("keep_alive") == 0]
check("battery: one unload per model, production first",
      unloaded == ["house-27b", "trial-x"])
summary = shadow.config_summary(cand)
check("report: summary counts the broken first attempt",
      "壊れ 1/9" in summary)
report = shadow.build_shadow_report(REQ, result, "house-27b")
check("report: carries lines and diary prose",
      "おはよう、ルナです" in report and "スピカは窓際の光" in report)

# --- through run_pending ------------------------------------------
class RecordingPoster:
    def __init__(self):
        self.posts = []

    def post(self, channel, name, text, file_path=None):
        self.posts.append((text, file_path))


class FakeVideo:
    def generate_raw(self, prompt, seed, out, image, duration):
        out.write_bytes(b"video")


CTX = {"ollama_base": "http://ollama", "production_model": "house-27b",
       "comfy_base": "http://comfy", "temp_c": lambda: 60.0,
       "temp_limit": 85.0, "now_minutes": lambda: 21 * 60 + 5}


def write(out_dir, msg_id, parsed):
    req_dir = out_dir / "experiments"
    req_dir.mkdir(parents=True, exist_ok=True)
    parsed["id"] = msg_id
    (req_dir / f"{msg_id}.json").write_text(
        json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
    return req_dir / f"{msg_id}.json"


with tempfile.TemporaryDirectory() as td:
    out_dir = Path(td)
    shadow_path = write(out_dir, "401",
                        parse_shadow_request("影比べ：x\nモデル：trial-x"))
    trial_path = write(out_dir, "402",
                         modeltrial.parse_modeltrial_request(
                             "モデル試運転：x\nモデル：trial-x"))

    def ok_post_json(url, body, timeout):
        if body.get("keep_alive") == 0:
            return {}
        return {"response": "応答です", "eval_count": 10,
                "eval_duration": 1_000_000_000, "prompt_eval_count": 5}

    orig_client = modeltrial.TrialClient
    orig_queue = modeltrial.comfy_queue_busy
    orig_fetch = modeltrial.fetch_comfy_image
    modeltrial.TrialClient = \
        lambda base: TrialClient(base, post_json=ok_post_json)
    modeltrial.comfy_queue_busy = lambda base: False
    modeltrial.fetch_comfy_image = lambda base, name: b"\x89PNG"
    try:
        poster = RecordingPoster()
        ran = experiment.run_pending(out_dir, FakeVideo(), poster,
                                     trial_ctx=CTX)
    finally:
        modeltrial.TrialClient = orig_client
        modeltrial.comfy_queue_busy = orig_queue
        modeltrial.fetch_comfy_image = orig_fetch
    check("pending: shadow defers at 25 min headroom, trial still runs",
          ran and (trial_path.parent / "402.done").exists()
          and not (shadow_path.parent / "401.done").exists())

print()
if fails:
    print(f"{len(fails)} FAILURES")
    sys.exit(1)
print("all shadow checks passed")
