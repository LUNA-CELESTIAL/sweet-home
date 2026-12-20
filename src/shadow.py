"""Shadow comparison: a candidate model on the house's REAL work.

Stage 1 of the model adoption path (Ruru, 2026-12-05). The trial
battery (modeltrial.py) proved the candidate is fast and its
Japanese does not fall apart on test prompts. What it cannot say
is how the model behaves on the calls the house actually makes
all day — above all the MANY small calls: living-room lines and
duty greetings, where a per-call quirk (thinking leaking into the
reply, a broken extraction, a foreign fragment) multiplies by
the number of calls. So this battery replays fixed house
material — the real prompt builders from generate.py and
session.py — through three configurations:

  1. the production model, exactly as the house runs it today
  2. the candidate, defaults (thinking as it comes)
  3. the candidate with thinking switched off

and reports per-call health using the house's own checks
(session.extract_line / is_broken_line), so the numbers are the
house's numbers, not a benchmark's. Nothing here touches
production: the prompts are built from fixed sample material,
the outputs go only to the work channel and the report file.

Request shape (work channel, see experiment.py):

    影比べ：<what to check>
    モデル：<ollama tag>

Safety is the trial's: idle gaps only, the same starting gates
(with a wider headroom — this battery is longer), one load per
model, always unload, a stall aborts and partial results stand.
"""

import re
import time
from pathlib import Path

from llm import LINE_MAX_TOKENS, clean_response
from modeltrial import (Abort, TrialClient, TrialError, TrialTimeout,
                        valid_model_name)

BATTERY_LIMIT_SECONDS = 20 * 60
HEADROOM_MINUTES = 30
LIVING_ORDER = ("spica", "luna", "stella", "spica",
                "sirius", "selene", "nano", "luna")

SEED = {"topic": "朝の光の測り方", "sourceMember": "スピカ",
        "quote": "窓際の光、昨日と色が違って見えたの"}
WEATHER = {"area": "", "raw": "晴れ", "rainy": False, "pop": "10"}
DIARY_BLOCK = "朝のこと"
DIARY_EVENTS = [
    {"member": "スピカ", "topic": "朝の光の測り方",
     "quote": "窓際の光、昨日と色が違って見えたの"},
    {"member": "ルナ", "topic": "温かい飲み物",
     "quote": "冷めないうちに飲むのが一番だと思う"},
]


def parse_shadow_request(content: str) -> dict | None:
    text = (content or "").strip()
    if not text.startswith("影比べ"):
        return None
    lines = text.splitlines()
    note = lines[0].split("：", 1)[-1].split(":", 1)[-1].strip() if lines else ""
    model = ""
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("モデル"):
            model = s.split("：", 1)[-1].split(":", 1)[-1].strip()
            continue
    if not valid_model_name(model):
        return None
    return {"kind": "shadow", "note": note, "model": model.strip()}


_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


def _leak(raw: str) -> bool:
    """Thinking showing in the raw reply: a sentence's worth of
    ASCII letters (an English planning passage) where a Japanese
    utterance was asked for. A stray short word — a name, an
    abbreviation — stays well under the bar."""
    return sum(len(w) for w in re.findall(r"[A-Za-z]+", raw)) >= 30


class ShadowLLM:
    """Presents one (model, think) configuration as the house's
    llm interface — generate(prompt, speaker_id) -> cleaned text —
    while recording every call's raw health for the report."""

    def __init__(self, client: TrialClient, model: str,
                 think: bool | None):
        self.client = client
        self.model = model
        self.think = think
        self.calls: list[dict] = []

    def generate(self, prompt: str, speaker_id: str = "",
                 max_tokens: int = LINE_MAX_TOKENS) -> str:
        r = self.client.generate(self.model, prompt, think=self.think,
                                 max_tokens=max_tokens)
        raw = r["text"]
        cleaned = clean_response(raw)
        self.calls.append({
            "speaker": speaker_id, "seconds": r["seconds"],
            "eval_count": r["eval_count"],
            "tok_per_sec": r["tok_per_sec"], "raw_chars": len(raw),
            "raw": raw, "cleaned": cleaned, "leak": _leak(raw),
            "replacement_chars": raw.count("�"),
        })
        return cleaned


def _line_health(shadow: ShadowLLM, mark: int) -> dict:
    """Health of the calls made since `mark` (a duty/living call
    is one generate, two when the house's retry fired). The FIRST
    attempt is what the rates judge; the retry is the house's
    safety net, recorded but not counted as the model's score."""
    from session import extract_line, is_broken_line
    made = shadow.calls[mark:]
    first = made[0]
    line = extract_line(first["cleaned"])
    return {
        "line": line,
        "quoted": "「" in first["cleaned"],
        "broken": is_broken_line(line),
        "leak": first["leak"],
        "latin": len(_LATIN_WORD.findall(line)),
        "replacement_chars": first["replacement_chars"],
        "seconds": first["seconds"],
        "tok_per_sec": first["tok_per_sec"],
        "retried": len(made) > 1,
    }


