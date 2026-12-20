"""Generation layer for duty texts and diary prose (LLM-backed).

Same interfaces as the deterministic prototypes: duty.compose's job
and diary.build_diary's structure stay, only the sentences come from
the model now. Diary structure (sections/topics/seed) is still built
by diary.py — the model writes prose inside the structure, never the
structure itself.
"""

import datetime

from diary import block_of
from llm import PROSE_MAX_TOKENS, is_thinking_leak
from personas import by_id
from session import extract_line, is_broken_line

BLOCK_ORDER = ["朝のこと", "昼のこと", "午後のこと", "夕方のこと", "夜のこと"]


def _persona_block(p: dict) -> str:
    lines = [f"あなたは{p['name']}。やりたいこと: {p['want']}",
             f"あなたの関心の角度: {p['angle']}", f"しないこと: {p['avoid']}"]
    lines += [f"声の例 (言い回しの参考。そのまま使わない): {v}" for v in p["voice"]]
    return "\n".join(lines)


def duty_text(llm, member: dict, slot: str, weather: dict | None, seed: dict | None) -> str:
    if slot == "morning":
        w = weather or {"area": "", "raw": "晴れ", "rainy": False, "pop": ""}
        wline = f"今日の天気は{w['raw']}。"
        if w.get("pop"):
            wline += f"降水確率は最大{w['pop']}パーセント。"
        ask = (f"朝の当番の挨拶を、台詞ひとつ分、「」で囲んで書いてください。{wline}"
               f"「おはよう、{member['name']}です」のように、自分の名前で名乗ってください。"
               "今日への一言も入れてください。台詞は70文字以内を目安に、短めにしてください。")
        if w.get("rainy"):
            ask += ("雨の予報なので、出かける人へ傘を忘れずに、という一言も"
                    "自分の言葉で添えてください。")
        if seed:
            ask += (f"昨日の日記から、{seed['sourceMember']}の{seed['topic']}の話が"
                    f"途中で終わっていたことも、短く触れてください。")
    else:
        ask = ("夜の当番の挨拶を、台詞ひとつ分、「」で囲んで書いてください。"
               f"「こんばんは、{member['name']}です」のように、自分の名前で名乗ってください。"
               "一日へのねぎらいと、明日の朝への一言を入れてください。"
               "台詞は70文字以内を目安に、短めにしてください。"
               "自分に話しかける形にはしないでください。")
    prompt = _persona_block(member) + "\n\n" + ask + "\n説明や例示は書かないでください。出すのは台詞だけです。"
    text = extract_line(llm.generate(prompt, member["id"]))
    if is_broken_line(text):
        # Same guard as the living room: a symbol-only greeting is
        # not a greeting. One retry; duty is protected, so the retry
        # is used as-is rather than posting nothing at all.
        text = extract_line(llm.generate(prompt, member["id"]))
    return text


def _events_lines(evs: list[dict]) -> list[str]:
    lines = []
    for e in evs:
        line = f"- {e['member']}の「{e['topic']}」の話"
        if e.get("quote"):
            line += f"。本人の言葉: 「{e['quote']}」"
        lines.append(line)
    return lines


def _section_prompt(writer: dict, block: str, evs: list[dict]) -> str:
    lines = [_persona_block(writer), "", f"今日の日記の「{block}」の節を書いてください。"]
    lines.append("材料 (この時間帯の出来事):")
    lines += _events_lines(evs)
    lines.append(
        "書き手としての一人称で、2〜4文の短い散文にしてください。"
        "起きた順に、誰が何をしたか・何と言ったかを残してください。"
        "まとめや結論にしないでください。"
        "材料の引用は必要な時だけ、原文のまま使ってください。"
        "見出しや箇条書きは書かず、本文だけを出してください。")
    return "\n".join(lines)


