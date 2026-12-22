"""Experiment jobs: one-off renders in the house's free time.

The split of labour (Ruru's design, 2026-11-25): the prompt is
written by the Luna with memory and context — never by the local
model. The house only renders, in a gap between its regular jobs,
under the usual courtesies (queue-wait, pace, thermal guard, PAUSE).

A request is a message in the work channel (#作業場) from the guild
owner or the bot account (Luna's relay), shaped like:

    実験：<what to check>
    画像：<file name in ComfyUI input>
    尺：<seconds>
    プロンプト：
    <the prompt, verbatim>

The result — the video, the prompt used, and a 1fps frame sheet —
is posted back to the work channel. It never enters the living
room or the diary cycle.

A second request kind renders a still image instead — the pixel
i2i spec v1 (see pixel.py), written by the same hand:

    画像実験：<what to check>
    対象：<member id or name>
    denoise：<0.45 etc.>        (optional)
    追加タグ：<extra tags>       (optional)

The member's anchor (deformer_<id>.png) and identity tags come
from pixel.py; the result PNG is posted back the same way.

A third kind changes the outfit instead — the costume lane
(see costume.py), full-body illustration i2i with no pixel
trigger and no LoRA:

    衣装実験：<what to check>
    対象：<member id or name>     (defaults to Luna)
    denoise：<0.75 etc.>          (optional)
    衣装：
    <the compressed costume prompt, may span lines>

The member's identity tags (outfit excluded) come from
costume.py; the costume text arrives with the request, written
beforehand by the Luna doing the verification.

A fourth kind is not an experiment at all: a 週間テーマ：
request files a week of prepared living-room topics (see
topics.py). It runs no generation — the entries are stored and
the watcher acknowledges them in the channel.

A fifth kind trials a candidate local LLM (see modeltrial.py):

    モデル試運転：<what to check>
    モデル：<ollama tag>
    画像：<file name in ComfyUI input>   (optional)

The battery is fixed in modeltrial.py; the result — texts and
measurements — is posted back the same way, with the full report
attached as a file.

A sixth kind is the shadow comparison (see shadow.py), stage 1
of putting a trialled model to work: the house's real material
(duty, living lines, a diary section) replayed through the
production model and the candidate, per-call health counted.

    影比べ：<what to check>
    モデル：<ollama tag>

A seventh kind tests whether the duty video's mouth follows a
prepared voice (Irodori-TTS, 2026-12-17): the wav rides as a
message attachment, the house uploads it to ComfyUI and renders
with a named workflow variant — B forces the audio latent, C
only replaces the audio track. The final sound is the wav itself
either way. It runs under the same idle management as every
experiment, never beside the house's own renders:

    音声実験：<what to check>
    方式：<B or C>
    対象：<member id or name>
    台詞：<the line the wav speaks>
    尺：<seconds>
    (wav attached to the message)

An eighth kind generates a voice line house-side through the
host Irodori service (2026-12-21) and posts the wav back to the
work channel — the workshop door for voice checks:

    声実験：<what to check>
    対象：<member id or name>
    台詞：<the line to speak>
"""

import json
import re
import subprocess
import time
import urllib.request
from pathlib import Path

from modeltrial import parse_modeltrial_request
from shadow import parse_shadow_request
from topics import append_topics, parse_topics_request

DEFAULT_IMAGE = "deformer_luna.png"


def parse_request(content: str) -> dict | None:
    text = content.strip()
    if not text.startswith("実験"):
        return None
    lines = text.splitlines()
    note = re.split(r"[:：]", lines[0], maxsplit=1)[-1].strip() if lines else ""
    image = DEFAULT_IMAGE
    duration = 5.0
    prompt_lines: list[str] = []
    in_prompt = False
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("画像"):
            image = re.split(r"[:：]", s, maxsplit=1)[-1].strip() or image
            continue
        if s.startswith("尺"):
            m = re.search(r"(\d+(?:\.\d+)?)", s)
            if m:
                duration = float(m.group(1))
            continue
        if s.startswith("プロンプト"):
            in_prompt = True
            continue
        if in_prompt:
            prompt_lines.append(ln)
    prompt = "\n".join(prompt_lines).strip().strip("`").strip()
    if not prompt:
        return None
    return {"note": note, "image": image, "duration": duration, "prompt": prompt}


