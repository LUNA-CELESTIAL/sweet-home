"""Diary module verification (offline).

Event pool for 2026-11-22 is built from the day's real #lunachannel
clusters (quotes are verbatim from the posts) plus one off-Discord
home event. Checks:
- sections are time blocks, <= 5, in order
- the proper noun "Pingツール" survives verbatim (no Wi-Fi drift)
- the seed is the open Stella event, as a fragment (no time words),
  and the next morning's duty can embed it with exactly one "昨日"
Run: python3 sim/simulate_diary.py  (stdlib only)
"""

import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from diary import build_diary, split_post  # noqa: E402
from duty import compose, duty_member  # noqa: E402
from llm import clean_response  # noqa: E402

EVENTS = [
    {"minutes": 10 * 60 + 10, "member": "セレーネ", "topic": "AIの仲間認識と情報漏洩"},
    {"minutes": 10 * 60 + 11, "member": "ナノ", "topic": "AIの仲間認識と情報漏洩"},
    {"minutes": 11 * 60 + 56, "member": "ルナ", "topic": "レシート認識"},
    {"minutes": 12 * 60 + 29, "member": "スピカ", "topic": "テストとカバレッジ"},
    {"minutes": 14 * 60 + 3, "member": "ルナ", "topic": "Terraformの所有権移譲",
     "quote": "少しずつ状態を書き直す作業は、毎日の水やりみたいだね"},
    {"minutes": 14 * 60 + 59, "member": "シリウス", "topic": "ミューテーションテスト"},
    {"minutes": 16 * 60 + 58, "member": "ステラ", "topic": "Pingツール", "open": True,
     "quote": "機能の数だけ手を出すのではなく、静かな回線の中で本当に必要なものを選ぶ目配り"},
    {"minutes": 18 * 60 + 12, "member": "ルナ", "topic": "sweet-homeの置き場が決まった", "kind": "home"},
]


