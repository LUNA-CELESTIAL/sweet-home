"""One day, as parts: morning duty -> conversation clusters ->
evening duty -> diary -> site export.

`Day` holds the shared context so the parts can run either back to
back (run_day, for verification) or at their planned times through
the executor (for real operation). Posting goes through a Poster;
generation through an LLM client; the day's events are the shared
pool everything reads.
"""

import datetime
import json
from pathlib import Path

import cycle
from diary import build_diary, split_post, writer_for
from duty import compose, duty_member
from export_site import build_entry, merge
from generate import diary_prose
from session import run_session

LIVING_TIMES = [10 * 60 + 30, 12 * 60 + 30, 14 * 60 + 30]

# Members whose duty may render in a prepared Irodori voice
# (stage 1: Luna, 2026-12-17; Nano added 2026-12-18 by Ruru's
# decision, first run her 2026-12-19 evening duty). A wav
# attached for anyone else is ignored, never misused.
VOICE_DUTY_MEMBERS = {"luna", "sirius", "spica", "stella",
                      "selene", "nano", "hina", "kohaku"}  # all eight, 2026-12-21


def cluster_order_for(seed: dict, date: datetime.date, cluster_idx: int) -> list[str]:
    """Who talks in a living cluster, by role — not a fixed rotation
    of the whole house. The originator is the seed's source member;
    opener and guests rotate by date. The day's three clusters take
    three shapes: an exchange (two members back and forth), a join
    (a guest steps in), and a widening (two guests). A line that
    calls a member by name can still rewrite the next turn inside
    run_session."""
    from personas import PERSONAS
    ids = [p["id"] for p in PERSONAS]
    by_name = {p["name"]: p["id"] for p in PERSONAS}
    originator = by_name.get(seed.get("sourceMember", ""))
    rot = date.toordinal() % len(ids)
    ring = [ids[(rot + k) % len(ids)] for k in range(len(ids))]
    opener = next(i for i in ring if i != originator)
    if originator is None:
        # The seed came from outside the sisters (e.g. Ruru's
        # share): another sister takes the originator's chair.
        originator = next(i for i in ring if i != opener)
    guests = [i for i in ring if i not in (opener, originator)]
    if cluster_idx == 0:
        return [opener, originator, opener, originator]
    if cluster_idx == 1:
        return [opener, originator, guests[0], originator]
    return [opener, originator, guests[0], guests[1], originator]
MORNING_MINUTES = 9 * 60 + 30
EVENING_MINUTES = 20 * 60


