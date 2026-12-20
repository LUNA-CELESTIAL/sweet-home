"""Solo / pair time — a two-week trial (Ruru's decision, relayed
2026-12-06 from the model-comparison chat; design settled there
2026-12-04).

One extra slot a day, in the window before the diary (20:45), so
the day's solo/pair material can seep into that night's diary.
Solo and pair days alternate from the trial start; solos rotate
through every sister in persona order. A pair is never random:
the evening duty sister × the owner of the oldest still-open
thread in the ledger (cycle.py). Topics are never invented —
the solo rides the seed wheel (share > yesterday's diary seed >
weekly theme > related past topic), and the pair's topic is the
ledger thread itself.

The pass right is the load-bearing guardrail: before the slot,
the anchor sister is asked once whether she wants to talk today.
A quiet answer is a complete form of participation — her one
line is posted, one line reaches the diary, and nothing else is
asked of her. A pair thread is spent only when the pair actually
talked; a passed evening leaves the thread open.

The trial window is fixed: 2026-12-07 (Mon) through 2026-12-20
(Sun), 14 days. Outside it this module plans nothing and the job
is inert. Evaluation with Ruru: 2026-12-21 — continue or fold.
Since 2026-12-08 this slot alone runs on the candidate model
(MODEL below, Ruru's decision); every other production path
keeps the house model.
"""

import datetime

from llm import MOOD_MAX_TOKENS
from personas import PERSONAS, by_id
from session import build_packet, extract_line, is_broken_line

TRIAL_START = datetime.date(2026, 12, 7)
TRIAL_DAYS = 14
SLOT_MINUTES = 20 * 60 + 45

# Trial-slot model override (Ruru's decision, 2026-12-08): for the
# rest of the trial, this slot alone runs on the Qwen4 candidate
# while every other production path keeps the house model (.env is
# untouched). The point is to watch the candidate under real
# production conditions — tag cleaning and house prompt shapes —
# which the raw-API model trials could not show. Retire with the
# trial; the 2026-12-21 evaluation decides the house model.
MODEL = "qwen4-35b-a3b-vl"

_BY_NAME = {p["name"]: p for p in PERSONAS}


def in_trial(date: datetime.date) -> bool:
    return TRIAL_START <= date < TRIAL_START + datetime.timedelta(days=TRIAL_DAYS)


def plan_for(date: datetime.date, evening_duty_id: str,
             ledger_entries: list[dict]) -> dict | None:
    """Who tonight's slot belongs to. Pure: no generation, no I/O.

    Returns {"kind": "solo", "member": persona} or
    {"kind": "pair", "member": duty persona, "partner": persona,
    "thread": ledger entry}. A pair day with no usable thread
    (empty ledger, or only the duty sister's own threads) falls
    back to a solo by the duty sister — a topic is never invented
    to force a pair. Outside the trial window: None.
    """
    import schedule as _sched
    if not in_trial(date) and _sched.SOLOPAIR_AFTER_TRIAL != "separate":
        return None
    day_index = (date - TRIAL_START).days
    duty = by_id(evening_duty_id)
    if day_index % 2 == 1:  # pair day
        for e in ledger_entries:
            owner = _BY_NAME.get(e.get("sourceMember", ""))
            if owner is not None and owner["id"] != evening_duty_id:
                return {"kind": "pair", "member": duty,
                        "partner": owner, "thread": e}
        return {"kind": "solo", "member": duty, "fallback": True}
    solo_number = day_index // 2
    return {"kind": "solo", "member": PERSONAS[solo_number % len(PERSONAS)]}


def thread_seed(thread: dict) -> dict:
    return {"topic": thread["topic"], "sourceMember": thread["sourceMember"],
            "quote": thread.get("quote", ""), "note": thread.get("note", "")}


_QUIET_MARKS = ("静か", "休み", "そっと", "パス")


