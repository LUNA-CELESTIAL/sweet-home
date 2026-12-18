"""Duty prompts directed by Luna (2026-12-09): parse, watch,
and the Day's two-layer duty (her prompt verbatim, else the
deterministic composition — the LLM never writes a greeting).

Checks:
- the work-channel format parses (and 「」 wrapping is stripped)
- a message without a line, or from a stranger, is not a prompt
- the watcher saves a prompt and posts a receipt
- a directed morning duty posts Luna's line verbatim and hands
  her staging to the video; an undirected one falls back to
  duty.compose with no LLM call and no diary fragment
- build_video_prompt honours per-field staging overrides
Run: python3 sim/simulate_dutyprompt.py  (stdlib only)
"""

import datetime
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import dutyprompt  # noqa: E402
from day import Day  # noqa: E402
from duty import compose, duty_member  # noqa: E402
from video import build_video_prompt  # noqa: E402

MSG = (
    "当番プロンプト：2026-12-10 朝\n"
    "台詞：「おはよう、ルナです。蕾に水をあげてきたよ。今日も静かに見守るね。」\n"
    "場面：By the window in the morning light, holding a small watering can, "
    "turning to the camera\n"
    "空気：bright cozy room, soft morning light through the window\n"
    "締め：Smiling softly and waving one hand warmly"
)


class NoLLM:
    def generate(self, *a, **k):
        raise AssertionError("duty must not call the LLM")


class RecPoster:
    def __init__(self):
        self.posts = []

    def post(self, channel, name, text, file_path=None):
        self.posts.append((channel, name, text, file_path))


class RecVideo:
    def __init__(self):
        self.calls = []

    def generate(self, member, slot, seed, out_path, **kwargs):
        self.calls.append((member["id"], slot, kwargs))
        return out_path


