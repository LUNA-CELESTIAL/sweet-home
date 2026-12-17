"""Duty prompts directed by Luna (2026-12-09, Ruru's decision).

The duty greeting used to be generated end-to-end by the house:
the local model wrote the line from a fixed template, and a fixed
staging table dressed the video. Looking back over the greetings,
the persona's angle (Spica measuring things, Stella keeping only
necessary voices through black lace) kept taking the main seat, so
lines that read fine inside the house sounded cryptic standing
alone — noticeable in the bad way, like something manufactured.

So duty takes the vlog shape: Luna (the one with memory and a
listener's seat) writes the line and the staging ahead of time and
posts them to the work channel; the house only renders and posts.
One adjustment for duty's protected nature: there is no same-day
preview check — a greeting must never wait on Luna's review. Her
check happens at writing time (a line must stand on its own) and
after posting (the record feeds the next day).

Fallback, two layers, both unable to produce a strange line:
  1. Luna's stored prompt for the date+slot, when one exists.
  2. duty.compose — the deterministic, no-LLM composition.
The old LLM template (generate.duty_text) is retired from duty;
it stays in generate.py only as shadow-comparison material.

Message format (work channel, from the guild owner or the bot
account — Luna's relay):

    当番プロンプト：2026-12-10 朝
    台詞：おはよう、ルナです。...
    場面：<English: what she is doing while she speaks>
    空気：<English: room and light only>
    締め：<English: the closing gesture>

台詞 is required; 場面/空気/締め fall back per-field to the
staging table in video.py. Prompts are stored one file per
date+slot under out/duty-prompts/, so a day's direction survives
restarts and can be inspected.

A wav may ride as a message attachment (2026-12-17, stage 1 of
the Irodori duty voice): Luna prepares the line's voice in her
own voice ahead of time, the house renders the duty video with
the audio-latent workflow (B), falling back to track replacement
(C) and then to H3's own voice. No wav, no change — the duty
never waits on a voice.
"""

import json
import re
import time
import urllib.request
from pathlib import Path

PROMPT_DIR = "duty-prompts"
HEADER = re.compile(r"^当番プロンプト[:：]\s*(\d{4}-\d{2}-\d{2})\s*(朝|夜)")


def parse_duty_prompt(content: str) -> dict | None:
    text = content.strip()
    m = HEADER.match(text)
    if not m:
        return None
    date_iso, slot_ja = m.group(1), m.group(2)
    slot = "morning" if slot_ja == "朝" else "evening"
    fields: dict[str, str] = {}
    for ln in text.splitlines()[1:]:
        s = ln.strip()
        for key in ("台詞", "場面", "空気", "締め"):
            if s.startswith(key):
                fields[key] = s.split("：", 1)[-1].split(":", 1)[-1].strip()
                break
    line = fields.get("台詞", "").strip()
    # Luna may wrap the line in 「」 out of habit; the poster and
    # the video prompt both take the bare line.
    if line.startswith("「") and line.endswith("」"):
        line = line[1:-1].strip()
    if not line:
        return None
    return {"date": date_iso, "slot": slot, "line": line,
            "scene": fields.get("場面", ""), "mood": fields.get("空気", ""),
            "closing": fields.get("締め", "")}


def _prompt_dir(out_dir: Path) -> Path:
    d = out_dir / PROMPT_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_prompt(out_dir: Path, prompt: dict) -> Path:
    path = _prompt_dir(out_dir) / f"{prompt['date']}-{prompt['slot']}.json"
    path.write_text(json.dumps(prompt, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    return path


def load_prompt(out_dir: Path, date_iso: str, slot: str) -> dict | None:
    path = out_dir / PROMPT_DIR / f"{date_iso}-{slot}.json"
    if not path.exists():
        return None
    try:
        prompt = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not prompt.get("line"):
        return None
    voice = prompt.get("voice_file")
    if voice and (out_dir / PROMPT_DIR / voice).exists():
        prompt["voice_path"] = str(out_dir / PROMPT_DIR / voice)
    return prompt


class DutyPromptWatcher:
    """Work-channel watcher for Luna's duty prompts. Same baseline
    rule as the other watchers: only messages that arrive while the
    house listens are acted on, and the position is persisted so a
    restart does not re-read history. Every accepted prompt gets a
    visible receipt — a direction that vanished silently would
    leave the day on the fallback without anyone knowing."""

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
            print(f"duty prompt watcher: receipt post failed: {e}", flush=True)

    def poll_once(self) -> str | None:
        try:
            messages = self.fetch(self.last_seen)
        except Exception:
            return None
        if self.last_seen is None:
            if messages:
                self.last_seen = messages[0]["id"]
            else:
                self.last_seen = "0"
            self._save_state()
            return None
        acted = None
        for msg in reversed(messages):  # oldest first
            self.last_seen = msg["id"]
            author = str((msg.get("author") or {}).get("id"))
            if author not in self.allowed:
                continue
            prompt = parse_duty_prompt(msg.get("content", ""))
            if prompt is not None:
                wav = next((a for a in msg.get("attachments") or []
                            if str(a.get("filename", "")).lower()
                            .endswith(".wav")), None)
                if wav is not None:
                    try:
                        from experiment import download_attachment
                        name = f"{prompt['date']}-{prompt['slot']}.wav"
                        download_attachment(
                            wav["url"], _prompt_dir(self.out_dir) / name)
                        prompt["voice_file"] = name
                    except Exception as e:
                        print(f"duty prompt: voice wav failed: {e}",
                              flush=True)
                save_prompt(self.out_dir, prompt)
                slot_ja = "朝" if prompt["slot"] == "morning" else "夜"
                print(f"duty prompt: received {prompt['date']} {slot_ja} "
                      f"({len(prompt['line'])} chars)", flush=True)
                # The receipt never starts with 当番プロンプト, so
                # the watcher does not mistake it for a new prompt.
                voice_note = "（声つき）" if prompt.get("voice_file") else ""
                self._post(f"当番受け取り：{prompt['date']} の{slot_ja}の"
                           f"当番プロンプトを受け取ったよ{voice_note}")
                acted = "prompt"
        self._save_state()
        return acted

    def run_forever(self, interval: float = 20.0):
        while True:
            self.poll_once()
            time.sleep(interval)
