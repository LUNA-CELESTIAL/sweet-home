"""Solo / pair time trial verification (offline).

The two-week trial (2026-12-07..12-20, solopair.py) adds one
slot a day before the diary. Checks:
- the trial window: nothing is planned outside it, and the job
  sits in day_jobs between the evening duty and the diary
- alternation from the start date (solo, pair, solo, ...) and
  the solo rotation through every sister in persona order
- pair composition: evening duty sister × the owner of the
  oldest open ledger thread that is not her own; a pair day
  with no usable thread falls back to a duty solo, never an
  invented topic
- the pass right end to end: a quiet answer posts only her one
  line, records it for the diary, and does NOT spend the pair's
  ledger thread; a talked pair sets the thread to be spent by
  the diary's ledger upkeep
Run: python3 sim/simulate_solopair.py  (stdlib only)
"""

import datetime
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import solopair  # noqa: E402
from day import Day  # noqa: E402
from duty import duty_member  # noqa: E402
from executor import day_jobs  # noqa: E402
from personas import PERSONAS  # noqa: E402

D = datetime.date


class ScriptLLM:
    """Mood answers are scripted; every other prompt gets a line."""

    def __init__(self, mood: str):
        self.mood = mood
        self.n = 0

    def generate(self, prompt: str, speaker_id: str = "", **kwargs) -> str:
        if "静かにしていたい日なら" in prompt:
            return self.mood
        self.n += 1
        return f"「台詞{self.n}だよ」"


class CapPoster:
    def __init__(self):
        self.posts: list[tuple[str, str, str]] = []

    def post(self, kind: str, name: str, text: str):
        self.posts.append((kind, name, text))


def frag(topic, member, quote="本人の言葉"):
    return {"topic": topic, "sourceMember": member, "quote": quote,
            "note": f"{member}の{topic}の話、途中で終わっていた。"}


def make_day(date, llm, poster, ledger, seed=None):
    return Day(llm, poster, date, None, seed, [],
               out_dir=Path(tempfile.mkdtemp()),
               ledger_loader=lambda: ledger)


# --- the window and the job's place in the day ---------------------------
assert not solopair.in_trial(D(2026, 12, 6))
assert solopair.in_trial(D(2026, 12, 7))
assert solopair.in_trial(D(2026, 12, 20))
assert not solopair.in_trial(D(2026, 12, 21))
_probe = make_day(D(2026, 12, 7), ScriptLLM("「話したいな」"), CapPoster(), [])
names = [j.name for j in day_jobs(_probe)]
assert names.index("evening duty") < names.index("solo/pair") \
    < names.index("diary"), names
slot = next(j for j in day_jobs(_probe) if j.name == "solo/pair")
assert slot.at == 20 * 60 + 45
print("ok: trial window 12/7..12/20; job at 20:45 between duty and diary")

# --- alternation and the solo rotation ------------------------------------
expect_solo = {}
for i, persona in enumerate(PERSONAS[:7]):  # 14 days hold 7 solo days;
    # the 8th sister's solo would fall on day 15, outside the trial
    expect_solo[D(2026, 12, 7) + datetime.timedelta(days=2 * i)] = persona
for date, persona in expect_solo.items():
    plan = solopair.plan_for(date, "luna", [])
    assert plan["kind"] == "solo" and plan["member"]["id"] == persona["id"], \
        (date, plan)
for i in range(7):  # every odd day is a pair day
    date = D(2026, 12, 7) + datetime.timedelta(days=2 * i + 1)
    duty = duty_member(date, "evening")
    other = next(p for p in PERSONAS if p["id"] != duty["id"])
    plan = solopair.plan_for(date, duty["id"], [frag("開いた話題", other["name"])])
    assert plan["kind"] == "pair" and plan["partner"]["id"] == other["id"], \
        (date, plan)
print("ok: solo/pair alternate; solos rotate in persona order "
      "(7 of 8 sisters fit the 14 days)")

# --- pair composition ------------------------------------------------------
date = D(2026, 12, 8)
duty = duty_member(date, "evening")
other = next(p for p in PERSONAS if p["id"] != duty["id"])
third = next(p for p in PERSONAS if p["id"] not in (duty["id"], other["id"]))
ledger = [frag("自分の話題", duty["name"]), frag("相手の話題", other["name"]),
          frag("三人目の話題", third["name"])]