def main():
    # --- parse
    p = dutyprompt.parse_duty_prompt(MSG)
    assert p is not None and p["date"] == "2026-12-10" and p["slot"] == "morning"
    assert p["line"].startswith("おはよう、ルナです"), p["line"]
    assert "「" not in p["line"]
    assert "watering can" in p["scene"] and "morning light" in p["mood"]
    assert dutyprompt.parse_duty_prompt("当番プロンプト：2026-12-10 夜\n場面：x") is None
    assert dutyprompt.parse_duty_prompt("おはようございます") is None
    eve = dutyprompt.parse_duty_prompt("当番プロンプト：2026-12-10 夜\n台詞：こんばんは。")
    assert eve["slot"] == "evening" and eve["scene"] == ""
    print("parse: ok")

    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        # --- watcher: baseline, stranger ignored, prompt saved + receipt
        watcher = dutyprompt.DutyPromptWatcher(
            "token", "chan", out, out / "state.json", {"111"},
            fetch=lambda after: [])
        receipts = []
        watcher._post = receipts.append
        assert watcher.poll_once() is None  # baseline on empty channel
        inbox = [
            {"id": "2", "author": {"id": "999"},
             "content": "当番プロンプト：2026-12-10 朝\n台詞：他人の台詞"},
            {"id": "1", "author": {"id": "111"}, "content": MSG},
        ]
        watcher.fetch = lambda after: [m for m in inbox if m["id"] > (after or "0")]
        assert watcher.poll_once() == "prompt"
        saved = dutyprompt.load_prompt(out, "2026-12-10", "morning")
        assert saved is not None and saved["line"] == p["line"]
        assert dutyprompt.load_prompt(out, "2026-12-10", "evening") is None
        assert len(receipts) == 1 and receipts[0].startswith("当番受け取り"), receipts
        print("watcher: ok (saved, receipt posted, stranger ignored)")

        # --- Day, directed: Luna's line verbatim + her staging
        date = datetime.date(2026, 12, 10)
        weather = {"raw": "晴れ", "rainy": False, "pop": ""}
        poster, video = RecPoster(), RecVideo()
        day = Day(NoLLM(), poster, date, weather, None, [], out,
                  video=video,
                  duty_prompt_loader=lambda d, s: dutyprompt.load_prompt(out, d, s))
        day.morning()
        member = duty_member(date, "morning")
        assert poster.posts and poster.posts[0][2] == p["line"], poster.posts
        kw = video.calls[0][2]
        assert kw["speech"] == p["line"]
        assert kw["situation"]["scene"] == p["scene"]
        assert kw["situation"]["closing"] == p["closing"]
        print(f"directed duty ({member['name']}): line + staging handed over")

        # --- Day, undirected: deterministic fallback, no LLM, no seed
        poster2, video2 = RecPoster(), RecVideo()
        day2 = Day(NoLLM(), poster2, date, weather,
                   {"topic": "裏側の話題", "sourceMember": "ステラ",
                    "quote": "Pingの途中経過", "note": "Pingは途中まで"},
                   [], out, video=video2)
        day2.morning()
        day2.evening()
        expect_m = compose(member, "morning", "晴れ", None)
        eve_member = duty_member(date, "evening")
        expect_e = compose(eve_member, "evening", "", None)
        texts = [t for _, _, t, _ in poster2.posts]
        assert texts == [expect_m, expect_e], texts
        assert all("Ping" not in t for t in texts)
        assert all(kw["situation"] is None for _, _, kw in video2.calls)
        print("fallback duty: deterministic lines, no LLM, no diary fragment")

    # --- Voice duty (stage 1 Luna 2026-12-17, Nano added
    # 2026-12-18): a wav attached to the prompt renders the duty
    # with variant B; B failing falls to C; both failing falls
    # to the native path. Other members' wavs are ignored.
    import wave as _wave
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        wav_path = out / "duty-prompts" / "2026-12-18-morning.wav"
        wav_path.parent.mkdir(parents=True)
        with _wave.open(str(wav_path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 8000 * 8)
        dutyprompt.save_prompt(out, {
            "date": "2026-12-18", "slot": "morning",
            "line": "おはよう、ルナです。", "scene": "", "mood": "",
            "closing": "", "voice_file": "2026-12-18-morning.wav"})
        loaded = dutyprompt.load_prompt(out, "2026-12-18", "morning")
        assert loaded["voice_path"].endswith("2026-12-18-morning.wav")

        class VoiceVideo(RecVideo):
            def __init__(self, fail=()):
                super().__init__(); self.fail = fail; self.variants = []
            def generate_voice_duty(self, member, slot, seed, out_path,
                                    speech, situation, wav, variant,
                                    duration, speak):
                self.variants.append(variant)
                assert 10.0 <= duration <= 11.0 and speak == 8.0
                if variant in self.fail:
                    raise RuntimeError("boom")
                return out_path

        for fail, expect in [((), "B"), (("B",), "C"), (("B", "C"), None)]:
            poster3, video3 = RecPoster(), VoiceVideo(fail)
            day3 = Day(NoLLM(), poster3, datetime.date(2026, 12, 18),
                       weather, None, [], out, video=video3,
                       duty_prompt_loader=lambda d, s: dutyprompt.load_prompt(out, d, s))
            day3.morning()
            assert poster3.posts[0][2] == "おはよう、ルナです。"
            if expect:
                assert day3.result["voice_variant"]["morning"] == expect
                assert video3.calls == []  # native path untouched
            else:
                assert video3.variants == ["B", "C"]
                assert video3.calls  # native fallback ran
        print("voice duty: B -> C -> native ladder holds")

        # Nano's evening duty (2026-12-19) renders in her prepared
        # voice too; a wav for a member outside the whitelist
        # (Selene's 2026-12-18 evening) is ignored.
        for date_s, slot, line, expect_voice in [
                ("2026-12-19", "evening", "こんばんは、ナノだよ。", True),
                ("2026-12-18", "evening", "こんばんは、セレーネです。", False)]:
            wav_n = out / "duty-prompts" / f"{date_s}-{slot}.wav"
            with _wave.open(str(wav_n), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
                w.writeframes(b"\x00\x00" * 8000 * 8)
            dutyprompt.save_prompt(out, {
                "date": date_s, "slot": slot, "line": line,
                "scene": "", "mood": "", "closing": "",
                "voice_file": f"{date_s}-{slot}.wav"})
            poster4, video4 = RecPoster(), VoiceVideo()
            y, m, d = (int(x) for x in date_s.split("-"))
            day4 = Day(NoLLM(), poster4, datetime.date(y, m, d),
                       weather, None, [], out, video=video4,
                       duty_prompt_loader=lambda dd, s: dutyprompt.load_prompt(out, dd, s))
            day4.evening()
            assert poster4.posts[0][2] == line
            if expect_voice:
                assert day4.result["voice_variant"]["evening"] == "B"
                assert video4.calls == []
            else:
                assert video4.variants == [] and video4.calls
        print("voice duty: Nano in, non-whitelist wav ignored")

    # --- video prompt: per-field overrides stand on the table
    member = duty_member(datetime.date(2026, 12, 10), "morning")
    member = dict(member, look="chibi girl with light blue hair")
    vp = build_video_prompt(member, "morning", "おはよう、ルナです。", weather, 10,
                            {"scene": "By the window, holding a watering can",
                             "mood": "", "closing": ""})
    assert "watering can" in vp and "おはよう、ルナです" in vp
    assert "waving one hand warmly" in vp  # closing fell back to the table
    print("video prompt: overrides merge with the staging table")
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