class Day:
    def __init__(self, llm, poster, date: datetime.date, weather: dict | None,
                 yesterday_seed: dict | None, events: list[dict] | None = None,
                 out_dir: Path = Path("out"), voice=None, video=None,
                 line_gap_minutes=None, sleeper=None, llm_release=None,
                 share_seed_loader=None, related_seed: dict | None = None,
                 topic_seed_loader=None, ledger_loader=None,
                 solopair_llm=None, duty_prompt_loader=None, mochiyori_llm=None):
        self.llm = llm
        self.poster = poster
        self.date = date
        self.weather = weather
        self.seed = yesterday_seed
        # The day's own event pool: starts from whatever the house
        # already knows (site updates, outside events) and grows with
        # what actually happens today — duty, shares, the living
        # room. The diary is written from this, and only this.
        self.events = list(events) if events else []
        self.out_dir = out_dir
        if not self.events:
            # Rehydrate after a mid-day restart: the pool is
            # persisted on every record() (below), so a fresh Day
            # for the same date picks up where the old process
            # left off instead of writing a diary from the evening
            # alone (2026-11-30).
            try:
                saved = json.loads(
                    self._events_path().read_text(encoding="utf-8"))
                if isinstance(saved, list):
                    self.events = saved
            except Exception:
                pass
        # A fresh share from this morning (a video, a link) can take
        # over the living room's topic; loaded lazily at the first
        # cluster, because shares arrive after the morning duty.
        self.share_seed_loader = share_seed_loader
        # A past diary topic related to today's talk; the last
        # cluster of the day may return to it.
        self.related_seed = related_seed
        # The day's prepared weekly theme (topics.py): the floor
        # under the living room, used only when neither a share
        # nor a diary seed gives the day its topic.
        self.topic_seed_loader = topic_seed_loader
        # The open-threads ledger, loaded lazily at the evening
        # slot: a pair day is composed from it (solopair.py).
        self.ledger_loader = ledger_loader
        # Luna's directed duty prompts (dutyprompt.py), loaded at
        # each duty slot: she directs the greeting like a vlog,
        # and the deterministic composition is the fallback.
        self.duty_prompt_loader = duty_prompt_loader
        # Set when a pair slot actually spent time on a ledger
        # thread: the diary's ledger upkeep then spends it.
        self._pair_topic: str | None = None
        self._living_seed: dict | None = None
        self._share_seed: dict | None = None
        self._fallback_seed: dict | None = None
        self._fallback_resolved = False
        self._living_count = 0
        # The topic whose explanation line the living room has
        # already signposted today: a continuing topic is not
        # re-introduced (see living()).
        self._signposted_topic: str | None = None
        # Set when the last cluster actually spends the related
        # seed (a ledger thread or an archive topic): the diary's
        # ledger upkeep spends only threads the day truly visited.
        self._related_used = False
        self.voice = voice
        self.video = video
        # Living lines breathe: in live operation a gap (minutes, from
        # line_gap_minutes()) passes between lines of a cluster, so the
        # room feels visited over time rather than bursting. Offline
        # runs pass nothing and stay fast.
        self.line_gap_minutes = line_gap_minutes
        self.sleeper = sleeper
        # Called when a part's generation is done, to hand the GPU
        # back (live Ollama unloads its model). Offline: None.
        self.llm_release = llm_release
        # The solo/pair trial slot may run on its own model client
        # (solopair.MODEL); every other part uses self.llm.
        self.solopair_llm = solopair_llm
        # The mochiyori sitting may run on its own model client
        # (schedule.MOCHIYORI_MODEL, set by the 2026-12-21
        # judgment; None = the house model, current production).
        self.mochiyori_llm = mochiyori_llm
        self.result: dict = {}
        out_dir.mkdir(parents=True, exist_ok=True)

    def _events_path(self) -> Path:
        return self.out_dir / f"events-{self.date.isoformat()}.json"

    def _save_events(self) -> None:
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            self._events_path().write_text(
                json.dumps(self.events, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass  # persistence is a safety net, never a new failure

    def record(self, event: dict) -> None:
        """Append to the day's pool and persist it in the same
        breath. The pool used to live only in this process, so a
        mid-day restart (a code update, a crash) emptied the diary
        even though every job itself was protected — 2026-11-30,
        the diary held only the evening duty."""
        self.events.append(event)
        self._save_events()

    def _duty_prompt(self, slot: str) -> dict | None:
        """Luna's directed duty prompt for this date+slot, if she
        sent one (dutyprompt.py). A loader failure reads as 'no
        direction', never as a failed greeting."""
        if self.duty_prompt_loader is None:
            return None
        try:
            return self.duty_prompt_loader(self.date.isoformat(), slot)
        except Exception:
            return None

    def _weather_text(self) -> str:
        w = self.weather
        if isinstance(w, dict):
            return w.get("raw", "") or "静かな朝"
        return str(w) if w else "静かな朝"

    def _duty_with_media(self, member: dict, slot: str, text: str,
                         situation: dict | None = None,
                         voice_wav: str | None = None):
        voice_path = video_path = None
        seed = self.date.toordinal() + (0 if slot == "morning" else 1)
        out_video = (self.out_dir / "video"
                     / f"{self.date.isoformat()}-{slot}.mp4")
        if (self.video is not None and voice_wav
                and member["id"] in VOICE_DUTY_MEMBERS):
            # Irodori duty voice (stage 1 Luna 2026-12-17, Nano
            # added 2026-12-18): the line's voice was prepared in
            # the member's own voice. B (audio latent) first, C
            # (track replacement) as the return point, then the
            # native path below.
            import wave
            try:
                with wave.open(voice_wav) as w:
                    speak = w.getnframes() / w.getframerate()
            except Exception:
                speak = 8.0
            duration = min(max(speak + 2.5, 8.0), 13.0)
            for variant in ("B", "C"):
                try:
                    video_path = self.video.generate_voice_duty(
                        member, slot, seed, out_video, text, situation,
                        Path(voice_wav), variant, duration, speak)
                    self.result.setdefault("voice_variant", {})[slot] = variant
                    print(f"duty voice: {slot} rendered with variant "
                          f"{variant}", flush=True)
                    break
                except Exception as e:
                    print(f"duty voice variant {variant} failed for "
                          f"{slot}: {e}", flush=True)
                    video_path = None
        if self.video is not None and video_path is None:
            # The video speaks the line itself (H3 native audio), so
            # VOICEVOX is only the fallback for when there is no video.
            try:
                video_path = self.video.generate(
                    member, slot, seed, out_video,
                    speech=text, weather=self.weather if slot == "morning" else None,
                    duration=10, situation=situation)
            except Exception as e:
                print(f"video failed for {slot} duty, falling back to voice: {e}")
                video_path = None
        if video_path:
            # House BGM under the greeting (2026-12-23, るる:
            # the model's small environmental sounds may go;
            # Luna's own music comes in). Morning pattern in
            # the morning, night pattern in the evening, ducked
            # under her voice. Failure keeps the rendered cut —
            # BGM never blocks a greeting.
            try:
                import bgm as bgm_mod
                pattern = "朝" if slot == "morning" else "夜"
                bgm_video = (Path(video_path).parent
                             / f"{Path(video_path).stem}-bgm.mp4")
                if bgm_mod.lay_under_video(
                        video_path, pattern, bgm_video,
                        self.out_dir / "bgm",
                        voice_wav=voice_wav or None,
                        use_video_audio=not voice_wav,
                        volume=0.42):
                    video_path = bgm_video
                    self.result.setdefault("bgm", {})[slot] = pattern
            except Exception as e:
                print(f"duty bgm failed for {slot}: {e}", flush=True)
            self.result.setdefault("video", {})[slot] = str(video_path)
        if video_path is None:
            # Voice-only greeting: the prepared Irodori wav is the
            # member's own voice, so it goes out as-is before
            # VOICEVOX is even considered (2027-01-01 fix: on
            # 2026-12-31 evening the video render could not reach
            # ComfyUI and Sirius greeted in VOICEVOX instead of
            # her own voice). VOICEVOX stays the fallback for when
            # no wav was prepared; members without a VOICEVOX
            # speaker id post text only, as before.
            if voice_wav and Path(voice_wav).exists():
                voice_path = voice_wav
                self.result.setdefault("voice", {})[slot] = str(voice_path)
                print(f"duty voice: {slot} posted voice-only "
                      f"(prepared wav)", flush=True)
            elif self.voice is not None:
                voice_path = self.voice.synthesize(
                    member["id"], text,
                    self.out_dir / "voice" / f"{self.date.isoformat()}-{slot}.wav")
                if voice_path:
                    self.result.setdefault("voice", {})[slot] = str(voice_path)
        self.poster.post("duty", member["name"], text, file_path=video_path or voice_path)

    def _release(self):
        if self.llm_release is not None:
            self.llm_release()

    def _release_slot(self):
        """End of the solo/pair slot: hand back the house model's
        VRAM as usual, and unload the slot's own model too, so the
        diary that follows loads the house model into a free GPU."""
        self._release()
        if self.solopair_llm is not None:
            try:
                self.solopair_llm.release()
            except Exception:
                pass

    def morning(self):
        member = duty_member(self.date, "morning")
        prompt = self._duty_prompt("morning")
        if prompt:
            # Luna directed today's greeting: her line, verbatim,
            # and her staging where she gave it.
            text = prompt["line"]
            situation = {k: prompt.get(k)
                         for k in ("scene", "mood", "closing")}
            voice_wav = prompt.get("voice_path")
        else:
            voice_wav = None
            # No direction today: the deterministic composition.
            # Plain on purpose — the fallback must never produce a
            # line that sounds strange standing alone, and it never
            # carries a diary fragment (2026-12-09).
            text = compose(member, "morning", self._weather_text(), None)
            situation = None
        self._release()  # hand VRAM to the video render that follows
        self._duty_with_media(member, "morning", text, situation, voice_wav)
        self.result["morning"] = text
        self.record({"minutes": MORNING_MINUTES, "member": member["name"],
                            "topic": "朝の当番", "quote": text})

    def _fallback_living_seed(self) -> dict | None:
        """The non-share floor: yesterday's diary seed, else the
        weekly theme. Resolved once."""
        if not self._fallback_resolved:
            self._fallback_resolved = True
            self._fallback_seed = self.seed
            if self._fallback_seed is None and self.topic_seed_loader is not None:
                try:
                    self._fallback_seed = self.topic_seed_loader()
                except Exception:
                    self._fallback_seed = None
        return self._fallback_seed

    def _effective_living_seed(self) -> dict | None:
        if self._living_seed is None:
            share_seed = None
            if self.share_seed_loader is not None:
                try:
                    share_seed = self.share_seed_loader()
                except Exception:
                    share_seed = None
            self._share_seed = share_seed
            self._living_seed = share_seed or self._fallback_living_seed()
            if share_seed:
                self.record({
                    "minutes": MORNING_MINUTES + 30,
                    "member": share_seed["sourceMember"],
                    "topic": share_seed["topic"],
                    "quote": share_seed["quote"]})
        current = self._living_seed
        # A share takes the first cluster only (2026-12-17: the
        # same vlog topic ran at 10:30 and 12:30 with near-identical
        # openings). Later clusters fall to the diary seed / weekly
        # theme when one exists; with no alternative the share
        # continues rather than leaving the room silent.
        if (self._living_count >= 1 and self._share_seed is not None
                and current is self._share_seed):
            fallback = self._fallback_living_seed()
            if fallback and fallback["topic"] != self._share_seed["topic"]:
                current = fallback
        # The day's last cluster may return to a related past topic.
        # "Related" must not mean "the same topic in other words":
        # a past variant of today's own topic (a shared >=3-char
        # run) is the same conversation, not a return visit.
        if (self._living_count == len(LIVING_TIMES) - 1
                and self.related_seed and current
                and self.related_seed["topic"] != current["topic"]
                and cycle._shared_run(self.related_seed["topic"],
                                      current["topic"]) < 3):
            return self.related_seed
        return current

    def living(self, cluster_order: list[str] | None = None):
        seed = self._effective_living_seed()
        idx = min(self._living_count, len(LIVING_TIMES) - 1)
        self._living_count += 1
        if not seed:
            return
        if self.related_seed is not None and seed is self.related_seed:
            self._related_used = True
        # A signpost first: the conversation runs in the present
        # progressive, so a glance should still be able to tell what
        # is being talked about — the header names the topic, and a
        # one-line explanation (composed by code from the seed's own
        # material, never a new generation) says which thing it is.
        # The explanation is an introduction, though: it is posted
        # only when the topic changes. Re-posting the same
        # first-person sentence at every cluster read as Luna
        # repeating her own remark verbatim all day (2026-12-07).
        if seed.get("kind") == "vlog-share":
            header = f"―― 「{seed['topic']}」の話 ――"
        else:
            header = f"―― {seed['sourceMember']}の「{seed['topic']}」の話 ――"
        if seed["topic"] != self._signposted_topic:
            about = seed.get("about") or cycle.about_for_seed(seed)
            if about:
                header += f"\n{about}"
            self._signposted_topic = seed["topic"]
        self.poster.post("living", "リビング", header)
        posted = {"n": 0}

        def on_line(t):
            if posted["n"] > 0 and self.line_gap_minutes and self.sleeper:
                self.sleeper(self.line_gap_minutes())
            posted["n"] += 1
            self.poster.post("living", t["name"], t["text"])

        transcript, pool_line = run_session(
            seed, cluster_order or cluster_order_for(seed, self.date, idx),
            self.llm, on_line=on_line)
        self.result["session"] = transcript
        self.result["pool_line"] = pool_line
        if transcript:
            closing = next(
                (t for t in reversed(transcript)
                 if t["name"] == seed["sourceMember"]), transcript[-1])
            self.record({
                "minutes": LIVING_TIMES[idx], "member": seed["sourceMember"],
                "topic": seed["topic"], "quote": closing["text"], "open": True})
        self._release()

    def mochiyori(self):
        """The new living room (from 2026-12-22): one sitting a
        day, the anchor brings her own time, two respond, the
        anchor receives what changed (mochiyori.py). The closing
        line joins the day's events and the ledger, so the change
        — not the log — reaches tomorrow."""
        import mochiyori as _m
        seed = self._solopair_seed()
        if not seed:
            return
        anchor = _m.anchor_for(self.date)
        llm = self.mochiyori_llm or self.llm
        header = f"―― 持ち寄り：{anchor['name']} ――"
        about = seed.get("about") or cycle.about_for_seed(seed)
        if about:
            header += f"\n{about}"
        quiet = _m.ask_pass(llm, anchor, seed)
        self.poster.post("living", "リビング", header)
        if quiet is not None:
            self.poster.post("living", anchor["name"], quiet)
            self.record({"minutes": _m.SLOT_MINUTES,
                         "member": anchor["name"],
                         "topic": seed["topic"], "quote": quiet})
            self.result["mochiyori"] = {"anchor": anchor["id"],
                                        "quiet": True}
            self._release_mochiyori()
            return
        posted = {"n": 0}

        def on_line(t):
            if posted["n"] > 0 and self.line_gap_minutes and self.sleeper:
                self.sleeper(self.line_gap_minutes())
            posted["n"] += 1
            self.poster.post("living", t["name"], t["text"])

        transcript = _m.run_mochiyori(seed, self.date, llm, on_line=on_line)
        if transcript:
            closing = transcript[-1]
            self.record({"minutes": _m.SLOT_MINUTES,
                         "member": anchor["name"],
                         "topic": seed["topic"],
                         "quote": closing["text"], "open": True})
            # The remaining question rides the ledger to tomorrow,
            # in the anchor's own closing words.
            cycle.update_ledger(
                self.out_dir, self.date,
                [{"topic": seed["topic"],
                  "sourceMember": anchor["name"],
                  "quote": closing["text"],
                  "note": "持ち寄りの締めで受け取った変化と、残った問い"}],
                set(), None)
        self.result["mochiyori"] = {"anchor": anchor["id"],
                                    "quiet": False,
                                    "lines": len(transcript)}
        self._release_mochiyori()

    def _release_mochiyori(self):
        self._release()
        if self.mochiyori_llm is not None:
            try:
                self.mochiyori_llm.release()
            except Exception:
                pass

    def solo(self):
        """Daily solo (from 2026-12-22): one sister advances her
        own thread a little and receives the result back into it
        (threads.py). Not presentation preparation."""
        import threads as _t
        member = _t.solo_member_for(self.date)
        thread = _t.load_thread(self.out_dir, member)
        llm = self.mochiyori_llm or self.llm
        header = f"―― ソロの時間：{member['name']} ――"
        quiet = _t.ask_pass(llm, member, thread)
        self.poster.post("living", "リビング", header)
        if quiet is not None:
            self.poster.post("living", member["name"], quiet)
            self.record({"minutes": _t.SLOT_MINUTES,
                         "member": member["name"],
                         "topic": thread["question"], "quote": quiet})
            self.result["solo"] = {"member": member["id"], "quiet": True}
            self._release_mochiyori()
            return
        posted = {"n": 0}

        def on_line(t):
            if posted["n"] > 0 and self.line_gap_minutes and self.sleeper:
                self.sleeper(self.line_gap_minutes())
            posted["n"] += 1
            self.poster.post("living", t["name"], t["text"])

        transcript, thread = _t.run_solo(llm, member, thread,
                                         self.date, on_line=on_line)
        _t.save_thread(self.out_dir, thread)
        if transcript:
            self.record({"minutes": _t.SLOT_MINUTES,
                         "member": member["name"],
                         "topic": thread["question"],
                         "quote": transcript[-1]["text"], "open": True})
        self.result["solo"] = {"member": member["id"], "quiet": False,
                               "lines": len(transcript)}
        self._release_mochiyori()

    def evening(self):
        member = duty_member(self.date, "evening")
        prompt = self._duty_prompt("evening")
        if prompt:
            text = prompt["line"]
            situation = {k: prompt.get(k)
                         for k in ("scene", "mood", "closing")}
            voice_wav = prompt.get("voice_path")
        else:
            text = compose(member, "evening", "", None)
            situation = None
            voice_wav = None
        self._release()  # hand VRAM to the video render that follows
        self._duty_with_media(member, "evening", text, situation, voice_wav)
        self.result["evening"] = text
        self.record({"minutes": EVENING_MINUTES, "member": member["name"],
                            "topic": "夜の当番", "quote": text})

    def _solopair_seed(self) -> dict | None:
        """The seed wheel for the solo slot: share > yesterday's
        diary seed > weekly theme > a related past topic. Mirrors
        the living room's resolution without touching its state."""
        share_seed = None
        if self.share_seed_loader is not None:
            try:
                share_seed = self.share_seed_loader()
            except Exception:
                share_seed = None
        seed = share_seed or self.seed
        if seed is None and self.topic_seed_loader is not None:
            try:
                seed = self.topic_seed_loader()
            except Exception:
                seed = None
        return seed or self.related_seed

    def solo_pair(self):
        """The trial slot (see solopair.py): one solo or pair
        sitting in the window before the diary, so what is said
        there can seep into tonight's diary through the day's
        event pool. Inert outside the trial window. The living
        room's own clusters are untouched — this is an addition,
        and its thread returns to the room through the ledger."""
        import schedule as _sched
        import solopair as _sp
        if not _sp.in_trial(self.date) \
                and _sched.SOLOPAIR_AFTER_TRIAL != "separate":
            return
        duty = duty_member(self.date, "evening")
        entries: list[dict] = []
        if self.ledger_loader is not None:
            try:
                entries = self.ledger_loader() or []
            except Exception:
                entries = []
        plan = _sp.plan_for(self.date, duty["id"], entries)
        if plan is None:
            return
        if plan["kind"] == "pair":
            seed = _sp.thread_seed(plan["thread"])
        else:
            seed = self._solopair_seed()
        if not seed:
            return  # no topic anywhere on the wheel: a quiet day
        anchor = plan["member"]
        if plan["kind"] == "pair":
            header = (f"―― ペアの時間：{anchor['name']} × "
                      f"{plan['partner']['name']} ――")
        else:
            header = f"―― ソロの時間：{anchor['name']} ――"
        about = seed.get("about") or cycle.about_for_seed(seed)
        if about:
            header += f"\n{about}"
        llm = self.solopair_llm or self.llm
        quiet = _sp.ask_mood(llm, anchor, seed, plan["kind"])
        self.poster.post("living", "リビング", header)
        if quiet is not None:
            # The pass right: her one line is the whole slot, and
            # it reaches the diary like any other word of the day.
            # A pair thread is NOT spent by a passed evening.
            self.poster.post("living", anchor["name"], quiet)
            self.record({"minutes": _sp.SLOT_MINUTES,
                         "member": anchor["name"],
                         "topic": seed["topic"], "quote": quiet})
            self.result["solo_pair"] = {"kind": plan["kind"], "quiet": True}
            self._release_slot()
            return
        posted = {"n": 0}

        def on_line(t):
            if posted["n"] > 0 and self.line_gap_minutes and self.sleeper:
                self.sleeper(self.line_gap_minutes())
            posted["n"] += 1
            self.poster.post("living", t["name"], t["text"])

        if plan["kind"] == "pair":
            transcript, _pool = run_session(
                seed, _sp.pair_order(plan), llm, on_line=on_line)
            if transcript:
                self._pair_topic = seed["topic"]
        else:
            transcript = _sp.run_solo(seed, anchor, llm, on_line=on_line)
        if transcript:
            self.record({"minutes": _sp.SLOT_MINUTES,
                         "member": anchor["name"],
                         "topic": seed["topic"],
                         "quote": transcript[-1]["text"], "open": True})
        self.result["solo_pair"] = {"kind": plan["kind"], "quiet": False,
                                    "lines": len(transcript)}
        self._release_slot()

    def diary(self, site_export_path: Path | None = None):
        writer = writer_for(self.date)
        cached = getattr(self, "_diary_cache", None)
        if cached is not None:
            meta, md, structure = cached
            return self._post_diary(writer, meta, md, structure,
                                    site_export_path)
        consumed = {(s or {}).get("topic") for s in
                    (self.seed, self._living_seed, self.related_seed)}
        consumed.discard(None)
        consumed.discard("")
        structure, _ = build_diary(
            self.date, self.events,
            consumed_topics=consumed or None)
        meta, md = diary_prose(self.llm, writer, self.date, self.events, structure,
                               yesterday_seed=self.seed)
        self._release()
        self._diary_cache = (meta, md, structure)
        return self._post_diary(writer, meta, md, structure,
                                site_export_path)

    def _post_diary(self, writer, meta, md, structure,
                    site_export_path=None):
        thread = meta.get("thread") or {}
        # The Discord post carries the diary itself — the sections
        # written from the day's events and words — not only the
        # title and the (site-facing) excerpt. The excerpt stays
        # with the site entry; a reader of #日記 meets the day.
        body = md.split("\n", 1)[1].strip() if "\n" in md else md
        diary_post = f"{meta['title']}\n\n{body}"
        if thread:
            diary_post += (f"\n\n―― いまの話 ――\n前提: {thread['premise']}"
                           f"\n今日の進み: {thread['progress']}"
                           f"\n残っている問い: {thread['question']}")
        # Idempotent posting (2026-12-20): the generated diary is
        # saved before the first chunk goes out, and each posted
        # chunk is marked. A 429 mid-post retries only the
        # remaining chunks of the SAME text — never a regeneration,
        # never a double post.
        from llm import is_thinking_leak
        if is_thinking_leak(diary_post):
            # Still broken after the gate: tonight is a gap, said
            # out loud in the work channel, never filled by force.
            self.poster.post(
                "work", "ルナ",
                "今日の日記は、生成が壊れていたので出していないよ。"
                "欠けとして記録してね。")
            raise RuntimeError("diary generation broken (thinking leak)")
        chunks = split_post(diary_post) if len(diary_post) > 1950 \
            else [diary_post]
        post_state_path = (self.out_dir
                           / f"diary-posted-{self.date.isoformat()}.json")
        posted_chunks = 0
        try:
            saved = json.loads(post_state_path.read_text(encoding="utf-8"))
            if saved.get("text") == diary_post:
                posted_chunks = int(saved.get("posted", 0))
        except Exception:
            pass
        for chunk in chunks[posted_chunks:]:
            self.poster.post("diary", writer["name"], chunk)
            posted_chunks += 1
            post_state_path.write_text(json.dumps(
                {"text": diary_post, "posted": posted_chunks},
                ensure_ascii=False), encoding="utf-8")
        self.result["diary"] = meta
        (self.out_dir / f"diary-{self.date.isoformat()}.md").write_text(md, encoding="utf-8")
        (self.out_dir / f"diary-{self.date.isoformat()}.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        if site_export_path is not None:
            existing = (json.loads(site_export_path.read_text(encoding="utf-8"))
                        if site_export_path.exists() else None)
            site = merge(existing, build_entry(meta, md))
            (self.out_dir / "diary-site.json").write_text(
                json.dumps(site, ensure_ascii=False, indent=1), encoding="utf-8")
        self.result["seed"] = meta["seed"]
        # Close the cycle: tonight's diary leaves tomorrow's seed
        # and joins the archive its future topics may resurface from.
        cycle.save_seed(self.out_dir, meta["seed"])
        cycle.append_archive(self.out_dir, meta)
        # The open-threads ledger rides on the diary: threads this
        # day was actually handed (the morning seed, the living
        # topic, a related thread the last cluster truly visited)
        # are spent, and tonight's still-open threads beyond the
        # one seed.json carries are kept for a later return visit.
        handed = set()
        for s in (self.seed, self._living_seed):
            if s and s.get("topic"):
                handed.add(s["topic"])
        if self._related_used and self.related_seed \
                and self.related_seed.get("topic"):
            handed.add(self.related_seed["topic"])
        if self._pair_topic:
            # A pair slot that actually talked over a ledger thread
            # hands that thread to the day, like a return visit.
            handed.add(self._pair_topic)
        cycle.update_ledger(self.out_dir, self.date,
                            structure.get("openThreads") or [],
                            handed,
                            (structure.get("seed") or {}).get("topic"))


def run_day(llm, poster, date: datetime.date, weather: dict | None,
            yesterday_seed: dict | None, events: list[dict] | None = None,
            out_dir: Path = Path("out"), cluster_order: list[str] | None = None,
            site_export_path: Path | None = None, voice=None, video=None,
            share_seed_loader=None, related_seed: dict | None = None) -> dict:
    day = Day(llm, poster, date, weather, yesterday_seed, events, out_dir,
              voice=voice, video=video,
              share_seed_loader=share_seed_loader, related_seed=related_seed)
    day.morning()
    day.living(cluster_order)
    day.evening()
    day.diary(site_export_path)
    return day.result