def mood_prompt(member: dict, seed: dict, kind: str) -> str:
    packet = build_packet(seed)
    partner = "一人で" if kind == "solo" else "二人で"
    lines = [packet, "", f"あなたは{member['name']}。やりたいこと: {member['want']}"]
    lines.append(f"あなたの関心の角度: {member['angle']}")
    lines.append(f"しないこと: {member['avoid']}")
    lines += [f"声の例 (言い回しの参考。そのまま使わない): {v}" for v in member["voice"]]
    lines.append("")
    lines.append(
        f"今夜、この話題について{partner}話す時間があります。"
        "話したい日なら、その気持ちをあなたの一言で「」で囲んで書いてください。"
        "今日は静かにしていたい日なら、その気持ちをあなたの一言で「」で囲んで書いてください。"
        "静かに過ごすことも参加の形で、誰も咎めません。どちらでも構いません。"
        "出すのは、その一言だけです。"
    )
    return "\n".join(lines)


def ask_mood(llm, member: dict, seed: dict, kind: str) -> str | None:
    """The pass check. Returns the sister's quiet line when she
    chooses a quiet evening, or None when she will talk. An
    unreadable answer counts as talking (the slot is an offer,
    and a garbled refusal must not be read as one) — but a clear
    quiet word always wins."""
    raw = llm.generate(mood_prompt(member, seed, kind), member["id"],
                       max_tokens=MOOD_MAX_TOKENS)
    line = extract_line(raw)
    if is_broken_line(line):
        return None
    if any(mark in line for mark in _QUIET_MARKS):
        return line
    return None


def _solo_prompt(packet: str, own_lines: list[str], member: dict) -> str:
    lines = [packet, "", f"あなたは{member['name']}。やりたいこと: {member['want']}"]
    lines.append(f"あなたの関心の角度: {member['angle']}")
    lines.append(f"しないこと: {member['avoid']}")
    lines += [f"声の例 (言い回しの参考。そのまま使わない): {v}" for v in member["voice"]]
    lines.append("")
    lines.append("今夜は一人の時間です。話題について、自分の考えを一人で少しずつ進めてください。")
    if own_lines:
        lines.append("これまでのあなたの言葉:")
        lines += [f"{member['name']}: {t}" for t in own_lines]
        lines.append(
            "次のあなたの言葉を、台詞ひとつ分だけ、「」で囲んで書いてください。"
            "さっきの自分の言葉を受けて、考えを一歩だけ進めてください。"
            "説明・要約・考察は書かないでください。出すのは台詞だけです。"
        )
    else:
        lines.append(
            "次のあなたの言葉を、台詞ひとつ分だけ、「」で囲んで書いてください。"
            "話題について、今の自分の気持ちから口火を切ってください。"
            "説明・要約・考察は書かないでください。出すのは台詞だけです。"
        )
    return "\n".join(lines)


def run_solo(seed: dict, member: dict, llm, on_line=None) -> list[dict]:
    """A short monologue: three lines, each one step of her own
    thinking. Broken lines are regenerated once, then dropped,
    exactly as in the living room."""
    packet = build_packet(seed)
    transcript: list[dict] = []
    for _ in range(3):
        prompt = _solo_prompt(packet, [t["text"] for t in transcript], member)
        text = extract_line(llm.generate(prompt, member["id"]))
        if is_broken_line(text):
            text = extract_line(llm.generate(prompt, member["id"]))
        if is_broken_line(text):
            continue
        entry = {"member": member["id"], "name": member["name"], "text": text}
        transcript.append(entry)
        if on_line is not None:
            on_line(entry)
    return transcript


def pair_order(plan: dict) -> list[str]:
    """The duty sister opens and closes; the thread's owner is
    heard in between. Within run_session's five-turn cap."""
    return [plan["member"]["id"], plan["partner"]["id"],
            plan["member"]["id"], plan["partner"]["id"],
            plan["member"]["id"]]
