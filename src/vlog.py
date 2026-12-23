"""#vlog, the reversed design (docs/VLOG_DESIGN.md).

Luna (the one with memory) directs: she sends a finished request —
title / intent / reference image / prompt — to the work channel.
The house only renders. Two stages:

  1. preview: in a free gap, the video is generated and posted to
     the WORK channel with its frame sheet. Nothing reaches #vlog.
  2. screening: Luna checks identity and content, and writes a
     上映メモ (what is actually on screen) in the work channel.
     The house then posts the video to #vlog. No sister comments
     follow the screening (2026-12-20, るる決定): a fixed round of
     impressions cast the sisters as judges and fragmented the
     exchange into comment-and-done.

A screened vlog joins the day's cycle like a share: it is recorded
in the day's shares (so the living room may take it up) and an
event is returned for the diary pool.
"""

import json
import re
import time
import urllib.request
from pathlib import Path

import cycle
import edit as edit_mod
from experiment import extract_frame_sheet, extract_last_frame

DEFAULT_IMAGE = "deformer_luna.png"
REQ_DIR = "vlog-requests"


def parse_vlog_request(content: str) -> dict | None:
    text = content.strip()
    if not (text.startswith("vlog：") or text.startswith("vlog:")):
        return None
    lines = text.splitlines()
    title = re.sub(r"^vlog[:：]", "", lines[0]).strip()
    intent, image, duration = "", DEFAULT_IMAGE, 5.0
    theme, highlight = "", ""
    chain = ""
    prompt_lines: list[str] = []
    in_prompt = False
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("継続"):
            chain = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
        if s.startswith("テーマ"):
            theme = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
        if s.startswith("見どころ"):
            highlight = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
        if s.startswith("意図"):
            intent = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            continue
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
    if not title or not prompt:
        return None
    return {"title": title, "intent": intent, "theme": theme,
            "highlight": highlight, "image": image,
            "duration": duration, "prompt": prompt, "state": "pending",
            "chain_from": chain}


def parse_memo(content: str) -> str | None:
    text = content.strip()
    if not text.startswith("上映メモ"):
        return None
    head, _, rest = text.partition("\n")
    head = re.sub(r"^上映メモ[:：]?", "", head).strip()
    memo = (head + "\n" + rest).strip() if rest else head
    return memo or None


def split_memo_edit(memo: str) -> tuple[str, str | None, str | None]:
    """Split the 編集： and ナレーション： lines out of a screening
    memo. The memo body (what the diary cycle reads) never carries
    either instruction; both are stored separately. Narration is
    「ナレーション：<名前>「<台詞>」」 — the house generates that
    member's Irodori voice and lays it over the screened cut
    (るる, 2026-12-22: a speaking scene should use her real voice)."""
    body_lines: list[str] = []
    edit_text: str | None = None
    narration: str | None = None
    bgm: str | None = None
    for ln in memo.splitlines():
        s = ln.strip()
        if s.startswith("編集：") or s.startswith("編集:"):
            edit_text = s[len("編集"):].lstrip("：:").strip()
            continue
        if s.startswith("ナレーション：") or s.startswith("ナレーション:"):
            narration = s[len("ナレーション"):].lstrip("：:").strip()
            continue
        if s.startswith("BGM：") or s.startswith("BGM:"):
            bgm = s[len("BGM"):].lstrip("：:").strip()
            continue
        body_lines.append(ln)
    return "\n".join(body_lines).strip(), edit_text, narration, bgm


def parse_reject(content: str) -> str | None:
    """「vlog却下：<理由>」 — Luna (the director) closes a take
    without screening it. Returns the reason, or None."""
    text = content.strip()
    if not text.startswith("vlog却下"):
        return None
    head, _, rest = text.partition("\n")
    reason = re.sub(r"^vlog却下[:：]?", "", head).strip()
    reason = (reason + "\n" + rest).strip() if rest else reason
    return reason or "理由の記入なし"


def _req_dir(out_dir: Path) -> Path:
    d = out_dir / REQ_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, req: dict) -> None:
    path.write_text(json.dumps(req, ensure_ascii=False, indent=1), encoding="utf-8")