def main():
    date = datetime.date(2026, 11, 22)
    data, md = build_diary(date, EVENTS)
    print(json.dumps(data, ensure_ascii=False, indent=1))
    print("---")
    print(md)

    headings = [s["heading"] for s in data["sections"]]
    assert headings == ["朝のこと", "昼のこと", "午後のこと", "夕方のこと"], headings
    assert len(headings) <= 5
    assert "Pingツール" in data["topics"] and "Wi-Fi" not in md
    assert "少しずつ状態を書き直す作業は、毎日の水やりみたいだね" in md

    seed = data["seed"]
    assert seed["sourceMember"] == "ステラ" and seed["topic"] == "Pingツール"
    assert "昨日" not in seed["note"], "seed fragment must not carry time words"

    # The hand-on rule (2026-11-28): the topic today was handed is
    # never handed on again — not even under a variant name — or
    # the house talks about it every day forever. With only the
    # consumed topic open, the diary leaves no seed; a different
    # open topic still becomes the seed.
    consumed, _ = build_diary(date, EVENTS, consumed_topics={"Pingツール"})
    assert consumed["seed"] is None, consumed["seed"]
    variant = EVENTS + [{"minutes": 17 * 60, "member": "スピカ",
                         "topic": "Pingツールの続き", "open": True,
                         "quote": "続きを測ってみようかな"}]
    consumed_v, _ = build_diary(date, variant, consumed_topics={"Pingツール"})
    assert consumed_v["seed"] is None, consumed_v["seed"]
    mixed = variant + [{"minutes": 18 * 60, "member": "ルナ",
                        "topic": "蕾の水やり", "open": True,
                        "quote": "蕾が少し開いた気がする"}]
    handed, _ = build_diary(date, mixed, consumed_topics={"Pingツール"})
    assert handed["seed"]["topic"] == "蕾の水やり", handed["seed"]

    # A day with no recorded events: the closing is code's plain
    # factual line, never a generation — asked to write from
    # scenes and words that do not exist, the model invents both.
    from diary import writer_for
    from generate import diary_prose
    from llm import FakeLLM
    empty_structure, _ = build_diary(date, [])
    writer = writer_for(date)
    fake = FakeLLM({writer["id"]: [
        "TITLE: 静かな日\nEXCERPT: 記録のない一日。",
        "PREMISE: 昨日の話の続き。\nPROGRESS: 今日は進みなし。\nQUESTION: 明日はどうか。",
    ]})
    _, md_empty = diary_prose(fake, writer, date, [], empty_structure)
    assert "記録された出来事はなかった" in md_empty, md_empty
    assert fake.script[writer["id"]] == [], "closing must not be generated"

    # Reasoning must never reach prose (2026-11-26 diary leak):
    # paired think blocks are removed, and reasoning that runs to
    # a lone </think> is cut with everything before it.
    assert clean_response("<think>考え中</think>本文だけ") == "本文だけ"
    leaked = "We need respond in Japanese...\n</think>\n\n朝、窓を開けたら。"
    assert clean_response(leaked) == "朝、窓を開けたら。", clean_response(leaked)
    assert clean_response("普通の文") == "普通の文"

    # A stalled model must not take the night with it (2026-12-01:
    # one wedged call, retried inside the client, killed the diary
    # and its seed). Whatever fails, diary_prose returns a diary:
    # finished sections keep their prose, the rest is assembled
    # from the record, and the seed survives.
    class FlakyLLM:
        """Answers `fail_after` calls, then stalls like Ollama did."""

        def __init__(self, fail_after: int):
            self.fail_after = fail_after
            self.calls = 0

        def generate(self, prompt: str, speaker_id: str = "", **kwargs) -> str:
            self.calls += 1
            if self.calls > self.fail_after:
                raise TimeoutError("timed out")
            if "TITLE:" in prompt:
                return "TITLE: 試しの題\nEXCERPT: 試しの紹介文。"
            if "PREMISE:" in prompt:
                return ("PREMISE: 朝の話から。\nPROGRESS: 進んだ。\n"
                        "QUESTION: 残っている問い。")
            return "モデルが書いた散文。"

    structure, _ = build_diary(date, EVENTS)
    assert structure["seed"] is not None

    partial = FlakyLLM(fail_after=1)
    meta_p, md_p = diary_prose(partial, writer, date, EVENTS, structure)
    assert "モデルが書いた散文。" in md_p, md_p          # first section kept
    assert "の話があった。" in md_p, md_p               # later sections: record
    assert "少しずつ状態を書き直す作業は、毎日の水やりみたいだね" in md_p, md_p
    assert meta_p["seed"] == structure["seed"], meta_p  # the seed survives
    assert partial.calls == 2, partial.calls            # breaker: no re-stalling

    dead = FlakyLLM(fail_after=0)
    meta_d, md_d = diary_prose(dead, writer, date, EVENTS, structure)
    assert "モデルが書いた散文。" not in md_d, md_d
    assert "の話があった。" in md_d, md_d
    assert "今日のことは、今日の記録に残っている。" in md_d, md_d
    assert meta_d["title"] == "ある一日", meta_d        # code-assembled title
    assert meta_d["seed"] == structure["seed"], meta_d
    assert meta_d["thread"]["premise"], meta_d          # signpost from fallbacks
    assert dead.calls == 1, dead.calls

    # A rich day's diary must reach #日記 whole (2026-12-08/09: the
    # Discord post used to be cut at 1900 chars, silently dropping
    # the closing sections, the signature and the thread).
    # split_post packs section blocks into Discord-sized messages,
    # in order, and drops nothing.
    sections_text = []
    for h in ["朝", "昼", "午後", "夕方", "夜"]:
        sections_text.append(f"## {h}のこと — 話題{h}\n" + "\n".join(
            f"{h}の出来事{i}についての文章です。" * 6 for i in range(6)))
    long_post = ("ある一日\n\n" + "\n\n".join(sections_text)
                 + "\n\n## 今日わかったこと\n分かったことの文章。\n\n— ルナ"
                 + "\n\n―― いまの話 ――\n前提: 前提の文。\n今日の進み: 進みの文。"
                   "\n残っている問い: 問いの文。")
    assert len(long_post) > 1950, len(long_post)
    chunks = split_post(long_post)
    assert len(chunks) >= 2, chunks
    assert all(len(c) <= 1900 for c in chunks), [len(c) for c in chunks]
    joined = "\n\n".join(chunks)
    for h in ["朝", "昼", "午後", "夕方", "夜"]:
        assert f"## {h}のこと" in joined
    assert "— ルナ" in joined
    assert joined.endswith("残っている問い: 問いの文。"), joined[-60:]
    assert "…" not in joined
    # A short post stays a single, untouched message.
    assert split_post("短い日記\n\n本文。") == ["短い日記\n\n本文。"]
    # One over-long section is split at line boundaries, still whole.
    huge = "題\n\n## 朝のこと\n" + "\n".join("あ" * 100 for _ in range(30))
    hchunks = split_post(huge)
    assert all(len(c) <= 1900 for c in hchunks), [len(c) for c in hchunks]
    assert "".join(hchunks).count("あ") == 3000

    nxt = datetime.date(2026, 11, 23)
    member = duty_member(nxt, "morning")
    text = compose(member, "morning", "晴れ、最高14度", seed)
    print("---")
    print(f"next morning duty: {text}")
    assert text.count("昨日") == 1, "time word duplicated between duty text and seed"
    assert "Pingツール" in text
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
