"""Maintenance day, new living form, diary gate (2026-12-20)."""
import datetime, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import schedule
from executor import day_jobs
from llm import FakeLLM, is_thinking_leak
from day import Day
from poster import ConsolePoster

fails = []
def check(name, cond):
    print(("ok: " if cond else "FAIL: ") + name)
    if not cond: fails.append(name)

class StubDay:
    def __init__(self, date): self.date = date
    def morning(self): pass
    def living(self): pass
    def mochiyori(self): pass
    def solo(self): pass
    def evening(self): pass
    def solo_pair(self): pass
    def diary(self, p=None): pass

names = lambda d: [j.name for j in day_jobs(StubDay(d))]
check("2026-12-21 maintenance: morning duty only (+close marker)",
      names(datetime.date(2026,12,21)) == ["morning duty", "maintenance close"])
check("2026-12-22 new form: daily solo, no timed mochiyori/pair",
      names(datetime.date(2026,12,22)) ==
      ["morning duty", "solo", "evening duty", "diary"])
check("2026-12-20 keeps old shape",
      names(datetime.date(2026,12,20)) ==
      ["morning duty","living 1","living 2","living 3",
       "evening duty","solo/pair","diary"])
check("solo at 14:30 (same model window)",
      [j.at for j in day_jobs(StubDay(datetime.date(2026,12,22)))
       if j.name == "solo"] == [14*60+30])

check("leak: english deliberation refused",
      is_thinking_leak("We need to respond in Japanese. Let's craft 3 sentences."))
check("leak: Constraints refused",
      is_thinking_leak("Constraints: Serene wants to enjoy morning time."))
check("leak: normal japanese passes",
      not is_thinking_leak("朝、スピカがカーテンを開けて、ゆっくり始めようねと言った。"))

# Diary gate: leaking generation falls back to the record, never posts leak
seed = {"topic": "星型クッキー", "sourceMember": "ルナ",
        "quote": "読めた。", "note": "続き"}
events = [{"minutes": 600, "member": "ルナ", "topic": "星型クッキー",
           "quote": "読めた。"}]
leak = "We need to write this. Let's think about the constraints first."
with tempfile.TemporaryDirectory() as td:
    poster = ConsolePoster()
    llm = FakeLLM({"selene": [leak]*20, "luna": [leak]*20,
                   "sirius": [leak]*20, "spica": [leak]*20,
                   "stella": [leak]*20, "nano": [leak]*20,
                   "hina": [leak]*20, "kohaku": [leak]*20})
    day = Day(llm, poster, datetime.date(2026,12,22), None, seed,
              events, Path(td))
    day.diary()
    posted = "\n".join(x["text"] for x in poster.posts)
    check("diary gate: leak never posted", "We need" not in posted)
    check("diary gate: record floor posted", "星型クッキー" in posted)

# Idempotent: a poster that 429s on chunk 2, retry posts only the rest
class FlakyPoster(ConsolePoster):
    def __init__(self): super().__init__(); self.calls = 0
    def post(self, channel, name, text, file_path=None):
        if channel == "diary":
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("HTTPError 429")
        super().post(channel, name, text, file_path)

long_events = [{"minutes": 600+i, "member": "ルナ",
                "topic": f"話題{i}", "quote": "あ"*300} for i in range(6)]
with tempfile.TemporaryDirectory() as td:
    poster = FlakyPoster()
    script = {k: ["朝の光の中で、みんなで話した。"]*30 for k in
              ("luna","sirius","spica","stella","selene","nano","hina","kohaku")}
    day = Day(FakeLLM(script), poster, datetime.date(2026,12,22),
              None, seed, long_events, Path(td))
    try:
        day.diary()
    except RuntimeError:
        pass
    first = [x["text"] for x in poster.posts if x["channel"] == "diary"]
    day.diary()  # executor retry: same text, remaining chunks only
    all_diary = [x["text"] for x in poster.posts if x["channel"] == "diary"]
    check("diary idempotent: no chunk posted twice",
          len(all_diary) == len(set(all_diary)) and len(first) >= 1)

# Mochiyori sitting runs and records closing
with tempfile.TemporaryDirectory() as td:
    poster = ConsolePoster()
    script = {k: ["うん、今日は窓辺で考えてたよ。"]*10 for k in
              ("luna","sirius","spica","stella","selene","nano","hina","kohaku")}
    day = Day(FakeLLM(script), poster, datetime.date(2026,12,22),
              None, seed, [], Path(td))
    day.mochiyori()
    living = [x["text"] for x in poster.posts if x["channel"] == "living"]
    check("mochiyori: header + 6 lines", len(living) == 7)
    check("mochiyori: closing recorded for diary/ledger",
          any(e.get("open") for e in day.events))


# --- 2026-12-21 decision: solo thread, triggered living, voice supply
import living_trigger as lt
import voicesupply
req = lt.parse_living_request("リビング開始：持ち寄り\n持ち寄り：セレーネ\n応える：ステラ、ナノ")
check("trigger parse mochiyori", req and req["anchor"] == "selene"
      and req["responders"] == ["stella", "nano"])
req2 = lt.parse_living_request("リビング開始：ペア\nペア：ルナ×ナノ")
check("trigger parse pair", req2 and req2["pair"] == ["luna", "nano"])
check("voicesupply inert unconfigured", not voicesupply.configured())

with tempfile.TemporaryDirectory() as td:
    poster = ConsolePoster()
    script = {k: ["うん、今日は窓辺で考えてたよ。"]*10 for k in
              ("luna","sirius","spica","stella","selene","nano","hina","kohaku")}
    day = Day(FakeLLM(script), poster, datetime.date(2026,12,22),
              None, seed, [], Path(td), mochiyori_llm=FakeLLM(script))
    day.solo()
    living = [x["text"] for x in poster.posts if x["channel"] == "living"]
    check("solo: header + 3 lines", len(living) == 4)
    import threads as _t
    member = _t.solo_member_for(datetime.date(2026,12,22))
    saved = _t.load_thread(Path(td), member)
    check("solo: thread updated with result", bool(saved["last"]))

with tempfile.TemporaryDirectory() as td:
    poster = ConsolePoster()
    script = {k: ["うん、今日は窓辺で考えてたよ。"]*10 for k in
              ("luna","sirius","spica","stella","selene","nano","hina","kohaku")}
    llm = FakeLLM(script)
    req = lt.parse_living_request("リビング開始：持ち寄り\n持ち寄り：セレーネ\n応える：ステラ、ナノ")
    req["id"] = "1"
    lt.save_request(Path(td), req)
    ran = lt.run_pending(Path(td), poster, llm, datetime.date(2026,12,22))
    work = [x["text"] for x in poster.posts if x["channel"] == "work"]
    check("trigger: preview to work channel",
          ran and any("プレビュー" in t for t in work))
    lt.save_decision(Path(td), {"action": "screen",
                                "title": "持ち寄り：セレーネ"}, "2")
    lt.run_pending(Path(td), poster, llm, datetime.date(2026,12,22))
    living = [x["text"] for x in poster.posts if x["channel"] == "living"]
    check("trigger: approved preview posts to living", len(living) >= 2)
print("FAILURES" if fails else "simulate_schedule: all checks passed")
sys.exit(1 if fails else 0)