def requests_by_state(out_dir: Path, state: str) -> list[tuple[Path, dict]]:
    out: list[tuple[Path, dict]] = []
    for p in sorted(_req_dir(out_dir).glob("*.json")):
        req = _load(p)
        if req.get("state") == state:
            out.append((p, req))
    return out


class VlogWatcher:
    """Work-channel watcher for vlog requests and screening memos.
    Same baseline rule as the other watchers: only messages that
    arrive while the house listens are acted on. A memo attaches
    to the single previewed request, or — when several takes are
    waiting — to the one its title line names."""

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
        """A short acknowledgement back into the work channel
        (same shape as the experiment watcher's). Every screening
        memo gets a visible outcome — received, or no address —
        because a memo that vanished silently wedged the whole
        screening line for a day (2026-11-30/12-01). The texts
        never start with 「上映メモ」, so the watcher does not
        mistake its own receipts for new memos."""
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
            print(f"vlog watcher: receipt post failed: {e}", flush=True)

    def poll_once(self) -> str | None:
        try:
            messages = self.fetch(self.last_seen)
        except Exception as e:
            print(f"vlog watcher: fetch failed: {e!r}", flush=True)
            return None
        if self.last_seen is None:
            if messages:
                self.last_seen = messages[0]["id"]
            else:
                # Empty channel: sentinel baseline "nothing yet",
                # so the first real post is processed, not
                # swallowed as a baseline (see experiment.py).
                self.last_seen = "0"
            self._save_state()
            return None
        acted = None
        for msg in reversed(messages):  # oldest first
            self.last_seen = msg["id"]
            author = str((msg.get("author") or {}).get("id"))
            if author not in self.allowed:
                continue
            content = msg.get("content", "")
            req = parse_vlog_request(content)
            if req is not None:
                req["id"] = msg["id"]
                _save(_req_dir(self.out_dir) / f"{msg['id']}.json", req)
                print(f"vlog: request received '{req['title']}' "
                      f"(image={req['image']}, {req['duration']}s)", flush=True)
                acted = "request"
                continue
            reason = parse_reject(content)
            if reason is not None:
                # Close the OLDEST in-flight take (pending or
                # previewed) without screening it, so it can never
                # take a memo or reach #vlog. Oldest, not "the only
                # one": a retake's preview can already be waiting
                # while the failed take is still open (2026-11-25,
                # takes 1 and 2 of 蕾のそばで) — the one being
                # rejected is always the earlier take.
                inflight = sorted(
                    requests_by_state(self.out_dir, "previewed")
                    + requests_by_state(self.out_dir, "pending"),
                    key=lambda t: t[0].name)
                if inflight:
                    path, req = inflight[0]
                    req["state"] = "rejected"
                    req["reject_reason"] = reason
                    _save(path, req)
                    print(f"vlog: take rejected '{req['title']}': {reason}",
                          flush=True)
                    acted = "reject"
                continue
            memo = parse_memo(content)
            if memo:
                memo_title = memo.splitlines()[0].strip()
                previewed = requests_by_state(self.out_dir, "previewed")
                target = None
                if len(previewed) == 1:
                    target = previewed[0]
                elif previewed:
                    # Several takes can wait at once when requests
                    # are posted in parallel; the memo's first line
                    # names its take (「上映メモ：駆け寄る」 for
                    # 『動きの試着 その5『駆け寄る』』), so match by
                    # that name. The exactly-one rule alone wedged
                    # the whole screening line on 2026-11-30/12-01:
                    # five previews waited and no memo could attach.
                    named = [pr for pr in previewed
                             if memo_title
                             and memo_title in pr[1].get("title", "")]
                    if len(named) == 1:
                        target = named[0]
                if target is not None:
                    path, req = target
                    body, edit_text, narration, bgm = split_memo_edit(memo)
                    req["memo"] = body
                    req["edit"] = edit_text
                    req["narration"] = narration
                    req["bgm"] = bgm
                    req["state"] = "memo_ready"
                    _save(path, req)
                    print(f"vlog: screening memo received for "
                          f"'{req['title']}'"
                          + (f" (edit: {edit_text})" if edit_text else ""),
                          flush=True)
                    acted = "memo"
                    self._post(f"メモ受け取り：{req['title']}"
                               " の上映メモを受け取ったよ")
                else:
                    # Never silent: a memo that addresses no waiting
                    # take is said out loud in the work channel,
                    # with the waiting titles so the director can
                    # see what the memo should have named.
                    waiting = "、".join(
                        r.get("title", "") for _, r in previewed) or "なし"
                    print(f"vlog: screening memo matched no waiting "
                          f"take: '{memo_title}'", flush=True)
                    self._post(f"宛先なしの上映メモがあったよ：{memo_title}\n"
                               f"（プレビュー待ち：{waiting}）")
        if messages:
            self._save_state()
        return acted

    def run_forever(self, interval_seconds: int = 60):
        while True:
            try:
                self.poll_once()
            except Exception as e:
                # A watcher thread must never die silently
                # (2026-12-22: both watchers stopped at 19:49
                # the night before and requests piled up unseen).
                print(f"watcher poll failed (src/vlog.py): {e!r}", flush=True)
            time.sleep(interval_seconds)


