"""Model trial runs: a candidate local model, tried safely.

Why this exists (Ruru, 2026-12-04): trying a new model by hand
(`ollama run`) leaves it resident in VRAM with nothing mediating
between it, the duty jobs and ComfyUI — on this machine that can
take the PC down. So a trial rides the experiment lane instead:
it runs only in the house's free time, under the same courtesies
as every render (PAUSE, thermal guard, queue-wait), loads each
model once, runs its tests serially, and ALWAYS unloads
(keep_alive: 0) — the model never squats.

A trial never touches the production model setting; the current
model only appears as the comparison partner, loaded and released
the same way. Results (text + measurements) are posted to the
work channel and saved as a report file; judging the candidate is
Luna's work, not the house's.

Request shape (work channel, see experiment.py):

    モデル試運転：<what to check>
    モデル：<ollama tag>
    画像：<file name in ComfyUI input>   (optional)

The battery is fixed in this module — the request names only the
model. A stall aborts the battery: partial results and the reason
are reported, and every model loaded so far is unloaded first.
Not crashing the PC outranks completing the battery.
"""

import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LONG_PROMPT = (
    "雨の日の図書館について、600字程度の日本語で描写してください。"
    "情景と、そこにいる人物の気持ちが伝わるように書いてください。")
COMPARE_PROMPT = (
    "次の2つに答えてください。"
    "1)『走る』という言葉を使わずに、駅まで急ぐ様子を3文で書いてください。"
    "2) 昨日の夜8時から今日の朝7時まで、何時間ありますか。")
IMAGE_PROMPT = (
    "この画像に写っている人物の見た目を、日本語で詳しく説明してください。"
    "髪、服装、持ち物、表情、背景も含めてください。")
IMAGE_TEXT_PROMPT = (
    "この画像の中に書かれている文字を、読めるものはすべて正確に書き写してください。"
    "読めない文字は推測で埋めず、「読めない」と書いてください。"
    "文字が無ければ「文字なし」とだけ答えてください。")
AGENT_PROMPT = (
    "次の制約で、引っ越しの段取りを計画してください。"
    "制約: 荷造りは3日以内、冷蔵庫は前日に空にする、"
    "新居の鍵受け取りは引っ越し当日の朝9時、"
    "重い家具は業者に頼む。順序と、各手順の完了条件を書いてください。")
TOOL_PROMPT = (
    "次の形式のJSONだけを出力してください。前後に説明を付けないでください。"
    '{"tool": "search", "query": "...", "limit": 5} '
    "クエリは「明日の天気」で、limitは3にしてください。")
RECOVERY_PROMPT = (
    "あなたは作業エージェントです。ファイル report.txt を開こうとして"
    "「FileNotFoundError: report.txt」というエラーを受け取りました。"
    "同じ操作を繰り返さず、次に取る手と、その理由を書いてください。")
LONG_FREE_PROMPT = (
    "雨の日の図書館について、日本語で3段落の描写を書いてください。"
    "情景と、そこにいる人物の気持ちが伝わるようにしてください。"
    "文字数は気にせず、数えたり調整したりしないでください。")
LINE_PROMPT = (
    "あなたは家の姉妹の一人です。今日の自分の取り組みについて、"
    "台詞を1行だけ、日本語で書いてください。"
    "形式は「台詞」の形で、説明は付けないでください。")
CONTINUITY_PROMPT = (
    "あなたは家の姉妹の一人です。自分の取り組みとして、"
    "今気になっている問いをひとつ立ててください。"
    "なぜ気になるか、明日何を確かめたいか、"
    "どんな結果なら考えを変えるかも書いてください。")

DEFAULT_IMAGE = "fullbody_luna.png"
CALL_TIMEOUT_SECONDS = 240
BATTERY_LIMIT_SECONDS = 15 * 60
HEADROOM_MINUTES = 20
# The day's fixed job times (executor.day_jobs): a trial must be
# able to finish well before the next one starts.
JOB_MINUTES = (9 * 60 + 30, 10 * 60 + 30, 12 * 60 + 30,
               14 * 60 + 30, 20 * 60, 21 * 60 + 30)

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(:[A-Za-z0-9._-]+)?$")


