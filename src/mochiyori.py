"""Mochiyori living room (from 2026-12-22, Ruru's decision
2026-12-20): the living room is not a place that generates
small talk, but a place where each sister brings her own time.

Once a day, one sister (the anchor, rotating) brings something
she has been thinking about — her own work, a snag, a doubt.
Light topics and passing are both complete forms. Two others
respond not as judges but with questions, a little pushback,
or their own experience. The anchor closes by receiving what
changed: whose words landed, how her thinking moved or did
not, what she will check next or set down. What remains is
the change, not the log: the closing line joins the day's
events and the open-threads ledger for tomorrow.
"""

import datetime

from llm import MOOD_MAX_TOKENS
from personas import PERSONAS, by_id
from session import build_packet, extract_line, is_broken_line

SLOT_MINUTES = 14 * 60 + 30
_QUIET_MARKS = ("静か", "休み", "そっと", "パス", "今日は置く")


def anchor_for(date: datetime.date) -> dict:
    return PERSONAS[date.toordinal() % len(PERSONAS)]


def participants_for(date: datetime.date) -> list[dict]:
    """Anchor + the next two sisters in the ring. Not everyone
    speaks; three is enough for difference to show."""
    start = date.toordinal() % len(PERSONAS)
    return [PERSONAS[(start + i) % len(PERSONAS)] for i in range(3)]


def _persona_lines(member: dict) -> list[str]:
    lines = [f"あなたは{member['name']}。やりたいこと: {member['want']}",
             f"あなたの関心の角度: {member['angle']}",
             f"しないこと: {member['avoid']}"]
    lines += [f"声の例 (言い回しの参考。そのまま使わない): {v}"
              for v in member["voice"]]
    return lines


def ask_pass(llm, anchor: dict, seed: dict) -> str | None:
    """The pass right, as in solopair: a quiet line is the whole
    sitting, and nobody is blamed for it."""
    lines = [build_packet(seed), ""] + _persona_lines(anchor) + [
        "",
        "今日はリビングの持ち寄りの当番です。自分の取り組みや、"
        "気になっていること、迷いを持ち寄る時間です。"
        "持ち寄りたい日なら、その気持ちをあなたの一言で「」で囲んで書いてください。"
        "今日は静かにしていたい日、置いておきたい日なら、"
        "その気持ちをあなたの一言で「」で囲んで書いてください。"
        "軽い話題でも、パスでも、どちらも参加の形です。出すのは、その一言だけです。",
    ]
    raw = llm.generate("\n".join(lines), anchor["id"],
                       max_tokens=MOOD_MAX_TOKENS)
    line = extract_line(raw)
    if is_broken_line(line):
        return None
    if any(mark in line for mark in _QUIET_MARKS):
        return line
    return None


_ROLES = {
    "bring": (
        "今日の持ち寄りの当番です。話題について、自分の取り組みや"
        "気になっていること、迷いを、自分の考えとして持ち込んでください。"
        "結論を出さなくて構いません。どこで引っかかっているかが見えるように。"),
    "respond": (
        "当番の持ち寄りに応えてください。審査員として判定するのではなく、"
        "質問するか、少し反対するか、自分の経験を重ねてください。"
        "まず当番の言葉の内容を受けてから、あなたの関心の角度を足してください。"),
    "again": (
        "話の続きです。さっきの自分の言葉は繰り返さず、"
        "当番や他の人の言葉で何が動いたかを受けて、一歩だけ進めてください。"),
    "close": (
        "当番として締めてください。結論を一つに固定しないでください。"
        "誰の何が刺さったか、自分の考えがどう変わったか、変わらなかったか、"
        "次に確かめること、あるいは置いておくことを受け取ってください。"),
}


def _prompt(seed: dict, transcript: list[dict], member: dict,
            role: str) -> str:
    lines = [build_packet(seed), ""] + _persona_lines(member)
    if transcript:
        lines += ["", "これまでの発言:"]
        lines += [f"{t['name']}: {t['text']}" for t in transcript]
    lines += [
        "",
        _ROLES[role],
        "発言を、台詞ひとつ分だけ、「」で囲んで書いてください。"
        "2〜3文でも構いません。具体的な物・動作・場面をひとつ入れてください。"
        "「混ぜて」「任せて」「受け取る」「見守る」のような決まり文句を、"
        "自分の印として繰り返さないでください。"
        "説明・要約・考察・例示は書かないでください。出すのは台詞だけです。",
    ]
    return "\n".join(lines)


def run_mochiyori(seed: dict, date: datetime.date, llm,
                  on_line=None, participants=None) -> list[dict]:
    """Anchor brings, two respond, anchor receives, one responds
    again, anchor closes. Six turns at most; broken lines are
    regenerated once, then dropped, as in the living room."""
    people = participants or participants_for(date)
    anchor = people[0]
    guests = people[1:3]
    order = [(anchor, "bring")]
    order += [(g, "respond") for g in guests]
    order.append((anchor, "again"))
    if guests:
        order.append((guests[0], "again"))
    order.append((anchor, "close"))
    transcript: list[dict] = []
    for member, role in order:
        prompt = _prompt(seed, transcript, member, role)
        text = extract_line(llm.generate(prompt, member["id"]))
        if is_broken_line(text):
            text = extract_line(llm.generate(prompt, member["id"]))
        if is_broken_line(text):
            continue
        entry = {"member": member["id"], "name": member["name"],
                 "text": text, "role": role}
        transcript.append(entry)
        if on_line is not None:
            on_line(entry)
    return transcript