def _run_config(client: TrialClient, model: str, think: bool | None,
                label: str, check_point) -> dict:
    """One configuration over the fixed house material. Raises
    TrialTimeout/TrialError/Abort to the battery, which decides."""
    import generate as gen
    import session
    from personas import by_id

    shadow = ShadowLLM(client, model, think)
    cfg = {"label": label, "model": model, "think": think,
           "duty": None, "living": [], "diary": None}

    mark = len(shadow.calls)
    gen.duty_text(shadow, by_id("luna"), "morning", WEATHER, SEED)
    cfg["duty"] = _line_health(shadow, mark)
    check_point()

    packet = session.build_packet(SEED)
    transcript: list[dict] = []
    seen: set[str] = set()
    for pid in LIVING_ORDER:
        speaker = by_id(pid)
        prompt = session.build_prompt(packet, transcript, speaker,
                                      repeat=pid in seen)
        seen.add(pid)
        mark = len(shadow.calls)
        raw = shadow.generate(prompt, pid)
        line = session.extract_line(raw)
        retried = False
        if session.is_broken_line(line):
            raw = shadow.generate(prompt, pid)  # the house's one retry
            line = session.extract_line(raw)
            retried = True
        health = _line_health(shadow, mark)
        health["retried"] = retried
        health["speaker"] = speaker["name"]
        cfg["living"].append(health)
        if not session.is_broken_line(line):
            transcript.append({"member": pid, "name": speaker["name"],
                               "text": line})
        check_point()

    prompt = gen._section_prompt(by_id("luna"), DIARY_BLOCK, DIARY_EVENTS)
    r = client.generate(model, prompt, think=think)
    cfg["diary"] = {
        "text": clean_response(r["text"]), "seconds": r["seconds"],
        "tok_per_sec": r["tok_per_sec"], "chars": len(r["text"]),
        "leak": _leak(r["text"]),
        "replacement_chars": r["text"].count("�"),
    }
    check_point()
    return cfg


def run_shadow_battery(req: dict, *, client: TrialClient,
                       production_model: str, temp_c=None,
                       temp_limit: float = 85.0,
                       clock=time.monotonic) -> dict:
    """Configs in order: production as-run, candidate default,
    candidate think-off. The candidate's two configs share one
    load. A stall aborts; a config the model refuses (e.g. think
    control unsupported) is recorded and the battery goes on."""
    trial_model = req["model"]
    started = clock()
    configs: list[dict] = []
    abort: str | None = None

    def check_point():
        if clock() - started > BATTERY_LIMIT_SECONDS:
            raise Abort(f"全体の上限（{BATTERY_LIMIT_SECONDS // 60}分）に達した")
        if temp_c is not None and temp_c() >= temp_limit:
            raise Abort("GPU温度が上限に達した")

    plan = [(production_model, None, "現行モデル（今の運用）", True),
            (trial_model, None, "候補（既定）", False),
            (trial_model, False, "候補（思考オフ）", False)]
    loaded: str | None = None
    try:
        for model, think, label, _ in plan:
            if loaded != model:
                if loaded is not None:
                    client.unload(loaded)
                loaded = model
            try:
                configs.append(_run_config(client, model, think, label,
                                           check_point))
            except TrialError as e:
                configs.append({"label": label, "model": model,
                                "think": think, "failed": str(e)})
            check_point()
    except TrialTimeout as e:
        abort = f"モデルが詰まった: {e}"
    except Abort as e:
        abort = str(e)
    finally:
        if loaded is not None:
            client.unload(loaded)
    return {"configs": configs, "abort": abort}


def _rate(rows: list[dict], key: str) -> str:
    if not rows:
        return "-"
    bad = sum(1 for r in rows if r.get(key))
    return f"{bad}/{len(rows)}"


def config_summary(cfg: dict) -> str:
    if "failed" in cfg:
        return f"{cfg['label']}: 実施できず — {cfg['failed']}"
    living = cfg["living"]
    duty = cfg["duty"]
    secs = [h["seconds"] for h in living] + [duty["seconds"]]
    return (
        f"{cfg['label']}: 台詞{len(living) + 1}件"
        f" / 壊れ {_rate(living + [duty], 'broken')}"
        f" / 思考漏れ {_rate(living + [duty], 'leak')}"
        f" / 平均 {round(sum(secs) / len(secs), 1)}s/回"
        f" / 日記 {cfg['diary']['seconds']}s")


def build_shadow_report(req: dict, result: dict,
                        production_model: str) -> str:
    lines = [f"# 影比べレポート: {req['model']}",
             f"確認したいこと: {req.get('note', '')}",
             f"現行モデル: {production_model}", ""]
    if result["abort"]:
        lines += [f"**打ち切り**: {result['abort']}", ""]
    for cfg in result["configs"]:
        lines.append(f"## {cfg['label']} — {cfg['model']}"
                     + ("" if cfg["think"] is None
                        else f"（think={cfg['think']}）"))
        if "failed" in cfg:
            lines += [f"実施できず: {cfg['failed']}", ""]
            continue
        lines.append(f"当番: 「{cfg['duty']['line']}」"
                     f"（{cfg['duty']['seconds']}s"
                     f"{'、壊れ' if cfg['duty']['broken'] else ''}"
                     f"{'、思考漏れ' if cfg['duty']['leak'] else ''}）")
        lines.append("")
        lines.append("リビング:")
        for h in cfg["living"]:
            flags = "".join([
                " 壊れ" if h["broken"] else "",
                " 思考漏れ" if h["leak"] else "",
                f" ラテン文字{h['latin']}" if h["latin"] else "",
                " リトライ" if h["retried"] else ""])
            lines.append(f"- {h['speaker']}: 「{h['line']}」"
                         f"（{h['seconds']}s{flags}）")
        lines += ["", f"日記の節（{cfg['diary']['seconds']}s / "
                  f"{cfg['diary']['chars']}字"
                  f"{'、思考漏れ' if cfg['diary']['leak'] else ''}）:",
                  cfg["diary"]["text"], ""]
    return "\n".join(lines)
