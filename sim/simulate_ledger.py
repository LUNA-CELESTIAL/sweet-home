"""Open-threads ledger verification (offline).

Stage 1 of the memory design (2026-12-04): a diary used to keep
only the LAST open event as tomorrow's seed and lose the rest.
Checks:
- build_diary returns every still-open thread (consumed topics
  filtered, one fragment per topic, newest words win) and the
  seed is still the last one, unchanged
- the nightly ledger upkeep: overflow threads join, the seed's
  own thread is not duplicated, a re-opened thread refreshes its
  words but keeps its opening date, threads handed to a day are
  spent, entries expire at 14 days, the cap drops the oldest
- ledger_seed picks the oldest thread that is not today's topic
- a missing ledger file is an empty ledger (the off switch)
- end to end through Day.diary(): seed.json takes the last open
  event, the ledger keeps the overflow, and a day that actually
  visits the thread spends it
Run: python3 sim/simulate_ledger.py  (stdlib only)
"""

import datetime
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import cycle  # noqa: E402
from day import Day  # noqa: E402
from diary import build_diary  # noqa: E402
from llm import FakeLLM  # noqa: E402
from poster import ConsolePoster  # noqa: E402

D0 = datetime.date(2026, 12, 4)


def frag(topic, member="ルナ", quote="言葉"):
    return {"topic": topic, "sourceMember": member, "quote": quote,
            "note": f"{member}の{topic}の話、途中で終わっていたのが気になってる。"}


# --- build_diary: openThreads -------------------------------------------
EVENTS = [
    {"minutes": 10 * 60 + 30, "member": "スピカ", "topic": "リビングの話題",
     "quote": "今日の話", "open": True},
    {"minutes": 15 * 60, "member": "ルナ", "topic": "窓辺に描いた星",
     "quote": "星が描けた", "open": True},
    {"minutes": 19 * 60, "member": "ルナ", "topic": "雪の小道の白い息",
     "quote": "息が白い", "open": True},
    {"minutes": 20 * 60, "member": "ルナ", "topic": "窓辺に描いた星",
     "quote": "星が増えた", "open": True},
]
data, _ = build_diary(D0, EVENTS, consumed_topics={"リビングの話題"})
threads = data["openThreads"]
assert [t["topic"] for t in threads] == ["雪の小道の白い息", "窓辺に描いた星"], threads
assert threads[-1]["quote"] == "星が増えた"  # newest words win
assert data["seed"]["topic"] == "窓辺に描いた星"  # seed unchanged: the last one
print("build_diary: openThreads keeps every open thread, seed is the last")

# --- update_ledger across nights ----------------------------------------
with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    assert cycle.load_ledger(out) == []  # missing file = empty ledger
    assert cycle.ledger_seed(out, D0, "何か") is None

    # Night 1: two threads open, one becomes the seed -> ledger keeps one.
    entries = cycle.update_ledger(
        out, D0, [frag("窓辺に描いた星"), frag("雪の小道の白い息")],
        handed_topics=set(), seed_topic="雪の小道の白い息")
    assert [e["topic"] for e in entries] == ["窓辺に描いた星"], entries
    assert entries[0]["opened"] == "2026-12-04"

    # Night 2: the same thread opens again with new words, plus a
    # new one -> words refresh, opening date stays, new one joins.
    d1 = D0 + datetime.timedelta(days=1)
    entries = cycle.update_ledger(
        out, d1, [frag("窓辺に描いた星", quote="星が増えた"), frag("朝の雲の写真")],
        handed_topics=set(), seed_topic="朝の雲の写真")
    # (the new one became that night's seed, so it is not duplicated)
    assert [e["topic"] for e in entries] == ["窓辺に描いた星"], entries
    star = next(e for e in entries if e["topic"] == "窓辺に描いた星")
    assert star["quote"] == "星が増えた" and star["opened"] == "2026-12-04", star

    # A day that was handed the thread spends it (consumed rule).
    entries = cycle.update_ledger(out, d1, [], handed_topics={"窓辺に描いた星"})
    assert all(e["topic"] != "窓辺に描いた星" for e in entries), entries
    print("update_ledger: join / refresh / spent-by-handed all behave")

    # Expiry: opened 13 days ago stays, 14 days ago is gone.
    cycle.update_ledger(out, D0, [frag("古い話題その一")], handed_topics=set())
    alive = cycle.load_ledger(out, today=D0 + datetime.timedelta(days=13))
    assert any(e["topic"] == "古い話題その一" for e in alive)
    gone = cycle.load_ledger(out, today=D0 + datetime.timedelta(days=14))
    assert all(e["topic"] != "古い話題その一" for e in gone)
    print("update_ledger: 14-day expiry boundary holds")

    # Cap: six threads over the cap -> the oldest falls off.
    # (Topic labels share no >=3-char run, so none dedupes into
    # another under the house's same-topic rule.)
    out2 = Path(td) / "cap"
    out2.mkdir()
    for i, name in enumerate(("りんご", "みかん", "ぶどう", "もも", "なし", "かき")):
        cycle.update_ledger(out2, D0 + datetime.timedelta(days=i),
                            [frag(name)], handed_topics=set())
    entries = cycle.load_ledger(out2)
    assert len(entries) == cycle.LEDGER_CAP == 5, entries
    assert entries[0]["topic"] == "みかん", entries
    print("update_ledger: cap of 5 drops the oldest")

    # ledger_seed: oldest first, today's own topic (even a wording
    # variant sharing >=3 chars) is not a return visit.
    pick = cycle.ledger_seed(out2, D0 + datetime.timedelta(days=6), "ぶどう")
    assert pick["topic"] == "みかん", pick
    pick = cycle.ledger_seed(out2, D0 + datetime.timedelta(days=6), "みかんの続き")
    assert pick["topic"] == "ぶどう", pick
    print("ledger_seed: oldest non-today thread wins")

# --- End to end through Day.diary() --------------------------------------
SCRIPT = {pid: ["「静かに見守るね。」"] * 40 for pid in
          ("luna", "sirius", "spica", "stella", "selene", "nano",
           "hina", "kohaku")}
SEED0 = {"topic": "昨日の種の話", "sourceMember": "ルナ",
         "quote": "昨日の言葉", "note": "気になってる。"}
with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    day = Day(FakeLLM(SCRIPT), ConsolePoster(), D0, None, SEED0, [], out)
    day.record({"minutes": 15 * 60, "member": "ルナ",
                "topic": "窓辺に描いた星", "quote": "星が描けた", "open": True})
    day.record({"minutes": 19 * 60, "member": "ルナ",
                "topic": "雪の小道の白い息", "quote": "息が白い", "open": True})
    day.diary()
    seed = json.loads((out / "seed.json").read_text(encoding="utf-8"))
    assert seed["topic"] == "雪の小道の白い息", seed
    ledger = cycle.load_ledger(out)
    assert [e["topic"] for e in ledger] == ["窓辺に描いた星"], ledger

    # Next day: the ledger thread is the return-visit candidate...
    pick = cycle.ledger_seed(out, D0 + datetime.timedelta(days=1),
                             seed["topic"])
    assert pick["topic"] == "窓辺に描いた星", pick
    # ...and a day that actually visits it spends it that night.
    day2 = Day(FakeLLM(SCRIPT), ConsolePoster(),
               D0 + datetime.timedelta(days=1), None, seed, [], out)
    day2.related_seed = pick
    day2._related_used = True  # what living() sets when it spends it
    day2.diary()
    assert cycle.load_ledger(out) == [], cycle.load_ledger(out)
    print("Day.diary: overflow kept, visited thread spent")

print("simulate_ledger: ALL OK")