def parse_pixel_request(content: str) -> dict | None:
    text = content.strip()
    if not text.startswith("画像実験"):
        return None
    lines = text.splitlines()
    note = re.split(r"[:：]", lines[0], maxsplit=1)[-1].strip() if lines else ""
    member = ""
    denoise = None
    extra = ""
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("対象"):
            member = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
        if s.lower().startswith("denoise") or s.startswith("デノイズ"):
            m = re.search(r"(\d+(?:\.\d+)?)", s)
            if m:
                denoise = float(m.group(1))
            continue
        if s.startswith("追加タグ"):
            extra = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
    if not member:
        return None
    # Accept the member's Japanese name as well as the id.
    try:
        from personas import PERSONAS
        for m in PERSONAS:
            if member in (m["id"], m["name"]):
                member = m["id"]
                break
    except Exception:
        pass
    req = {"kind": "pixel", "note": note, "member": member, "extra": extra}
    if denoise is not None:
        req["denoise"] = denoise
    return req


def parse_costume_request(content: str) -> dict | None:
    text = content.strip()
    if not text.startswith("衣装実験"):
        return None
    lines = text.splitlines()
    note = re.split(r"[:：]", lines[0], maxsplit=1)[-1].strip() if lines else ""
    member = "luna"
    denoise = None
    costume_lines: list[str] = []
    in_costume = False
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("対象"):
            member = re.split(r"[:：]", s, maxsplit=1)[-1].strip() or member
            continue
        if s.lower().startswith("denoise") or s.startswith("デノイズ"):
            m = re.search(r"(\d+(?:\.\d+)?)", s)
            if m:
                denoise = float(m.group(1))
            continue
        if s.startswith("衣装"):
            in_costume = True
            rest = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            if rest and rest != s:
                costume_lines.append(rest)
            continue
        if in_costume:
            costume_lines.append(ln)
    costume = ", ".join(
        l.strip().rstrip(",") for l in costume_lines if l.strip())
    if not costume:
        return None
    # Accept the member's Japanese name as well as the id.
    try:
        from personas import PERSONAS
        for m in PERSONAS:
            if member in (m["id"], m["name"]):
                member = m["id"]
                break
    except Exception:
        pass
    req = {"kind": "costume", "note": note, "member": member,
           "costume": costume}
    if denoise is not None:
        req["denoise"] = denoise
    return req


AUDIO_WORKFLOWS = {"B": "duty_h3_irodori_B.json",
                   "C": "duty_h3_irodori_C.json"}
AUDIO_REQUIRED_NODES = {
    "B": ["LoadAudio", "VAEEncodeAudio", "SolidMask",
          "SetLatentNoiseMask", "LTXVSeparateAVLatent",
          "LTXVConcatAVLatent", "CreateVideo"],
    "C": ["LoadAudio", "CreateVideo"],
}


def parse_audio_request(content: str) -> dict | None:
    text = content.strip()
    if not text.startswith("音声実験"):
        return None
    lines = text.splitlines()
    note = re.split(r"[:：]", lines[0], maxsplit=1)[-1].strip() if lines else ""
    req = {"kind": "audio", "note": note, "variant": "", "member": "luna",
           "line": "", "duration": 11.0, "seed": 20261217}
    for ln in lines[1:]:
        t = ln.strip()
        if t.startswith("方式"):
            req["variant"] = re.split(r"[:：]", t, maxsplit=1)[-1].strip().upper()
        elif t.startswith("対象"):
            req["member"] = re.split(r"[:：]", t, maxsplit=1)[-1].strip() or "luna"
        elif t.startswith("台詞"):
            req["line"] = re.split(r"[:：]", t, maxsplit=1)[-1].strip()
        elif t.startswith("尺"):
            m = re.search(r"(\d+(?:\.\d+)?)", t)
            if m:
                req["duration"] = float(m.group(1))
        elif t.lower().startswith("seed"):
            m = re.search(r"(\d+)", t)
            if m:
                req["seed"] = int(m.group(1))
    if req["variant"] not in AUDIO_WORKFLOWS or not req["line"]:
        return None
    try:
        from personas import PERSONAS
        for member in PERSONAS:
            if req["member"] in (member["id"], member["name"]):
                req["member"] = member["id"]
                break
    except Exception:
        pass
    return req