plan = solopair.plan_for(date, duty["id"], ledger)
assert plan["kind"] == "pair" and plan["partner"]["id"] == other["id"]
assert plan["thread"]["topic"] == "相手の話題"  # own thread skipped, oldest wins
plan = solopair.plan_for(date, duty["id"], [frag("自分の話題", duty["name"])])
assert plan["kind"] == "solo" and plan.get("fallback") \
    and plan["member"]["id"] == duty["id"]
plan = solopair.plan_for(date, duty["id"], [])
assert plan["kind"] == "solo" and plan.get("fallback")
print("ok: pair = evening duty × oldest open thread not her own; "
      "no usable thread -> duty solo fallback")

# --- end to end: a talked solo ---------------------------------------------
seed = frag("昨日の種", "スピカ", "種の言葉")
poster = CapPoster()
day = make_day(D(2026, 12, 7), ScriptLLM("「話したいな」"), poster, [],
               seed=seed)
day.solo_pair()
living = [p for p in poster.posts if p[0] == "living"]
assert living[0][1] == "リビング" and "ソロの時間：ルナ" in living[0][2]
assert len(living) == 1 + 3, living  # header + three monologue lines
ev = [e for e in day.events if e.get("minutes") == solopair.SLOT_MINUTES]
assert ev and ev[0]["topic"] == "昨日の種" and ev[0].get("open")
assert day.result["solo_pair"] == {"kind": "solo", "quiet": False, "lines": 3}
print("ok: talked solo posts header + 3 lines and records the event")

# --- the slot runs on its own model client (2026-12-08) ---------------------
class ExplodingLLM:
    def generate(self, prompt: str, speaker_id: str = "", **kwargs) -> str:
        raise AssertionError("the house model must not be used by the slot")


class SlotLLM(ScriptLLM):
    def __init__(self, mood: str):
        super().__init__(mood)
        self.released = False

    def release(self):
        self.released = True


assert solopair.MODEL == "qwen4-35b-a3b-vl"
poster = CapPoster()
slot_llm = SlotLLM("「話したいな」")
day = Day(ExplodingLLM(), poster, D(2026, 12, 7), None, seed, [],
          out_dir=Path(tempfile.mkdtemp()), ledger_loader=lambda: [],
          solopair_llm=slot_llm)
day.solo_pair()
living = [p for p in poster.posts if p[0] == "living"]
assert len(living) == 1 + 3, living  # header + three lines, all via slot
assert slot_llm.released  # the slot model is unloaded for the diary
print("ok: solo/pair slot generates only through its own model client "
      "and releases it afterwards")

# --- end to end: a passed pair spends nothing ------------------------------
poster = CapPoster()
day = make_day(date, ScriptLLM("「今日は静かにしてたいな」"), poster, ledger,
               seed=seed)
day.solo_pair()
living = [p for p in poster.posts if p[0] == "living"]
assert len(living) == 2, living  # header + her one quiet line
assert living[1][1] == duty["name"] and "静か" in living[1][2]
ev = [e for e in day.events if e.get("minutes") == solopair.SLOT_MINUTES]
assert ev and ev[0]["quote"] == living[1][2]  # the line reaches the diary
assert day._pair_topic is None  # a passed evening leaves the thread open
assert day.result["solo_pair"]["quiet"] is True
print("ok: passed pair posts one quiet line; the thread stays open")

# --- end to end: a talked pair hands its thread to the diary ---------------
poster = CapPoster()
day = make_day(date, ScriptLLM("「話したいな」"), poster, ledger, seed=seed)
day.solo_pair()
living = [p for p in poster.posts if p[0] == "living"]
assert "ペアの時間" in living[0][2] and len(living) > 2, living
assert day._pair_topic == "相手の話題"
print("ok: talked pair runs and hands its thread to the diary upkeep")

# --- outside the window the slot is inert ----------------------------------
poster = CapPoster()
day = make_day(D(2026, 12, 21), ScriptLLM("「話したいな」"), poster, ledger,
               seed=seed)
day.solo_pair()
assert poster.posts == [] and day.events == []
print("ok: after 12/20 the slot does nothing")

print("simulate_solopair: all checks passed")