def _resolve_chain(out_dir: Path, chain_from: str) -> Path:
    """Find the source take's request file for a 継続 (continuation)
    request: by request id (the file stem), or by title substring.
    Raises ValueError when nothing matches — a continuation that
    silently started from the plain anchor would fake the result,
    so a missing source must fail the take, loudly."""
    req_dir = _req_dir(out_dir)
    direct = req_dir / f"{chain_from}.json"
    if direct.exists():
        return direct
    for p in sorted(req_dir.glob("*.json")):
        try:
            if chain_from and chain_from in (_load(p).get("title") or ""):
                return p
        except Exception:
            continue
    raise ValueError(f"継続元のテイクが見つからない: {chain_from}")


def run_stage1(out_dir: Path, video, poster) -> bool:
    """Generate the oldest pending request and preview it in the
    work channel. Failure closes the request and reaches only the
    work channel — #vlog stays clean."""
    pending = requests_by_state(out_dir, "pending")
    if not pending or video is None:
        return False
    path, req = pending[0]
    print(f"vlog: stage 1 (render) starting '{req['title']}'", flush=True)
    out_video = _req_dir(out_dir) / f"{path.stem}.mp4"
    try:
        image = req["image"]
        if req.get("chain_from"):
            src_path = _resolve_chain(out_dir, req["chain_from"])
            src_video = _req_dir(out_dir) / f"{src_path.stem}.mp4"
            if not src_video.exists():
                raise ValueError(f"継続元の動画が無い: {src_video.name}")
            frame = extract_last_frame(src_video)
            if frame is None:
                raise ValueError("継続元の最終フレームを切り出せなかった")
            image = video.upload_image(frame, f"chain_{path.stem}.png")
            print(f"vlog: chaining '{req['title']}' from take "
                  f"{src_path.stem} (image={image})", flush=True)
        video.generate_raw(req["prompt"], abs(hash(path.stem)) % 100_000,
                           out_video, image, req["duration"])
        sheet = extract_frame_sheet(out_video)
        poster.post(
            "work", "vlog",
            f"vlogのプレビューだよ。\nタイトル: {req['title']}\n意図: {req['intent']}\n"
            f"使ったプロンプト:\n{req['prompt']}\n"
            "確認できたら「上映メモ：〜」で実際に映っていることを教えてね。",
            file_path=out_video)
        if sheet is not None:
            poster.post("work", "vlog", "フレーム切り出し（1fps、左から1秒ごと）",
                        file_path=sheet)
        req["state"] = "previewed"
        print(f"vlog: stage 1 done '{req['title']}' — preview posted, "
              "waiting for the screening memo", flush=True)
    except Exception as e:
        print(f"vlog: stage 1 FAILED '{req['title']}': {e}", flush=True)
        poster.post("work", "vlog",
                    f"vlogの生成が失敗したよ: {e}\nタイトル: {req['title']}")
        req["state"] = "failed"
    _save(path, req)
    return True