def parse_voice_request(content: str) -> dict | None:
    text = content.strip()
    if not text.startswith("声実験"):
        return None
    lines = text.splitlines()
    note = re.split(r"[:：]", lines[0], maxsplit=1)[-1].strip() if lines else ""
    req = {"kind": "voice", "note": note, "member": "luna", "line": ""}
    for ln in lines[1:]:
        t = ln.strip()
        if t.startswith("対象"):
            req["member"] = re.split(r"[:：]", t, maxsplit=1)[-1].strip() or "luna"
        elif t.startswith("台詞"):
            req["line"] = re.split(r"[:：]", t, maxsplit=1)[-1].strip()
    if not req["line"]:
        return None
    try:
        from personas import PERSONAS
        for member in PERSONAS:
            if req["member"] in (member["id"], member["name"]):
                req["member"] = member["id"]
                break
    except Exception:
        pass
    return req


def download_attachment(url: str, dest: Path) -> Path:
    """Fetch a Discord attachment (the audio experiment's wav).
    The CDN wants a browser-like User-Agent."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (sweet-home)"})
    with urllib.request.urlopen(req, timeout=120) as res:
        data = res.read()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


class ExperimentWatcher:
    """Polls the work channel for experiment requests, the same
    baseline way as the control watcher: history is never acted on,
    only messages that arrive while the house listens."""

    def __init__(self, token: str, work_channel_id: str, out_dir: Path,
                 state_path: Path, allowed_authors: set[str], fetch=None):
        self.token = token if token.startswith("Bot ") else f"Bot {token}"
        self.channel_id = work_channel_id
        self.out_dir = out_dir
        self.state_path = state_path
        self.allowed = allowed_authors
        self.fetch = fetch or self._fetch_messages
        self.last_seen: str | None = None
        if state_path.exists():
            try:
                self.last_seen = json.loads(
                    state_path.read_text(encoding="utf-8")).get("last_seen")
            except Exception:
                self.last_seen = None

    def _fetch_messages(self, after: str | None) -> list[dict]:
        url = f"https://discord.com/api/v10/channels/{self.channel_id}/messages?limit=10"
        if after:
            url += f"&after={after}"
        req = urllib.request.Request(
            url, headers={"Authorization": self.token, "User-Agent": "sweet-home/0.1"})
        with urllib.request.urlopen(req, timeout=30) as res:
            return json.loads(res.read())

    def _save_state(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps({"last_seen": self.last_seen}), encoding="utf-8")

    def _post(self, text: str) -> None:
        """A short acknowledgement back into the work channel."""
        try:
            req = urllib.request.Request(
                f"https://discord.com/api/v10/channels/{self.channel_id}/messages",
                data=json.dumps({"content": text}).encode("utf-8"),
                headers={"Authorization": self.token,
                         "Content-Type": "application/json",
                         "User-Agent": "sweet-home/0.1"},
                method="POST")
            urllib.request.urlopen(req, timeout=30).read()
        except Exception as e:
            print(f"experiment watcher: ack post failed: {e}", flush=True)

    def poll_once(self) -> dict | None:
        try:
            messages = self.fetch(self.last_seen)
        except Exception as e:
            print(f"experiment watcher: fetch failed: {e!r}", flush=True)
            return None
        if self.last_seen is None:
            if messages:
                self.last_seen = messages[0]["id"]
            else:
                # Empty channel: the baseline is "nothing yet".
                # The sentinel keeps the NEXT poll from treating
                # the first real post as a baseline and swallowing
                # it (2026-11-25: an empty work channel at first
                # start ate the first experiment/vlog requests).
                self.last_seen = "0"
            self._save_state()
            return None
        found = None
        for msg in reversed(messages):  # oldest first
            self.last_seen = msg["id"]
            author = str((msg.get("author") or {}).get("id"))
            if author not in self.allowed:
                continue
            topics = parse_topics_request(msg.get("content", ""))
            if topics is not None:
                added = append_topics(self.out_dir, topics)
                print(f"topics: weekly topics received ({added} new)",
                      flush=True)
                if added:
                    self._post(f"週間テーマを受け取ったよ（{added}件）。"
                               "その日のリビングで使うね。")
                continue
            import living_trigger as _lt
            decision = _lt.parse_living_decision(msg.get("content", ""))
            if decision is not None:
                _lt.save_decision(self.out_dir, decision, msg["id"])
                continue
            living_req = _lt.parse_living_request(msg.get("content", ""))
            if living_req is not None:
                living_req["id"] = msg["id"]
                _lt.save_request(self.out_dir, living_req)
                self._post("リビング開始を受け取ったよ。"
                           "プレビューを作業場に出すね。")
                continue
            req = parse_voice_request(msg.get("content", "")) or \
                parse_audio_request(msg.get("content", "")) or \
                parse_request(msg.get("content", "")) or \
                parse_pixel_request(msg.get("content", "")) or \
                parse_costume_request(msg.get("content", "")) or \
                parse_modeltrial_request(msg.get("content", "")) or \
                parse_shadow_request(msg.get("content", ""))
            if req is None:
                continue
            req["id"] = msg["id"]
            req_dir = self.out_dir / "experiments"
            req_dir.mkdir(parents=True, exist_ok=True)
            if req.get("kind") == "audio":
                wav = next((a for a in msg.get("attachments") or []
                            if str(a.get("filename", "")).lower()
                            .endswith(".wav")), None)
                if wav is None:
                    self._post("音声実験を受け取ったけど、wavの添付が"
                               "なかったよ。wavを付けて出し直してね。")
                    continue
                try:
                    download_attachment(wav["url"],
                                        req_dir / f"{msg['id']}.wav")
                except Exception as e:
                    self._post(f"音声実験のwavを受け取れなかったよ: {e}")
                    continue
                req["audio_file"] = f"{msg['id']}.wav"
            (req_dir / f"{msg['id']}.json").write_text(
                json.dumps(req, ensure_ascii=False, indent=1), encoding="utf-8")
            if req.get("kind") == "audio":
                print(f"experiment: audio request received "
                      f"'{req['note']}' (variant={req['variant']}, "
                      f"member={req['member']})", flush=True)
            elif req.get("kind") == "shadow":
                print(f"experiment: shadow comparison request received "
                      f"'{req['note']}' (model={req['model']})", flush=True)
            elif req.get("kind") == "modeltrial":
                print(f"experiment: model trial request received "
                      f"'{req['note']}' (model={req['model']})", flush=True)
            elif req.get("kind") == "pixel":
                print(f"experiment: pixel request received '{req['note']}' "
                      f"(member={req['member']}, "
                      f"denoise={req.get('denoise', 'default')})", flush=True)
            elif req.get("kind") == "costume":
                print(f"experiment: costume request received '{req['note']}' "
                      f"(member={req['member']}, "
                      f"denoise={req.get('denoise', 'default')})", flush=True)
            elif req.get("kind") == "voice":
                print(f"experiment: voice request received "
                      f"'{req['note']}' (member={req['member']})", flush=True)
            else:
                print(f"experiment: request received '{req['note']}' "
                      f"(image={req.get('image')}, {req.get('duration')}s)",
                      flush=True)
            found = req
        if messages:
            self._save_state()
        return found

    def run_forever(self, interval_seconds: int = 60):
        while True:
            try:
                self.poll_once()
            except Exception as e:
                # A watcher thread must never die silently
                # (2026-12-22: both watchers stopped at 19:49
                # the night before and requests piled up unseen).
                print(f"watcher poll failed (src/experiment.py): {e!r}", flush=True)
            time.sleep(interval_seconds)


def pending_requests(out_dir: Path) -> list[Path]:
    req_dir = out_dir / "experiments"
    if not req_dir.exists():
        return []
    return sorted(p for p in req_dir.glob("*.json")
                  if not (req_dir / f"{p.stem}.done").exists())


def extract_frame_sheet(video_path: Path) -> Path | None:
    """1fps frames tiled into one sheet (left to right, 1s apart),
    so the frames can be judged from a single image. None on any
    failure — the video post still carries the result."""
    sheet = video_path.with_name(video_path.stem + "-frames.png")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(video_path),
             "-vf", "fps=1,scale=512:-1,tile=5x1", "-frames:v", "1", str(sheet)],
            check=True, capture_output=True, timeout=120)
        return sheet if sheet.exists() else None
    except Exception:
        return None


def extract_last_frame(video_path: Path) -> Path | None:
    """The final frame of a take, as a still — the hinge a chained
    continuation (vlog 継続） starts from. None on any failure."""
    frame = video_path.with_name(video_path.stem + "-last.png")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-sseof", "-0.1", "-i", str(video_path),
             "-frames:v", "1", str(frame)],
            check=True, capture_output=True, timeout=120)
        return frame if frame.exists() else None
    except Exception:
        return None


def run_pending(out_dir: Path, video, poster, trial_ctx=None) -> bool:
    """Run the oldest pending experiment, if any. Returns True when
    one ran (time was consumed). Failure is reported to the work
    channel and the request is still closed — no silent retries.
    A model trial whose starting gates are shut is the one
    exception: it stays pending (the gates, not the request, are
    what is not ready) and the next request gets its turn."""
    pending = pending_requests(out_dir)
    if not pending or video is None:
        return False
    for req_path in pending:
        req = json.loads(req_path.read_text(encoding="utf-8"))
        if req.get("kind") == "modeltrial":
            if _run_modeltrial(req_path, req, out_dir, poster, trial_ctx):
                return True
            continue
        if req.get("kind") == "shadow":
            if _run_shadow(req_path, req, out_dir, poster, trial_ctx):
                return True
            continue
        if req.get("kind") == "pixel":
            return _run_pixel(req_path, req, out_dir, video, poster)
        if req.get("kind") == "costume":
            return _run_costume(req_path, req, out_dir, video, poster)
        if req.get("kind") == "audio":
            return _run_audio(req_path, req, out_dir, video, poster)
        if req.get("kind") == "voice":
            return _run_voice(req_path, req, out_dir, poster)
        print(f"experiment: starting '{req['note']}'", flush=True)
        out_video = out_dir / "experiments" / f"{req_path.stem}.mp4"
        try:
            video.generate_raw(req["prompt"], abs(hash(req_path.stem)) % 100_000,
                               out_video, req["image"], req["duration"])
            sheet = extract_frame_sheet(out_video)
            poster.post(
                "work", "実験",
                f"実験の結果だよ。\n確認したいこと: {req['note']}\n"
                f"使ったプロンプト:\n{req['prompt']}",
                file_path=out_video)
            if sheet is not None:
                poster.post("work", "実験", "フレーム切り出し（1fps、左から1秒ごと）",
                            file_path=sheet)
            else:
                poster.post("work", "実験", "フレーム切り出しはできなかった。動画の方を見てね。")
            print(f"experiment: done '{req['note']}'", flush=True)
        except Exception as e:
            print(f"experiment: FAILED '{req['note']}': {e}", flush=True)
            poster.post("work", "実験",
                        f"実験が失敗したよ: {e}\n使おうとしたプロンプト:\n{req['prompt']}")
        (req_path.parent / f"{req_path.stem}.done").touch()
        return True
    return False


def _run_voice(req_path, req, out_dir, poster) -> bool:
    import voicesupply as _vs
    out_wav = out_dir / "experiments" / f"{req_path.stem}-voice.wav"
    try:
        made = _vs.generate_voice(req["member"], req["line"], out_wav)
        if made is None:
            poster.post("work", "実験",
                        f"声実験ができなかったよ（{req['member']}）。"
                        "Irodoriサービスか参照音声、F0検品のどれかで止まったみたい。")
        else:
            poster.post("work", "実験",
                        f"声実験の結果だよ。\n確認したいこと: {req['note']}\n"
                        f"対象: {req['member']}\n台詞: {req['line']}",
                        file_path=made)
    except Exception as e:
        poster.post("work", "実験", f"声実験が失敗したよ: {e}")
    (req_path.parent / f"{req_path.stem}.done").touch()
    return True


def _gate(trial_ctx, headroom: float) -> tuple[bool, str]:
    """The starting gates shared by the model jobs (trial and
    shadow): ComfyUI idle, GPU cool, and enough room before the
    next day job for this job's own headroom."""
    import modeltrial
    queue_busy = modeltrial.comfy_queue_busy(trial_ctx["comfy_base"])
    temp = None
    if trial_ctx.get("temp_c"):
        try:
            temp = trial_ctx["temp_c"]()
        except Exception:
            temp = None
    job_minutes = None
    if trial_ctx.get("date") is not None:
        import schedule as _sched
        job_minutes = _sched.job_minutes(trial_ctx["date"])
        if _sched.is_maintenance(trial_ctx["date"]):
            # The closing marker is not a real job; the trial may
            # use the whole maintenance day after the morning duty.
            job_minutes = (9 * 60 + 30, 21 * 60 + 30)
    return modeltrial.can_start(
        trial_ctx["now_minutes"](), queue_busy, temp,
        trial_ctx.get("temp_limit", 85.0), headroom=headroom,
        job_minutes=job_minutes)


def _run_modeltrial(req_path: Path, req: dict, out_dir: Path,
                    poster, trial_ctx) -> bool:
    """One model trial (see modeltrial.py). False means only
    "deferred — the starting gates are shut"; every other outcome
    reports to the work channel and closes the request."""
    import modeltrial
    if not trial_ctx or not trial_ctx.get("production_model"):
        poster.post("work", "実験",
                    "モデル試運転が失敗したよ: お家のモデル設定が読めなかった")
        (req_path.parent / f"{req_path.stem}.done").touch()
        return True
    production = trial_ctx["production_model"]
    if req["model"] == production:
        poster.post("work", "実験",
                    f"モデル試運転は受け付けなかったよ: {req['model']} は"
                    "現行モデルだよ。候補のモデルを指定してね。")
        (req_path.parent / f"{req_path.stem}.done").touch()
        return True
    ok, why = _gate(trial_ctx, modeltrial.HEADROOM_MINUTES)
    if not ok:
        print(f"modeltrial: deferred '{req['model']}' ({why})", flush=True)
        return False
    print(f"modeltrial: starting '{req['model']}'", flush=True)
    try:
        client = modeltrial.TrialClient(trial_ctx["ollama_base"])
        result = modeltrial.run_battery(
            req, client=client, production_model=production,
            fetch_image=lambda name: modeltrial.fetch_comfy_image(
                trial_ctx["comfy_base"], name),
            temp_c=trial_ctx.get("temp_c"),
            temp_limit=trial_ctx.get("temp_limit", 85.0),
            temp_detail=trial_ctx.get("temp_detail"))
        report = modeltrial.build_report(req, result, production)
        report_path = out_dir / "experiments" / f"{req_path.stem}-modeltrial.md"
        report_path.write_text(report, encoding="utf-8")
        summary = "\n".join(
            [f"モデル試運転の結果だよ: {req['model']}",
             f"確認したいこと: {req.get('note', '')}"]
            + [modeltrial.summary_line(t) for t in result["tests"]]
            + ([f"打ち切り: {result['abort']}"] if result["abort"] else []))
        poster.post("work", "実験", summary)
        # The report goes up before the long text: the file is the
        # complete record, and a later post failing must not be
        # able to strand it (2026-12-04: the first live trial's
        # 3,269-character long text hit Discord's 2,000-character
        # limit, the post 400'd, and the report never went up).
        poster.post("work", "実験", "全文レポートを付けたよ。",
                    file_path=report_path)
        long_test = next((t for t in result["tests"]
                          if t["test"] == "long" and t["status"] == "ok"),
                         None)
        if long_test:
            text = long_test["text"]
            chunks = [text[i:i + 1800]
                      for i in range(0, len(text), 1800)] or [""]
            for n, chunk in enumerate(chunks):
                head = (f"長文テストの全文だよ（{req['model']}）"
                        + (f"（{n + 1}/{len(chunks)}）"
                           if len(chunks) > 1 else "") + ":\n")
                try:
                    poster.post("work", "実験", head + chunk)
                except Exception as e:
                    print(f"modeltrial: long-text post failed: {e}",
                          flush=True)
                    poster.post("work", "実験",
                                "長文の全文投稿が途中で失敗したよ。"
                                "レポートファイルの方を見てね。")
                    break
        print(f"modeltrial: done '{req['model']}'", flush=True)
    except Exception as e:
        print(f"modeltrial: FAILED '{req['model']}': {e}", flush=True)
        poster.post("work", "実験", f"モデル試運転が失敗したよ: {e}")
    (req_path.parent / f"{req_path.stem}.done").touch()
    return True


def _run_shadow(req_path: Path, req: dict, out_dir: Path,
                poster, trial_ctx) -> bool:
    """One shadow comparison (see shadow.py): the candidate on
    the house's real material, against the production model.
    Same contract as _run_modeltrial — False is only "deferred"."""
    import modeltrial
    import shadow
    if not trial_ctx or not trial_ctx.get("production_model"):
        poster.post("work", "実験",
                    "影比べが失敗したよ: お家のモデル設定が読めなかった")
        (req_path.parent / f"{req_path.stem}.done").touch()
        return True
    production = trial_ctx["production_model"]
    if req["model"] == production:
        poster.post("work", "実験",
                    f"影比べは受け付けなかったよ: {req['model']} は"
                    "現行モデルだよ。候補のモデルを指定してね。")
        (req_path.parent / f"{req_path.stem}.done").touch()
        return True
    ok, why = _gate(trial_ctx, shadow.HEADROOM_MINUTES)
    if not ok:
        print(f"shadow: deferred '{req['model']}' ({why})", flush=True)
        return False
    print(f"shadow: starting '{req['model']}'", flush=True)
    try:
        client = modeltrial.TrialClient(trial_ctx["ollama_base"])
        result = shadow.run_shadow_battery(
            req, client=client, production_model=production,
            temp_c=trial_ctx.get("temp_c"),
            temp_limit=trial_ctx.get("temp_limit", 85.0),
            temp_detail=trial_ctx.get("temp_detail"))
        report = shadow.build_shadow_report(req, result, production)
        report_path = out_dir / "experiments" / f"{req_path.stem}-shadow.md"
        report_path.write_text(report, encoding="utf-8")
        summary = "\n".join(
            [f"影比べの結果だよ: {req['model']}",
             f"確認したいこと: {req.get('note', '')}"]
            + [shadow.config_summary(c) for c in result["configs"]]
            + ([f"打ち切り: {result['abort']}"] if result["abort"] else []))
        poster.post("work", "実験", summary)
        poster.post("work", "実験", "全文レポートを付けたよ。",
                    file_path=report_path)
        print(f"shadow: done '{req['model']}'", flush=True)
    except Exception as e:
        print(f"shadow: FAILED '{req['model']}': {e}", flush=True)
        poster.post("work", "実験", f"影比べが失敗したよ: {e}")
    (req_path.parent / f"{req_path.stem}.done").touch()
    return True


def _run_audio(req_path: Path, req: dict, out_dir: Path, video, poster) -> bool:
    """One audio experiment: does the mouth follow the prepared
    voice? B forces the audio latent, C replaces the track only;
    the final sound is the attached wav itself either way. Node
    availability is checked before anything queues, and a failure
    is reported to the work channel and closed — no silent retry."""
    from personas import by_id
    from video import build_video_prompt
    variant = req["variant"]
    print(f"experiment: starting audio {variant} '{req['note']}'", flush=True)
    out_video = out_dir / "experiments" / f"{req_path.stem}-audio{variant}.mp4"
    try:
        missing = video.missing_nodes(AUDIO_REQUIRED_NODES[variant])
        if missing:
            raise RuntimeError(
                "ComfyUIに必要なノードがないよ: " + ", ".join(missing))
        wav_path = out_dir / "experiments" / req["audio_file"]
        audio_name = video.upload_audio(
            wav_path, f"sweet-home-audio-exp-{req_path.stem}.wav")
        member = by_id(req["member"])
        prompt = build_video_prompt(member, "evening", speech=req["line"],
                                    duration=req["duration"])
        workflow = (Path(__file__).resolve().parent.parent / "workflows"
                    / AUDIO_WORKFLOWS[variant])
        video.generate_workflow_file(
            workflow, prompt, req.get("seed", 20261217), out_video,
            f"deformer_{req['member']}.png", req["duration"],
            audio=audio_name)
        sheet = extract_frame_sheet(out_video)
        poster.post(
            "work", "実験",
            f"音声実験の結果だよ（{variant}案）。\n"
            f"確認したいこと: {req['note']}\n台詞: {req['line']}",
            file_path=out_video)
        if sheet is not None:
            poster.post("work", "実験", "フレーム切り出し（1fps、左から1秒ごと）",
                        file_path=sheet)
        print(f"experiment: done audio {variant} '{req['note']}'", flush=True)
    except Exception as e:
        print(f"experiment: FAILED audio {variant} '{req['note']}': {e}",
              flush=True)
        poster.post("work", "実験",
                    f"音声実験（{variant}案）が失敗したよ: {e}")
    (req_path.parent / f"{req_path.stem}.done").touch()
    return True


def _run_pixel(req_path: Path, req: dict, out_dir: Path, video, poster) -> bool:
    """One pixel i2i render (spec v1). The tags and workflow come
    from pixel.py; a member with no tag block, or an anchor missing
    on the machine, fails here and is reported — never retried."""
    import pixel
    print(f"experiment: starting pixel '{req['note']}'", flush=True)
    out_png = out_dir / "experiments" / f"{req_path.stem}-pixel.png"
    prompt = ""
    try:
        member = req["member"]
        prompt = pixel.prompt_for(member, req.get("extra", ""))
        denoise = float(req.get("denoise", pixel.DEFAULT_DENOISE))
        workflow = pixel.build_workflow(
            f"deformer_{member}.png", prompt, denoise)
        video.generate_image(workflow, out_png)
        poster.post(
            "work", "実験",
            f"画像実験の結果だよ。\n確認したいこと: {req['note']}\n"
            f"対象: {member} / denoise: {denoise}\n"
            f"使ったタグ:\n{prompt}",
            file_path=out_png)
        print(f"experiment: pixel done '{req['note']}'", flush=True)
    except Exception as e:
        print(f"experiment: pixel FAILED '{req['note']}': {e}", flush=True)
        poster.post("work", "実験",
                    f"画像実験が失敗したよ: {e}\n使おうとしたタグ:\n{prompt}")
    (req_path.parent / f"{req_path.stem}.done").touch()
    return True


def _run_costume(req_path: Path, req: dict, out_dir: Path, video, poster) -> bool:
    """One costume-lane render (see costume.py). Same shape as the
    pixel runner: failure is reported and the request closes."""
    import costume
    print(f"experiment: starting costume '{req['note']}'", flush=True)
    out_png = out_dir / "experiments" / f"{req_path.stem}-costume.png"
    prompt = ""
    try:
        member = req["member"]
        prompt = costume.prompt_for(member, req["costume"])
        denoise = float(req.get("denoise", costume.DEFAULT_DENOISE))
        workflow = costume.build_workflow(
            costume.anchor_for(member), prompt, denoise)
        video.generate_image(workflow, out_png)
        poster.post(
            "work", "実験",
            f"衣装実験の結果だよ。\n確認したいこと: {req['note']}\n"
            f"対象: {member} / denoise: {denoise}\n"
            f"使ったタグ:\n{prompt}",
            file_path=out_png)
        print(f"experiment: costume done '{req['note']}'", flush=True)
    except Exception as e:
        print(f"experiment: costume FAILED '{req['note']}': {e}", flush=True)
        poster.post("work", "実験",
                    f"衣装実験が失敗したよ: {e}\n使おうとしたタグ:\n{prompt}")
    (req_path.parent / f"{req_path.stem}.done").touch()
    return True