def thread_summary(llm, writer: dict, yesterday_seed: dict | None,
                   events: list[dict], structure: dict) -> dict:
    """「いまの話」: where the living-room thread stands, in 3 lines —
    premise (what is being talked about and where it started),
    progress (what moved today), question (what is left open).
    The living conversation runs in the present progressive; this is
    the small signpost that keeps a glance from getting lost.
    Falls back to code assembly from the seeds when the model does
    not follow the format."""
    topics_line = "、".join(structure["topics"])
    origin = ""
    if yesterday_seed:
        origin = (f"昨日の種: {yesterday_seed['sourceMember']}の{yesterday_seed['topic']}の話。"
                  f"本人の言葉: 「{yesterday_seed['quote']}」")
    prompt = (
        _persona_block(writer)
        + "\n\nリビングで続いている話の「いまの話」を、書き手の一人称で3行にまとめてください。"
        + f"\n{origin}\n今日の話題: {topics_line}。"
        + "\n次の形式だけで答えてください:"
        + "\nPREMISE: (何の話が、どこから始まったか。1文)"
        + "\nPROGRESS: (今日どこまで進んだか。1文)"
        + "\nQUESTION: (まだ残っている問い。1文)")
    try:
        raw = llm.generate(prompt, writer["id"])
    except Exception:
        # A stalled model must not take the signpost down with it;
        # the code fallbacks below assemble all three lines.
        raw = ""
    out: dict[str, str] = {}
    for ln in raw.splitlines():
        for key, field in (("PREMISE:", "premise"), ("PROGRESS:", "progress"),
                           ("QUESTION:", "question")):
            if ln.startswith(key):
                out[field] = ln[len(key):].strip()
    if yesterday_seed:
        out.setdefault("premise",
                       f"{yesterday_seed['sourceMember']}の{yesterday_seed['topic']}の話。"
                       f"「{yesterday_seed['quote']}」から始まった。")
    # A seedless day (no diary seed was handed to today — a normal
    # state since the hand-on rule, 2026-11-28) still needs its
    # premise: a plain factual line from the day's own topics.
    out.setdefault("premise", f"{topics_line}の話が、今日のリビングから始まった。")
    out.setdefault("progress", f"今日は{topics_line}の話をした。")
    new_seed = structure.get("seed")
    if new_seed:
        out.setdefault("question", new_seed["note"])
    out.setdefault("question", "続きはまた明日。")
    return {"premise": out["premise"], "progress": out["progress"],
            "question": out["question"]}


def _record_paragraph(evs: list[dict]) -> str:
    """A diary section assembled from the record alone, in the
    same lines build_diary writes: who, what topic, their words.
    Plain, but true — the floor a degraded night stands on."""
    lines = []
    for e in evs:
        line = f"{e['member']}の「{e['topic']}」の話があった。"
        if e.get("quote"):
            line += f"「{e['quote']}」と言っていた。"
        lines.append(line)
    return "".join(lines)