def _apply_narration(out_dir: Path, path: Path, req: dict) -> None:
    """Generate the narration line in the named member's Irodori
    voice and replace the cut's audio with it. Failure keeps the
    original audio and is logged — narration never blocks a
    screening."""
    import subprocess
    import voicesupply
    from personas import PERSONAS
    m = re.match(r"(.+?)「(.+)」", req["narration"])
    if not m:
        print(f"vlog: narration unparsable: {req['narration']!r}",
              flush=True)
        return
    by_name = {p["name"]: p["id"] for p in PERSONAS}
    member = by_name.get(m.group(1).strip(), m.group(1).strip())
    wav = _req_dir(out_dir) / f"{path.stem}-narration.wav"
    if voicesupply.generate_voice(member, m.group(2), wav) is None:
        print(f"vlog: narration voice failed ({member})", flush=True)
        return
    src = _req_dir(out_dir) / req["edited_file"]
    out_video = _req_dir(out_dir) / f"{path.stem}-narrated.mp4"
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", str(src), "-i", str(wav),
         "-map", "0:v", "-map", "1:a", "-c:v", "copy",
         "-af", "apad", "-shortest", str(out_video)],
        capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        print(f"vlog: narration mux failed: {r.stderr[-300:]}",
              flush=True)
        return
    req["edited_file"] = out_video.name
    req["narration_member"] = member
    print(f"vlog: narration laid ({member}): {m.group(2)}", flush=True)


BGM_OPT_OUT = {"なし", "無し", "none", "off"}


def bgm_pattern_for(req: dict) -> str | None:
    """The BGM pattern for a screened cut. House BGM is the
    standard sound from 2026-12-23 (るる: the model's small
    environmental sounds may go; the house's own music comes
    in). The memo's 「BGM：<pattern>」 still chooses, and
    「BGM：なし」 keeps the model's track for a scene whose
    own sound is the subject. With no line, the scene's time
    of day in its title/theme decides."""
    explicit = (req.get("bgm") or "").strip()
    if explicit:
        return None if explicit.lower() in BGM_OPT_OUT else explicit
    text = " ".join(str(req.get(k) or "")
                    for k in ("title", "theme", "intent"))
    if any(w in text for w in ("慌ただしい", "急いで", "駆け足")):
        return "慌ただしい"
    if any(w in text for w in ("夜", "夕方", "夕暮れ", "月明かり")):
        return "夜"
    if "朝" in text:
        return "朝"
    if any(w in text for w in ("楽しい", "はしゃぐ", "跳ね")):
        return "楽しい"
    return "昼"


def _apply_bgm(out_dir: Path, path: Path, req: dict) -> None:
    """Lay the house BGM pattern under the cut, replacing the
    video model's audio. With narration, the voice sidechains
    the music down while speaking (trial values 2026-12-22).
    Failure keeps the current audio; BGM never blocks screening."""
    import bgm as bgm_mod
    src = _req_dir(out_dir) / req["edited_file"]
    out_video = _req_dir(out_dir) / f"{path.stem}-bgm.mp4"
    narr = _req_dir(out_dir) / f"{path.stem}-narration.wav"
    voice = narr if (req.get("narration_member")
                     and narr.exists()) else None
    if bgm_mod.lay_under_video(src, req["bgm"], out_video,
                               _req_dir(out_dir) / "bgm",
                               voice_wav=voice):
        req["edited_file"] = out_video.name


def run_edit(out_dir: Path, poster) -> bool:
    """Apply the memo's edit instruction to the oldest memo-ready
    take. Passthrough when there is no instruction. Failure closes
    the request as failed and reaches only the work channel — an
    unedited cut is never screened silently in its place."""
    ready = requests_by_state(out_dir, "memo_ready")
    if not ready:
        return False
    path, req = ready[0]
    print(f"vlog: edit starting '{req['title']}' "
          f"(edit: {req.get('edit') or 'そのまま'})", flush=True)
    src = _req_dir(out_dir) / f"{path.stem}.mp4"
    try:
        spec = edit_mod.parse_edit_spec(req.get("edit"))
        if edit_mod.is_passthrough(spec):
            req["edited_file"] = src.name
        else:
            out_video = _req_dir(out_dir) / f"{path.stem}-edited.mp4"
            edit_mod.apply_edit(src, spec, out_video)
            req["edited_file"] = out_video.name
            if spec["cover"] is not None:
                cover = _req_dir(out_dir) / f"{path.stem}-cover.png"
                edit_mod.extract_cover(out_video, spec["cover"], cover)
                req["cover_file"] = cover.name
        req["edit_spec"] = spec
        if req.get("narration"):
            _apply_narration(out_dir, path, req)
        pattern = bgm_pattern_for(req)
        if pattern:
            req["bgm"] = pattern
            _apply_bgm(out_dir, path, req)
        req["state"] = "edited"
        print(f"vlog: edit done '{req['title']}' -> {req['edited_file']}",
              flush=True)
    except Exception as e:
        print(f"vlog: edit FAILED '{req['title']}': {e}", flush=True)
        poster.post("work", "vlog",
                    f"vlogの編集が失敗したよ: {e}\nタイトル: {req['title']}")
        req["state"] = "failed"
    _save(path, req)
    return True



