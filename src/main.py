"""sweet-home resident entry point.

Modes:
  --once   run today's full day once, back to back (verification)
  --serve  plan-driven operation: morning duty 09:30, living clusters
           10:30 / 14:30 / 17:30, evening duty 20:00, diary 21:30,
           with video pacing and the thermal guard active

Safety: live posting requires RUN_MODE=live AND no placeholder
values in the required env keys; otherwise the ConsolePoster is
used and nothing leaves the machine.
"""

import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import check_live_ready, load_env  # noqa: E402
from day import Day, run_day  # noqa: E402
import solopair  # noqa: E402
from executor import Executor, day_jobs  # noqa: E402
from llm import OllamaClient  # noqa: E402
from poster import ConsolePoster, DiscordPoster  # noqa: E402
from video import ComfyUIClient  # noqa: E402
from voice import VoicevoxClient, speaker_ids_from_config  # noqa: E402
from weather import fetch_today  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def house_tz(cfg: dict):
    """The house lives in one timezone. Containers default to UTC, so
    never trust naive local time: resolve TZ_NAME (default Asia/Tokyo)
    explicitly, with a fixed-offset fallback if tzdata is missing."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    name = cfg.get("TZ_NAME", "Asia/Tokyo")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == "Asia/Tokyo":
            return datetime.timezone(datetime.timedelta(hours=9), name)
        raise

DEMO_SEED = {
    "topic": "Pingツール", "sourceMember": "ステラ",
    "quote": "機能の数だけ手を出すのではなく、静かな回線の中で本当に必要なものを選ぶ目配り",
    "note": "ステラのPingツールの話、途中で終わっていたのが気になってる。",
}
DEMO_EVENTS = [
    {"minutes": 9 * 60, "member": "こはく", "topic": "朝の当番"},
    {"minutes": 10 * 60 + 30, "member": "スピカ", "topic": "Pingツールの続き", "open": True,
     "quote": "実際に小さなパケットを放って、どの往復だけが返るか測ってみようかな"},
    {"minutes": 15 * 60, "member": "ルナ", "topic": "実生成の会話が初めて成立した", "kind": "home"},
]


def load_config() -> dict | None:
    """Config from the .env file when present; otherwise from the
    process environment (docker compose env_file injects values that
    way, and the .env file itself is never copied into the image)."""
    env_path = ROOT / ".env"
    cfg: dict[str, str] = {}
    if env_path.exists():
        cfg.update(load_env(env_path))
    cfg.update({k: v for k, v in os.environ.items()
                if k.isupper() and (k in cfg or "_" in k)})
    if "OLLAMA_MODEL" not in cfg and "RUN_MODE" not in cfg:
        return None
    return cfg


def build_runtime(cfg: dict):
    problems = check_live_ready(cfg)
    live = cfg.get("RUN_MODE") == "live" and not problems
    if cfg.get("RUN_MODE") == "live" and problems:
        print(f"RUN_MODE=live but not ready, falling back to offline: {problems}")
    llm = OllamaClient(cfg.get("OLLAMA_BASE_URL", "http://localhost:11434"),
                       cfg.get("OLLAMA_MODEL", ""))
    if live:
        ids = {"duty": cfg["DISCORD_CHANNEL_DUTY_ID"], "living": cfg["DISCORD_CHANNEL_LIVING_ID"],
               "vlog": cfg["DISCORD_CHANNEL_VLOG_ID"], "diary": cfg["DISCORD_CHANNEL_DIARY_ID"],
               "work": cfg["DISCORD_CHANNEL_WORK_ID"]}
        return DiscordPoster(cfg["DISCORD_BOT_TOKEN"], ids), llm, True
    return ConsolePoster(), llm, False


def print_queue_inventory(out_dir: Path) -> None:
    """What free-time work is waiting, read from the request files
    themselves — so right after a restart the log shows whether the
    queue survived and what will run in the next gap."""
    try:
        import experiment as _exp
        import vlog as _vlog
        exp_titles = []
        for p in _exp.pending_requests(out_dir):
            try:
                exp_titles.append(json.loads(
                    p.read_text(encoding="utf-8")).get("note", p.stem))
            except Exception:
                exp_titles.append(p.stem)
        print(f"queue: experiments pending={len(exp_titles)} {exp_titles}",
              flush=True)
        for state in ("pending", "previewed", "memo_ready", "edited"):
            titles = [r.get("title", "?")
                      for _, r in _vlog.requests_by_state(out_dir, state)]
            if titles:
                print(f"queue: vlog {state}={len(titles)} {titles}", flush=True)
    except Exception as e:
        print(f"queue: inventory failed: {e}", flush=True)


def _start_discord_watchers_once(cfg: dict, poster, TZ) -> None:
    """Start every Discord watcher. The first two calls fetch the bot
    and guild ids the watchers need to know whose posts count."""
    import threading
    import urllib.request as _u
    from control import DiscordControl

    def _get(path):
        req = _u.Request(f"https://discord.com/api/v10{path}",
                         headers={"Authorization": poster.token,
                                  "User-Agent": "sweet-home/0.1"})
        with _u.urlopen(req, timeout=30) as res:
            return json.loads(res.read())

    me = _get("/users/@me")
    guild = _get(f"/guilds/{cfg['DISCORD_GUILD_ID']}")
    allowed = {str(guild["owner_id"]), str(me["id"])}
    control = DiscordControl(
        cfg["DISCORD_BOT_TOKEN"], cfg["DISCORD_CHANNEL_WORK_ID"],
        ROOT / "out" / "PAUSE", poster,
        ROOT / "out" / "control-state.json", allowed)
    threading.Thread(target=control.run_forever, daemon=True).start()
    print("discord control: listening in the work channel", flush=True)
    from shares import SharesWatcher
    watcher = SharesWatcher(
        cfg["DISCORD_BOT_TOKEN"],
        [cfg["DISCORD_CHANNEL_LIVING_ID"], cfg["DISCORD_CHANNEL_VLOG_ID"]],
        str(guild["owner_id"]), ROOT / "out",
        ROOT / "out" / "shares-state.json", TZ)
    threading.Thread(target=watcher.run_forever, daemon=True).start()
    print("shares watcher: listening in living/vlog", flush=True)
    from experiment import ExperimentWatcher
    exp_watcher = ExperimentWatcher(
        cfg["DISCORD_BOT_TOKEN"], cfg["DISCORD_CHANNEL_WORK_ID"],
        ROOT / "out", ROOT / "out" / "experiment-state.json", allowed)
    threading.Thread(target=exp_watcher.run_forever, daemon=True).start()
    print("experiment watcher: listening in the work channel", flush=True)
    from vlog import VlogWatcher
    vlog_watcher = VlogWatcher(
        cfg["DISCORD_BOT_TOKEN"], cfg["DISCORD_CHANNEL_WORK_ID"],
        ROOT / "out", ROOT / "out" / "vlog-state.json", allowed)
    threading.Thread(target=vlog_watcher.run_forever, daemon=True).start()
    print("vlog watcher: listening in the work channel", flush=True)
    from dutyprompt import DutyPromptWatcher
    duty_watcher = DutyPromptWatcher(
        cfg["DISCORD_BOT_TOKEN"], cfg["DISCORD_CHANNEL_WORK_ID"],
        ROOT / "out", ROOT / "out" / "dutyprompt-state.json", allowed)
    threading.Thread(target=duty_watcher.run_forever, daemon=True).start()
    print("duty prompt watcher: listening in the work channel", flush=True)


def start_discord_watchers(cfg: dict, poster, TZ, setup=None,
                           sleep=time.sleep, retry_seconds: int = 60) -> bool:
    """Start the watchers, retrying while Discord is unreachable.

    2026-12-26: the house booted before DNS was ready, the id fetch
    failed, and every watcher silently never started — duty still
    ran, but vlog requests sat unpicked for hours. A network failure
    at boot is transient, so keep trying once a minute; the watchers
    catch up from their saved last_seen once they are up. A
    non-network failure (bad config) will not heal, so report it and
    stop instead of looping."""
    setup = setup or _start_discord_watchers_once
    attempt = 0
    while True:
        attempt += 1
        try:
            setup(cfg, poster, TZ)
        except OSError as e:
            if attempt == 1:
                print(f"discord watchers unavailable (house continues, "
                      f"retrying every {retry_seconds}s): {e}", flush=True)
            sleep(retry_seconds)
            continue
        except Exception as e:
            print(f"discord watchers unavailable (house continues): {e}",
                  flush=True)
            return False
        if attempt > 1:
            print(f"discord watchers: listening after {attempt} attempts",
                  flush=True)
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--serve", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    if cfg is None:
        print("No config found: no .env file and no environment variables. "
              "cp .env.example .env (for docker compose, env_file also works).")
        return
    poster, llm, live = build_runtime(cfg)
    ids = speaker_ids_from_config(cfg)
    voice = (VoicevoxClient(cfg.get("VOICEVOX_BASE_URL", "http://localhost:50021"), ids)
             if ids else None)
    video = None
    wf = cfg.get("COMFYUI_WORKFLOW_PATH", "")
    if wf and not wf.startswith("（") and Path(wf).exists():
        video = ComfyUIClient(cfg.get("COMFYUI_BASE_URL", "http://localhost:8188"), wf)
    print(f"sweet-home starting (live={live}, voice={'on' if voice else 'off'}, "
          f"video={'on' if video else 'off'})")

    if args.once:
        run_day(llm, poster, datetime.date.today(),
                fetch_today(cfg.get("WEATHER_AREA_CODE", "130000")),
                DEMO_SEED, DEMO_EVENTS,
                ROOT / "out", site_export_path=ROOT / "export" / "diary.json",
                voice=voice, video=video)
        print("day complete")
        return

    if args.serve:
        TZ = house_tz(cfg)
        if live:
            # Discord-side watchers (pause control, shares, experiment,
            # vlog, duty prompts) run in their own thread so a slow or
            # unreachable Discord at boot never delays the house, and
            # start_discord_watchers retries until they are up.
            import threading
            threading.Thread(
                target=start_discord_watchers, args=(cfg, poster, TZ),
                daemon=True).start()
        # Plan-driven: each part of the day runs at its planned time,
        # heavy jobs keep their interval (enforced again inside the
        # video client), and the thermal guard can drop skippable
        # heavy work. Jobs whose time has already passed run at once,
        # so a mid-day start still completes the day.
        pace = int(cfg.get("VIDEO_MIN_INTERVAL_MINUTES", "30")) * 60
        if video is not None:
            video.pace_seconds = pace
            video.image_pace_seconds = \
                int(cfg.get("IMAGE_MIN_INTERVAL_MINUTES", "5")) * 60

        def now_minutes() -> float:
            n = datetime.datetime.now(TZ)
            return n.hour * 60 + n.minute + n.second / 60

        def temp_c() -> float:
            temps = []
            for zone in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
                try:
                    temps.append(int(zone.read_text().strip()) / 1000)
                except Exception:
                    pass
            return max(temps) if temps else 40.0

        def temp_detail() -> str:
            # Which zone is hottest, for abort reports: the limit
            # reads every zone, so the max alone hides which part
            # of the machine is actually hot (2026-12-21).
            best = None
            for zone in Path("/sys/class/thermal").glob("thermal_zone*"):
                try:
                    value = int((zone / "temp").read_text().strip()) / 1000
                    kind = (zone / "type").read_text().strip()
                except Exception:
                    continue
                if best is None or value > best[0]:
                    best = (value, zone.name, kind)
            if best is None:
                return "温度ゾーン不明"
            return f"{best[1]} {best[2]} {best[0]:.1f}℃"

        import json as _json
        import random as _random
        gap_lo = float(cfg.get("CHAT_POST_INTERVAL_MIN_MINUTES", "3"))
        gap_hi = float(cfg.get("CHAT_POST_INTERVAL_MAX_MINUTES", "3"))

        while True:
            today = datetime.datetime.now(TZ).date()
            state_path = ROOT / "out" / f"state-{today.isoformat()}.json"
            done: set[str] = set()
            started: set[str] = set()
            if state_path.exists():
                try:
                    _state = _json.loads(state_path.read_text(encoding="utf-8"))
                    done = set(_state.get("done", []))
                    started = set(_state.get("started", []))
                except Exception:
                    done, started = set(), set()

            def _save_state(_done=done, _started=started, _path=state_path):
                _path.parent.mkdir(parents=True, exist_ok=True)
                _path.write_text(_json.dumps(
                    {"done": sorted(_done), "started": sorted(_started)},
                    ensure_ascii=False), encoding="utf-8")

            def mark_done(name: str, _done=done):
                _done.add(name)
                _save_state()

            def mark_started(name: str, _started=started):
                # A started job is never re-run today, even if the
                # house died mid-job — time, not completion, is
                # what a restart respects (2026-11-26).
                _started.add(name)
                _save_state()

            import cycle as _cycle
            # No demo fallback in live mode: a day with no seed is
            # a quiet day (shares / a related topic may still fill
            # it), never a fictional one. The DEMO_SEED fixture's
            # Ping topic used to fall back in whenever seed.json
            # was absent, and the diary then handed it on — the
            # same topic talked about every day (found 2026-11-28).
            seed = _cycle.load_seed(ROOT / "out")
            archive = _cycle.load_archive(ROOT / "out")
            yesterday = (today - datetime.timedelta(days=1)).isoformat()
            related = _cycle.related_past_seed(
                archive, seed["topic"], {yesterday, today.isoformat()}) \
                if seed else None
            # An open thread from the ledger is a better return
            # visit than an archive string match: it is genuinely
            # unfinished and carries the speaker's own words.
            if seed:
                _ledger = _cycle.ledger_seed(
                    ROOT / "out", today, seed["topic"])
                if _ledger is not None:
                    related = _ledger

            def share_seed_loader(_today=today):
                shares = [s for s in _cycle.load_shares(
                    ROOT / "out", _today.isoformat())
                    if s.get("minutes", 0) > 9 * 60 + 30]
                return _cycle.share_to_seed(shares[-1]) if shares else None

            import topics as _topics
            import dutyprompt as _dutyprompt

            def topic_seed_loader(_today=today):
                return _topics.topic_seed_for(ROOT / "out", _today.isoformat())

            # The solo/pair trial slot runs on its own model
            # (solopair.MODEL, Ruru's decision 2026-12-08); the
            # client is only ever used by that one slot.
            slot_llm = OllamaClient(llm.base_url, solopair.MODEL)
            import schedule as _sched
            from llm import FallbackClient
            mochiyori_llm = (
                FallbackClient(
                    OllamaClient(llm.base_url, _sched.MOCHIYORI_MODEL,
                                 think=False, chat=True),
                    OllamaClient(llm.base_url, solopair.MODEL),
                    primary_min_tokens=2048)
                if _sched.MOCHIYORI_MODEL else None)
            day = Day(llm, poster, today,
                      fetch_today(cfg.get("WEATHER_AREA_CODE", "130000")),
                      seed, [],
                      ROOT / "out", voice=voice, video=video,
                      line_gap_minutes=lambda: _random.uniform(gap_lo, gap_hi),
                      sleeper=lambda m: time.sleep(m * 60),
                      llm_release=getattr(llm, "release", None),
                      solopair_llm=slot_llm,
                      share_seed_loader=share_seed_loader,
                      related_seed=related,
                      topic_seed_loader=topic_seed_loader,
                      ledger_loader=lambda: _cycle.load_ledger(
                          ROOT / "out", today),
                      duty_prompt_loader=lambda d, s: _dutyprompt.load_prompt(
                          ROOT / "out", d, s),
                      mochiyori_llm=mochiyori_llm)
            executor = Executor(now_minutes, lambda m: time.sleep(m * 60),
                                temp_c, float(cfg.get("GPU_TEMP_LIMIT_C", "85")),
                                heavy_cooldown_minutes=float(
                                    cfg.get("VIDEO_COOLDOWN_MINUTES", "10")),
                                grace_minutes=float(
                                    cfg.get("JOB_GRACE_MINUTES", "30")))

            idle_state = {"last": None}

            def idle_free_time() -> bool:
                # Free-time work, one piece per gap, under the same
                # promises: not while paused, not while hot. The
                # video client itself adds pace and queue-wait.
                # Order: experiments, then vlog edit + stage 2
                # (screening), then vlog stage 1 (render). The
                # screening side is light (voice + BGM mux, no
                # ComfyUI), while a render holds the executor
                # through its 30-minute pace wait — with renders
                # first, a steady stream of new requests starved
                # the screenings for hours (2027-01-01: takes
                # 341-344 waited while 342-344 rendered, and the
                # evening duty itself was pace-delayed).
                # The no-work outcomes are logged only when they
                # change, so the log shows state, not noise; pieces
                # that run log themselves in their own modules.
                def note(category: str, message: str | None = None):
                    if category != idle_state["last"]:
                        if message:
                            print(message, flush=True)
                        idle_state["last"] = category

                if (ROOT / "out" / "PAUSE").exists():
                    note("blocked-pause",
                         "free time: hands off (experiment mode / PAUSE)")
                    return False
                if video is None:
                    note("blocked-novid",
                         "free time: no video client — renders cannot run")
                    return False
                if temp_c() >= float(cfg.get("GPU_TEMP_LIMIT_C", "85")):
                    note("blocked-hot", "free time: too hot — holding off")
                    return False
                from experiment import run_pending
                trial_ctx = {
                    "ollama_base": cfg.get("OLLAMA_BASE_URL",
                                           "http://localhost:11434"),
                    "production_model": cfg.get("OLLAMA_MODEL", ""),
                    "comfy_base": cfg.get("COMFYUI_BASE_URL",
                                          "http://localhost:8188"),
                    "temp_c": temp_c,
                    "temp_detail": temp_detail,
                    "temp_limit": float(cfg.get("GPU_TEMP_LIMIT_C", "85")),
                    "now_minutes": now_minutes,
                    "date": today,
                }
                if run_pending(ROOT / "out", video, poster,
                               trial_ctx=trial_ctx):
                    idle_state["last"] = "ran"
                    return True
                import voicesupply as _vs
                import datetime as _dt
                if _vs.run_pending(
                        ROOT / "out", today.isoformat(),
                        (today + _dt.timedelta(days=1)).isoformat()):
                    idle_state["last"] = "ran"
                    return True
                import living_trigger as _lt
                if mochiyori_llm is not None and _lt.run_pending(
                        ROOT / "out", poster, mochiyori_llm, today):
                    idle_state["last"] = "ran"
                    return True
                if _sched.is_maintenance(today):
                    # Maintenance day (2026-12-21): the experiment
                    # lane above (model trial) is the one exception;
                    # vlog renders and screenings rest.
                    note("maintenance",
                         "free time: maintenance day — vlog resting")
                    return False
                import vlog as _vlog
                if _vlog.run_edit(ROOT / "out", poster):
                    idle_state["last"] = "ran"
                    return True
                event = _vlog.run_stage2(ROOT / "out", poster, today,
                                         int(now_minutes()))
                if event is not None:
                    day.record(event)
                    idle_state["last"] = "ran"
                    return True
                if _vlog.run_stage1(ROOT / "out", video, poster):
                    idle_state["last"] = "ran"
                    return True
                if _vlog.run_stagnation_check(ROOT / "out", poster):
                    idle_state["last"] = "ran"
                    return True
                note("none", "free time: nothing pending")
                return False

            def report_failure(name: str, exc: Exception):
                # A failed job is never silent (2026-11-29): the
                # work channel hears about it when it happens. The
                # 2026-11-28 diary vanished without a word because
                # nothing reported job failures anywhere.
                try:
                    poster.post("work", "ルナ",
                                f"ジョブ『{name}』が失敗したよ: {exc!r}\n"
                                "このジョブは今日は出ていない。ログを見てね。")
                except Exception:
                    pass

            print_queue_inventory(ROOT / "out")
            executor.run(day_jobs(day, site_export_path=ROOT / "export" / "diary.json"),
                         skip=done | started, on_done=mark_done,
                         on_start=mark_started,
                         paused=lambda: (ROOT / "out" / "PAUSE").exists(),
                         idle=idle_free_time,
                         on_fail=report_failure)
            print(f"day complete ({today})")
            # sleep to just past midnight, then build the next day
            now = datetime.datetime.now(TZ)
            nxt = (now + datetime.timedelta(days=1)).replace(hour=0, minute=5,
                                                             second=0, microsecond=0)
            time.sleep(max(60.0, (nxt - now).total_seconds()))


if __name__ == "__main__":
    main()