def diary_prose(llm, writer: dict, date: datetime.date, events: list[dict],
                structure: dict, yesterday_seed: dict | None = None) -> tuple[dict, str]:
    """structure comes from diary.build_diary. Returns (site-ready meta, md).

    The diary must exist every night, so generation degrades in
    steps instead of vanishing: each part (a section, the closing,
    the title) falls back to code assembly from the day's record
    when its call fails, and the first failure trips a breaker —
    after one stall (2026-12-01: a single wedged call, retried
    inside the client, killed the whole diary and its seed), the
    rest of tonight is assembled without waiting on the model
    again. The seed never depends on generation: it is already in
    the structure, computed from the record."""
    llm_down = False

    def gen(prompt: str, gate: bool = True) -> str | None:
        # Pre-post gate (2026-12-20): a generation that hit the
        # cap or leaked its thinking is never posted. One short
        # retry; still broken means the record paragraph stands
        # in — a plain true floor, never a repeated broken post.
        nonlocal llm_down
        if llm_down:
            return None
        for attempt in range(2):
            try:
                text = llm.generate(
                    prompt if attempt == 0 else
                    prompt + "\n本文だけを、短く書いてください。"
                             "考えている過程は書かないでください。",
                    writer["id"],
                    max_tokens=PROSE_MAX_TOKENS if attempt == 0 else 1024)
            except Exception as e:
                print(f"diary: generation failed ({e!r}); tonight's diary "
                      "falls back to the record", flush=True)
                llm_down = True
                return None
            if getattr(llm, "last_hit_cap", False) or \
                    (gate and is_thinking_leak(text)):
                print("diary: generation refused by the pre-post gate "
                      f"(cap={getattr(llm, 'last_hit_cap', False)}, "
                      f"leak={is_thinking_leak(text)}); "
                      + ("retrying short" if attempt == 0
                         else "falling back to the record"), flush=True)
                continue
            return text
        return None

    by_block: dict[str, list[dict]] = {}
    for ev in events:
        by_block.setdefault(block_of(ev["minutes"]), []).append(ev)

    sections_md = []
    section_paras: dict[str, str] = {}
    for sec in structure["sections"]:
        block = sec["heading"]
        evs = by_block.get(block, [])
        raw = gen(_section_prompt(writer, block, evs))
        para = (raw or "").strip() or _record_paragraph(evs)
        section_paras[block] = para
        sections_md.append(f"## {block} — {sec['topic']}\n{para}")

    topics_line = "、".join(structure["topics"])
    # The closing and the title/excerpt used to be generated from
    # the topic NAMES alone — no events, no one's words — and came
    # out as abstract conclusions. They now get the same material
    # as the sections, and the closing is asked to stay with the
    # day's scenes rather than sum the day up.
    materials = "\n".join(_events_lines(events))
    if events:
        closing_prompt = (
            _persona_block(writer)
            + "\n\n今日の日記の締めを、書き手の一人称で2〜3文書いてください。"
            + "\n材料 (今日の出来事):\n" + materials
            + "\n結論や教訓にまとめないでください。今日の場面と、誰かの言葉から書いてください。"
            + "見出しは書かず、本文だけを出してください。")
        closing = (gen(closing_prompt) or "").strip() or \
            "今日のことは、今日の記録に残っている。"
    else:
        # A day with nothing recorded (the house was down): the
        # closing is a plain factual line from code, not a
        # generation. Asked to write "from a scene and someone's
        # words" with no material, the model invents both —
        # 2026-11-26's closing described a kitchen window and a
        # voice that never happened.
        closing = "今日は、家の中で記録された出来事はなかった。静かな一日だった。"
    sections_md.append(f"## 今日わかったこと\n{closing}")

    meta_prompt = (
        _persona_block(writer)
        + "\n\n今日の日記に題と、サイト用の短い紹介文をつけてください。"
        + f"\n今日の話題: {topics_line}。"
        + "\n材料 (今日の出来事):\n" + materials
        + "\n紹介文は、材料にある今日の出来事から書いてください。"
        + "\n次の形式だけで答えてください:\nTITLE: (題を1行)\nEXCERPT: (紹介文を2文まで)")
    meta_raw = gen(meta_prompt, gate=False) or ""
    title, excerpt = "", ""
    for ln in meta_raw.splitlines():
        if ln.startswith("TITLE:"):
            title = ln[6:].strip()
        elif ln.startswith("EXCERPT:"):
            excerpt = ln[8:].strip()
    if is_thinking_leak(title):
        title = ""
    if is_thinking_leak(excerpt):
        excerpt = ""
    if not title:
        title = "ある一日"
    if not excerpt:
        excerpt = closing[:80]

    class _Guarded:
        """thread_summary calls the client itself; route it through
        the same breaker so a down model is not waited on again."""

        def generate(self, prompt: str, speaker_id: str = "", **kwargs) -> str:
            r = gen(prompt, gate=False)
            if r is None:
                raise TimeoutError("model is down for tonight's diary")
            return r

    meta = {
        "date": date.isoformat(),
        "writer": writer["id"],
        "writerName": writer["name"],
        "title": title,
        "siteExcerpt": excerpt,
        "topics": structure["topics"],
        "sections": structure["sections"],
        "participants": structure["participants"],
        "seed": structure["seed"],
        "thread": thread_summary(_Guarded(), writer, yesterday_seed, events, structure),
    }
    md = f"# {date.isoformat()} の日記 — 書き手: {writer['name']}\n\n" + "\n\n".join(sections_md) + f"\n\n— {writer['name']}\n"
    return meta, md