def run_stage2(out_dir: Path, poster, date, event_minutes: int) -> dict | None:
    """Post the oldest edited vlog to #vlog and join the day's
    cycle. No sister comments follow (2026-12-20). The
    presentation is the title plus the audience-facing テーマ /
    見どころ; the 意図 stays the director's private note, never
    part of the screening post. Returns the diary-pool event, or
    None when nothing was ready."""
    ready = requests_by_state(out_dir, "edited")
    if not ready:
        return None
    path, req = ready[0]
    print(f"vlog: stage 2 (screening) starting '{req['title']}'", flush=True)
    out_video = _req_dir(out_dir) / req.get("edited_file", f"{path.stem}.mp4")
    if req.get("cover_file"):
        poster.post("vlog", "ルナ", f"表紙：{req['title']}",
                    file_path=_req_dir(out_dir) / req["cover_file"])
    lines = [req["title"]]
    if req.get("theme"):
        lines.append(f"テーマ：{req['theme']}")
    if req.get("highlight"):
        lines.append(f"見どころ：{req['highlight']}")
    poster.post("vlog", "ルナ", "\n".join(lines), file_path=out_video)
    req["state"] = "screened"
    _save(path, req)
    print(f"vlog: stage 2 done '{req['title']}' — screened in #vlog",
          flush=True)
    cycle.append_share(out_dir, date.isoformat(), {
        "id": f"vlog-{path.stem}", "member": "ルナ", "text": req["memo"],
        "url": "", "topic": req["title"], "minutes": event_minutes,
        "theme": req.get("theme", ""), "highlight": req.get("highlight", "")})
    # The event's quote is read everywhere as the member's own
    # words (本人の言葉): the screening's member is Luna, so the
    # quote is her memo's comment.
    memo_lines = [ln for ln in req["memo"].splitlines() if ln.strip()]
    quote = ("\n".join(memo_lines[1:]).strip() if len(memo_lines) > 1
             else req["memo"])
    return {"minutes": event_minutes, "member": "ルナ",
            "topic": req["title"], "quote": quote, "open": True}


STUCK_STATES = ("pending", "previewed", "memo_ready", "edited")
STUCK_AFTER_SECONDS = 6 * 3600
ALERT_EVERY_SECONDS = 12 * 3600


def run_stagnation_check(out_dir: Path, poster, now_epoch: float | None = None) -> bool:
    """Say out loud when a take sits in one state too long.

    The screening line wedged for a day on 2026-11-30/12-01 while
    the only trace was a startup log line nobody reads. A take's
    state file is rewritten at every transition, so its mtime is
    how long it has been sitting where it is. Stuck takes are
    named together in one work-channel post, at most once per
    12h per take. Returns True when a post was made."""
    now = time.time() if now_epoch is None else now_epoch
    alerts_path = out_dir / "vlog-alerts.json"
    try:
        alerts = json.loads(alerts_path.read_text(encoding="utf-8"))
    except Exception:
        alerts = {}
    stuck = []
    for state in STUCK_STATES:
        for path, req in requests_by_state(out_dir, state):
            age = now - path.stat().st_mtime
            if age < STUCK_AFTER_SECONDS:
                continue
            key = req.get("id") or path.stem
            if now - float(alerts.get(key, 0)) < ALERT_EVERY_SECONDS:
                continue
            alerts[key] = now
            stuck.append(f"{req.get('title', path.stem)}"
                         f"（{state}のまま{int(age // 3600)}時間）")
    if not stuck:
        return False
    try:
        alerts_path.write_text(
            json.dumps(alerts, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    poster.post("work", "ルナ",
                "vlogで止まってるテイクがあるよ：\n" + "\n".join(stuck))
    print(f"vlog: stagnation alert posted ({len(stuck)} stuck)",
          flush=True)
    return True