class TrialError(Exception):
    """A model-side failure (missing model, HTTP error): the test
    is recorded as failed; whether the battery continues is the
    caller's decision per phase."""


class TrialTimeout(Exception):
    """A call that stalled past its timeout: the battery aborts —
    a wedged model is exactly what must not be prodded further."""


class Abort(Exception):
    """The battery stops here; partial results stand."""


def valid_model_name(name: str) -> bool:
    return bool(name) and bool(_MODEL_RE.match(name.strip()))


def parse_modeltrial_request(content: str) -> dict | None:
    text = (content or "").strip()
    if not text.startswith("モデル試運転"):
        return None
    lines = text.splitlines()
    note = re.split(r"[:：]", lines[0], maxsplit=1)[-1].strip() if lines else ""
    model = ""
    image = DEFAULT_IMAGE
    single = ""
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("モデル"):
            model = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
        if s.startswith("画像"):
            image = re.split(r"[:：]", s, maxsplit=1)[-1].strip() or image
            continue
        if s.startswith("単発"):
            # One test at a raised cap, nothing else (2026-12-21:
            # Glimmer spends ~1270 thinking tokens before a body,
            # so each capability is measured alone at 4096, with
            # cooling room between runs).
            single = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
    if not valid_model_name(model):
        return None
    return {"kind": "modeltrial", "note": note, "model": model.strip(),
            "image": image, "single": single}


def minutes_until_next_job(now_minutes: float,
                           job_minutes: tuple[int, ...] | None = None) -> float:
    times = job_minutes or JOB_MINUTES
    for t in times:
        if now_minutes < t:
            return t - now_minutes
    return times[0] + 24 * 60 - now_minutes


def can_start(now_minutes: float, queue_busy: bool | None,
              temp_c: float | None, temp_limit: float,
              headroom: float = HEADROOM_MINUTES,
              job_minutes: tuple[int, ...] | None = None) -> tuple[bool, str]:
    """The starting gates. queue_busy/temp_c of None mean the
    check itself failed — unverifiable is a no: the trial waits
    for a gap where the house can actually see the machine."""
    if queue_busy is None:
        return False, "ComfyUIのキューを確認できなかった"
    if queue_busy:
        return False, "ComfyUIのキューが空いていない"
    if temp_c is not None and temp_c >= temp_limit:
        return False, "GPUが熱い"
    if minutes_until_next_job(now_minutes, job_minutes) < headroom:
        return False, "次の定時ジョブまで余裕がない"
    return True, ""


def _post_json(url: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read()).get("error", "")
        except Exception:
            pass
        raise TrialError(f"HTTP {e.code}: {detail or e.reason}") from e
    except (TimeoutError, urllib.error.URLError, OSError) as e:
        raise TrialTimeout(f"{type(e).__name__}: {e}") from e


