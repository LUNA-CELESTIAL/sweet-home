"""Each sister's thread (糸): her own small state that binds
today to yesterday (decision 2026-12-21).

Solo is where she advances her thread a little and receives
the result back into it. Mochiyori is where the thread touches
everyone. Pair is where two threads move each other. The
thread file is the continuity: question, next check, last
result, and whether she is continuing or setting it down.
"""

import datetime
import json
from pathlib import Path

from llm import MOOD_MAX_TOKENS
from personas import PERSONAS
from session import extract_line, is_broken_line

SLOT_MINUTES = 14 * 60 + 30
_QUIET_MARKS = ("静か", "休み", "そっと", "パス", "今日は置く")


def solo_member_for(date: datetime.date) -> dict:
    return PERSONAS[date.toordinal() % len(PERSONAS)]


def _path(out_dir: Path, member_id: str) -> Path:
    return out_dir / "threads" / f"{member_id}.json"


def load_thread(out_dir: Path, member: dict) -> dict:
    try:
        data = json.loads(_path(out_dir, member["id"])
                          .read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("question"):
            return data
    except Exception:
        pass
    return {"member": member["id"], "question": member["angle"],
            "next": "小さく確かめる", "last": "", "state": "continuing",
            "updated": ""}


def save_thread(out_dir: Path, thread: dict) -> None:
    p = _path(out_dir, thread["member"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(thread, ensure_ascii=False, indent=1),
                 encoding="utf-8")


def _persona_lines(member: dict) -> list[str]:
    lines = [f"あなたは{member['name']}。やりたいこと: {member['want']}",
             f"あなたの関心の角度: {member['angle']}",
             f"しないこと: {member['avoid']}"]
    lines += [f"声の例 (言い回しの参考。そのまま使わない): {v}"
              for v in member["voice"]]
    return lines


def ask_pass(llm, member: dict, thread: dict) -> str | None:
    lines = _persona_lines(member) + [
        "",
        f"あなたの今の糸: {thread['question']}。"
        f"次に確かめたいこと: {thread['next']}。",
        "今日は一人の時間があります。糸を小さく進めたい日なら、"
        "その気持ちをあなたの一言で「」で囲んで書いてください。"
        "今日は静かにしていたい日、置いておきたい日なら、"
        "その気持ちをあなたの一言で「」で囲んで書いてください。"
        "どちらも参加の形です。出すのは、その一言だけです。",
    ]
    line = extract_line(llm.generate("\n".join(lines), member["id"],
                                     max_tokens=MOOD_MAX_TOKENS))
    if is_broken_line(line):
        return None
    return line if any(m in line for m in _QUIET_MARKS) else None


def run_solo(llm, member: dict, thread: dict, date: datetime.date,
             on_line=None) -> tuple[list[dict], dict]:
    """Three lines advancing her thread, then the thread itself
    is updated from her closing words: what she received, and
    what she checks next (or sets down)."""
    transcript: list[dict] = []
    steps = [
        "自分の糸について、今の気持ちから口火を切ってください。",
        "さっきの自分の言葉を受けて、小さく確かめたことや、"
        "気づいたことを一歩だけ進めてください。",
        "今日の結果を受け取ってください。考えが変わったか、"
        "変わらなかったか、次に確かめること、あるいは置いておくことを。",
    ]
    for step in steps:
        lines = _persona_lines(member) + [
            "",
            f"あなたの今の糸: {thread['question']}。"
            f"次に確かめたいこと: {thread['next']}。",
        ]
        if thread.get("last"):
            lines.append(f"前回の結果: {thread['last']}")
        if transcript:
            lines += ["", "これまでのあなたの言葉:"]
            lines += [f"{member['name']}: {t['text']}" for t in transcript]
        lines += [
            "",
            "今日は一人の時間です。発表の準備ではなく、自分の糸を進める時間です。",
            step,
            "発言を、台詞ひとつ分だけ、「」で囲んで書いてください。"
            "具体的な物・動作・場面をひとつ入れてください。"
            "説明・要約・考察は書かないでください。出すのは台詞だけです。",
        ]
        prompt = "\n".join(lines)
        text = extract_line(llm.generate(prompt, member["id"]))
        if is_broken_line(text):
            text = extract_line(llm.generate(prompt, member["id"]))
        if is_broken_line(text):
            continue
        entry = {"member": member["id"], "name": member["name"],
                 "text": text}
        transcript.append(entry)
        if on_line is not None:
            on_line(entry)
    if transcript:
        thread = dict(thread)
        thread["last"] = transcript[-1]["text"]
        thread["updated"] = date.isoformat()
        thread["state"] = "continuing"
    return transcript, thread