def _get_json(url: str, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "sweet-home/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read())


def _get_bytes(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "sweet-home/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read()


def comfy_queue_busy(comfy_base: str, get_json=None) -> bool | None:
    """True when ComfyUI has anything running or pending; None
    when the queue could not be read at all."""
    try:
        data = (get_json or _get_json)(f"{comfy_base.rstrip('/')}/queue")
        return bool(data.get("queue_running") or data.get("queue_pending"))
    except Exception:
        return None


def fetch_comfy_image(comfy_base: str, name: str, get_bytes=None) -> bytes:
    q = urllib.parse.urlencode({"filename": name, "type": "input"})
    return (get_bytes or _get_bytes)(f"{comfy_base.rstrip('/')}/view?{q}")


class TrialClient:
    """Raw Ollama calls for one trial: full stats, no retry, and
    an unload that never raises."""

    def __init__(self, base_url: str, post_json=None):
        self.base_url = base_url.rstrip("/")
        self.post_json = post_json or _post_json

    def generate(self, model: str, prompt: str,
                 images: list[str] | None = None,
                 timeout: float = CALL_TIMEOUT_SECONDS,
                 think: bool | None = None,
                 max_tokens: int | None = None) -> dict:
        body = {"model": model, "prompt": prompt, "stream": False}
        if max_tokens is not None:
            body["options"] = {"num_predict": max_tokens}
        if images:
            body["images"] = images
        if think is not None:
            body["think"] = think
        t0 = time.monotonic()
        data = self.post_json(f"{self.base_url}/api/generate", body, timeout)
        seconds = time.monotonic() - t0
        text = (data.get("response") or "").strip()
        eval_count = data.get("eval_count") or 0
        eval_seconds = (data.get("eval_duration") or 0) / 1e9
        return {
            "model": model, "prompt": prompt, "text": text,
            "think": think,
            "seconds": round(seconds, 1), "chars": len(text),
            "eval_count": eval_count,
            "tok_per_sec": round(eval_count / eval_seconds, 1)
            if eval_count and eval_seconds else None,
            "prompt_eval_count": data.get("prompt_eval_count") or 0,
        }

    def generate_chat(self, model: str, prompt: str,
                      timeout: float = CALL_TIMEOUT_SECONDS,
                      think: bool | None = None,
                      max_tokens: int | None = None,
                      images: list[str] | None = None) -> dict:
        # Same prompt through /api/chat (2026-12-21): external
        # reports that get a body out of Glimmer call the chat
        # endpoint, where Ollama separates thinking from content;
        # the house's /api/generate path returned the to=self
        # channel as the response itself.
        message = {"role": "user", "content": prompt}
        if images:
            message["images"] = images
        body = {"model": model, "stream": False,
                "messages": [message]}
        if max_tokens is not None:
            body["options"] = {"num_predict": max_tokens}
        if think is not None:
            body["think"] = think
        t0 = time.monotonic()
        data = self.post_json(f"{self.base_url}/api/chat", body, timeout)
        seconds = time.monotonic() - t0
        message = data.get("message") or {}
        text = (message.get("content") or "").strip()
        thinking = (message.get("thinking") or "").strip()
        eval_count = data.get("eval_count") or 0
        eval_seconds = (data.get("eval_duration") or 0) / 1e9
        return {
            "model": model, "prompt": prompt,
            "text": text + (f"\n[thinking {len(thinking)}字] "
                            f"{thinking[:400]}" if thinking else ""),
            "think": think,
            "seconds": round(seconds, 1), "chars": len(text),
            "eval_count": eval_count,
            "tok_per_sec": round(eval_count / eval_seconds, 1)
            if eval_count and eval_seconds else None,
            "prompt_eval_count": data.get("prompt_eval_count") or 0,
        }

    def unload(self, model: str) -> None:
        try:
            self.post_json(f"{self.base_url}/api/generate",
                           {"model": model, "keep_alive": 0}, 10)
        except Exception:
            pass


def _jp_ratio(text: str) -> float:
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return 0.0
    jp = sum(1 for c in chars
             if "ぁ" <= c <= "ん" or "ァ" <= c <= "ヶ"
             or "一" <= c <= "鿿")
    return round(jp / len(chars), 3)


def run_battery(req: dict, *, client: TrialClient, production_model: str,
                fetch_image, temp_c=None, temp_limit: float = 85.0,
                temp_detail=None, clock=time.monotonic) -> dict:
    """Run the fixed battery. Returns {tests: [...], abort: str|None};
    each test is a generate() result plus {test, status, error?},
    or a bare {test, model, status, error} when it never ran.
    Every model loaded is unloaded, whatever happens."""
    trial_model = req["model"]
    started = clock()
    tests: list[dict] = []
    abort: str | None = None

    def check_point():
        if clock() - started > BATTERY_LIMIT_SECONDS:
            raise Abort(f"全体の上限（{BATTERY_LIMIT_SECONDS // 60}分）に達した")
        if temp_c is not None and temp_c() >= temp_limit:
            # Name the zone that hit the limit (2026-12-21): the
            # house reads every thermal zone and takes the max, so
            # "GPU temperature" alone does not say which part is hot.
            detail = ""
            if temp_detail is not None:
                try:
                    detail = f"（{temp_detail()}）"
                except Exception:
                    detail = ""
            raise Abort(f"温度が上限{temp_limit:.0f}℃に達した{detail}")

    def run_one(test: str, model: str, prompt: str,
                images: list[str] | None = None,
                max_tokens: int = 1024) -> dict:
        # The house runs its slot models with think off; the
        # trial measures that condition (2026-12-21: without it
        # Glimmer's long test was English deliberation).
        r = client.generate(model, prompt, images=images,
                            max_tokens=max_tokens, think=False)
        r["test"] = test
        r["status"] = "ok"
        if test == "long":
            r["replacement_chars"] = r["text"].count("�")
            r["jp_ratio"] = _jp_ratio(r["text"])
        return r

    # Phase 1: the candidate itself — the model named in the
    # request runs every test (Ruru, 2026-12-04: no derived
    # variants; if he wants the VL build tried, the request names
    # the VL build). Long Japanese, the image test, then its half
    # of the comparison, all on the one model. A model that
    # cannot do the text tests is the whole answer — the battery
    # stops there. An image test the model cannot take (or an
    # image that cannot be fetched) is a recorded gap, not a
    # stop: the text results stand.
    if req.get("single"):
        kind = req["single"]
        prompts = {"台詞4096": ("chat_line4096", LINE_PROMPT, None),
                   "長文4096": ("chat_long4096", LONG_PROMPT, None),
                   "長文段落4096": ("chat_long_free4096",
                                     LONG_FREE_PROMPT, None),
                   "計画4096": ("chat_agent4096", AGENT_PROMPT, None),
                   "比較4096": ("chat_compare4096", COMPARE_PROMPT, None),
                   "画像4096": ("chat_image4096", IMAGE_PROMPT, "image")}
        test_name, prompt, needs = prompts.get(
            kind, ("chat_line4096", LINE_PROMPT, None))
        try:
            images = None
            if needs == "image":
                raw = fetch_image(req.get("image") or DEFAULT_IMAGE)
                images = [base64.b64encode(raw).decode("ascii")]
            # 4096 tokens at ~13 tok/s outruns the 240s call
            # timeout (2026-12-21 long single timed out at 240s
            # with no body recorded); singles get 420s.
            r = client.generate_chat(trial_model, prompt,
                                     max_tokens=4096, think=False,
                                     timeout=420, images=images)
            r["test"] = test_name
            r["status"] = "ok"
            if test_name in ("chat_long4096", "chat_long_free4096"):
                r["replacement_chars"] = r["text"].count("�")
                r["jp_ratio"] = _jp_ratio(
                    r["text"].split("\n[thinking")[0])
            tests.append(r)
        except TrialTimeout as e:
            abort = f"試運転モデルが詰まった: {e}"
        except TrialError as e:
            abort = f"試運転モデルを実行できなかった: {e}"
        finally:
            client.unload(trial_model)
        return {"tests": tests, "abort": abort}

    try:
        try:
            # Short tests first, long last (2026-12-21): the long
            # test ran first twice and the battery aborted on heat
            # before the short tests the solo slot actually needs
            # were ever measured.
            chat_r = client.generate_chat(
                trial_model, COMPARE_PROMPT, max_tokens=1024,
                think=False)
            chat_r["test"] = "chat_compare"
            chat_r["status"] = "ok"
            tests.append(chat_r)
            check_point()
            images = None
            fetch_error = None
            try:
                raw = fetch_image(req.get("image") or DEFAULT_IMAGE)
                images = [base64.b64encode(raw).decode("ascii")]
            except Exception as e:
                fetch_error = f"画像を取得できなかった: {e}"
            if fetch_error is not None:
                tests.append({"test": "image", "model": trial_model,
                              "status": "failed", "error": fetch_error})
            else:
                try:
                    tests.append(run_one("image", trial_model,
                                         IMAGE_PROMPT, images=images))
                except TrialError as e:
                    tests.append({"test": "image", "model": trial_model,
                                  "status": "failed", "error": str(e)})
            if images:
                try:
                    tests.append(run_one("image_text", trial_model,
                                         IMAGE_TEXT_PROMPT,
                                         images=images))
                except TrialError as e:
                    tests.append({"test": "image_text",
                                  "model": trial_model,
                                  "status": "failed", "error": str(e)})
            check_point()
            tests.append(run_one("compare", trial_model, COMPARE_PROMPT))
            check_point()
            # Agent-shaped tests (2026-12-20 brief): plan under
            # constraints, tool-call JSON, recovery from failure,
            # and day one of continuity — her own question and
            # what would change her mind tomorrow.
            tests.append(run_one("agent", trial_model, AGENT_PROMPT))
            check_point()
            tests.append(run_one("tool", trial_model, TOOL_PROMPT,
                                 max_tokens=256))
            tests.append(run_one("recovery", trial_model,
                                 RECOVERY_PROMPT, max_tokens=512))
            check_point()
            tests.append(run_one("continuity", trial_model,
                                 CONTINUITY_PROMPT))
            check_point()
            tests.append(run_one("long", trial_model, LONG_PROMPT))
        finally:
            client.unload(trial_model)
        check_point()
    except TrialTimeout as e:
        abort = f"試運転モデルが詰まった: {e}"
    except TrialError as e:
        abort = f"試運転モデルを実行できなかった: {e}"
    except Abort as e:
        abort = str(e)

    # Phase 2: the production model's half of the comparison,
    # measured the same way, then released as usual.
    if abort is None:
        try:
            try:
                tests.append(run_one("compare", production_model,
                                     COMPARE_PROMPT))
            except TrialError as e:
                tests.append({"test": "compare", "model": production_model,
                              "status": "failed", "error": str(e)})
            finally:
                client.unload(production_model)
        except TrialTimeout as e:
            abort = f"現行モデルが詰まった: {e}"

    return {"tests": tests, "abort": abort}


_TEST_TITLES = {"long": "(a) 長文日本語", "compare": "(c) 比較質問",
                "chat_compare": "(c2) 比較質問・chat形式",
                "chat_line4096": "(h) 短い台詞1行・上限4096・chat形式",
                "chat_long4096": "(a2) 長文日本語・上限4096・chat形式",
                "chat_long_free4096": "(a3) 長文・字数なし3段落・上限4096",
                "chat_agent4096": "(d2) 制約つき計画・上限4096・chat形式",
                "chat_compare4096": "(c3) 比較質問・上限4096・chat形式",
                "chat_image4096": "(b3) 画像理解・上限4096・chat形式",
                "image": "(b) 画像理解", "image_text": "(b2) 画像内文字",
                "agent": "(d) 制約つき計画", "tool": "(e) ツールJSON",
                "recovery": "(f) 失敗からの立て直し",
                "continuity": "(g) 連続性・初日"}


def build_report(req: dict, result: dict, production_model: str) -> str:
    lines = [f"# モデル試運転レポート: {req['model']}",
             f"確認したいこと: {req.get('note', '')}",
             f"現行モデル: {production_model}", ""]
    if result["abort"]:
        lines += [f"**打ち切り**: {result['abort']}", ""]
    for t in result["tests"]:
        lines.append(f"## {_TEST_TITLES.get(t['test'], t['test'])} — {t['model']}")
        if t["status"] != "ok":
            lines += [f"実施できず: {t.get('error', '')}", ""]
            continue
        lines.append(
            f"所要 {t['seconds']}s / 生成 {t['eval_count']}tok"
            + (f" / {t['tok_per_sec']} tok/s" if t.get("tok_per_sec") else "")
            + f" / {t['chars']}字")
        if t["test"] == "long":
            lines.append(f"置換文字 �: {t.get('replacement_chars')} / "
                         f"日本語比率: {t.get('jp_ratio')}")
        lines += ["", t["text"], ""]
    return "\n".join(lines)


def summary_line(t: dict) -> str:
    title = _TEST_TITLES.get(t["test"], t["test"])
    if t["status"] != "ok":
        return f"{title}（{t['model']}）: 実施できず — {t.get('error', '')}"
    s = (f"{title}（{t['model']}）: {t['seconds']}s"
         f" / {t['eval_count']}tok")
    if t.get("tok_per_sec"):
        s += f" / {t['tok_per_sec']} tok/s"
    s += f" / {t['chars']}字"
    if t["test"] == "long":
        s += f" / � {t.get('replacement_chars')} / 日本語比率 {t.get('jp_ratio')}"
    return s
