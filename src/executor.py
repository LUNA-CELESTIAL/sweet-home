"""Plan-driven executor: the missing middle between the scheduler's
rules and the day's parts.

Jobs carry a planned time (minutes from midnight). The executor
sleeps until each job's time, checks the thermal guard for skippable
heavy jobs, and runs jobs one at a time, in order. Duty jobs are
protected: they run even when hot. Video spacing is additionally
enforced inside the video client itself (pace), so no path — planned
or manual — can fire two videos back to back in real operation.

Clock, sleep and temperature are injected, so the whole day can be
verified in compressed time.
"""

from dataclasses import dataclass
from typing import Callable


@dataclass
class TimedJob:
    at: int  # minutes from midnight
    name: str
    fn: Callable[[], None]
    heavy: bool = False
    protected: bool = False  # duty: runs even when hot
    retries: int = 0  # extra attempts after a failure (diary: 1)
    retry_wait_minutes: float = 5


class Executor:
    def __init__(self, now_minutes: Callable[[], float], sleep_minutes: Callable[[float], None],
                 temp_c: Callable[[], float], temp_limit_c: float,
                 heavy_cooldown_minutes: float = 0,
                 idle_tick_minutes: float = 5, idle_margin_minutes: float = 15,
                 grace_minutes: float = 30):
        self.now = now_minutes
        self.sleep = sleep_minutes
        self.temp_c = temp_c
        self.temp_limit_c = temp_limit_c
        # Free-time work is checked throughout a wait, not once at
        # its start: the executor wakes every tick and offers the
        # gap to the idle hook (one piece per check). A piece only
        # starts when the margin still fits a render + cooldown
        # before the next planned job — the schedule is known and
        # the day is mostly empty, so there is no reason to sit on
        # idle time (Ruru's correction, 2026-11-25).
        self.idle_tick_minutes = idle_tick_minutes
        self.idle_margin_minutes = idle_margin_minutes
        # After a heavy job (video generation), let the machine and
        # the models settle before the next job — especially before
        # conversation generation, which reloads the LLM. Invisible
        # on a normal day (jobs sit hours apart); it only bites when
        # jobs would otherwise run back to back, e.g. after a restart.
        self.heavy_cooldown_minutes = heavy_cooldown_minutes
        # Jobs belong to their time slot (Ruru, 2026-11-26). A job
        # whose moment has passed by more than the grace is let go,
        # never caught up: after a restart the day continues from
        # the next slot instead of re-living the missed ones in a
        # burst — and a job that was started is recorded as started
        # (see on_start), so a restart mid-job does not re-run it
        # from the top either. Tonight's lesson: the 17:30 living
        # cluster re-ran on every restart, each run holding the
        # executor for ~20 minutes and starving everything else.
        self.grace_minutes = grace_minutes
        self.log: list[dict] = []

    def _wait_until(self, at: float, idle: Callable[[], bool] | None) -> None:
        """Sleep until `at`, in ticks, offering the gap to free-time
        work as it passes. One piece per check; a piece runs only
        while the margin before `at` still fits it. The final sleep
        lands exactly on `at`, so planned jobs start on time."""
        while True:
            remaining = at - self.now()
            if remaining <= 0:
                return
            if idle is not None and remaining >= self.idle_margin_minutes:
                try:
                    used = idle()
                except Exception:
                    used = False
                if used:
                    # Let things settle a tick before the next check
                    # (the video pace/cooldown live in the client too).
                    self.sleep(min(self.idle_tick_minutes,
                                   max(0.0, at - self.now())))
                    continue
            self.sleep(min(remaining, self.idle_tick_minutes)
                       if idle is not None else remaining)

    def run(self, jobs: list[TimedJob], skip: set[str] | None = None,
            on_done: Callable[[str], None] | None = None,
            on_start: Callable[[str], None] | None = None,
            paused: Callable[[], bool] | None = None,
            idle: Callable[[], bool] | None = None,
            on_fail: Callable[[str, Exception], None] | None = None) -> list[dict]:
        skip = skip or set()
        for job in sorted(jobs, key=lambda j: j.at):
            if job.name in skip:
                # Already done — or already started — before a
                # restart: a lived day is not re-lived. (The video
                # seed is per-date, so a re-run would even produce
                # the identical video.)
                self.log.append({"name": job.name, "action": "skipped (done)",
                                 "at": self.now()})
                print(f"job '{job.name}': skipped (already done or started)",
                      flush=True)
                continue
            self._wait_until(job.at, idle)
            if self.now() - job.at > self.grace_minutes:
                # Past its slot: let it go (and mark it done, so
                # nothing reconsiders it). Time manages the day;
                # a missed slot is a missed slot, honestly logged.
                self.log.append({"name": job.name, "action": "let go (past its time)",
                                 "at": self.now()})
                print(f"job '{job.name}': let go (past its time)", flush=True)
                if on_done is not None:
                    on_done(job.name)
                continue
            if paused is not None and paused():
                # Experiment mode, checked at the job's own moment:
                # the machine belongs to Ruru's own work right now.
                # The job is let go (and marked done, so lifting the
                # pause does not fire a catch-up burst later).
                self.log.append({"name": job.name, "action": "paused", "at": self.now()})
                print(f"job '{job.name}': let go (experiment mode / PAUSE)",
                      flush=True)
                if on_done is not None:
                    on_done(job.name)
                continue
            if job.heavy and not job.protected and self.temp_c() >= self.temp_limit_c:
                self.log.append({"name": job.name, "action": "dropped",
                                 "note": "thermal guard", "at": self.now()})
                print(f"job '{job.name}': dropped (thermal guard)", flush=True)
                continue
            print(f"job '{job.name}': starting", flush=True)
            if on_start is not None:
                # Recorded BEFORE the work: if the house dies or is
                # restarted mid-job, the next boot skips this job
                # instead of re-running it from the top.
                on_start(job.name)
            # A job's failure must never take the house down with
            # it (2026-11-29): the 2026-11-28 diary died on a
            # 300-second LLM timeout, the exception escaped run()
            # and killed the process, and the started-record then
            # skipped the diary on every later boot — the day
            # "completed" with no diary and no word about it. Jobs
            # now fail in place: log it, retry if the job allows,
            # report via on_fail, and the day goes on.
            failed_exc: Exception | None = None
            attempts = 0
            while True:
                try:
                    job.fn()
                    failed_exc = None
                    break
                except Exception as exc:  # the guard is the point
                    attempts += 1
                    failed_exc = exc
                    if attempts <= job.retries:
                        print(f"job '{job.name}': failed (attempt "
                              f"{attempts}: {exc!r}) — retrying in "
                              f"{job.retry_wait_minutes:g} min", flush=True)
                        self.log.append({"name": job.name, "action": "retry",
                                         "attempt": attempts, "at": self.now()})
                        self.sleep(job.retry_wait_minutes)
                        continue
                    break
            if failed_exc is not None:
                self.log.append({"name": job.name, "action": "failed",
                                 "error": repr(failed_exc), "at": self.now()})
                print(f"job '{job.name}': FAILED ({failed_exc!r})", flush=True)
                if on_fail is not None:
                    try:
                        on_fail(job.name, failed_exc)
                    except Exception:
                        pass
                continue
            self.log.append({"name": job.name, "action": "run", "at": self.now()})
            print(f"job '{job.name}': done", flush=True)
            if on_done is not None:
                on_done(job.name)
            if job.heavy and self.heavy_cooldown_minutes > 0:
                self.sleep(self.heavy_cooldown_minutes)
                self.log.append({"name": job.name, "action": "cooldown",
                                 "minutes": self.heavy_cooldown_minutes,
                                 "at": self.now()})
        return self.log


def day_jobs(day, site_export_path=None) -> list[TimedJob]:
    """The day shape, by date (schedule.py, Ruru 2026-12-20):
    2026-12-21 maintenance — morning duty only. From 2026-12-22
    the living room is one mochiyori sitting at 14:30. Before
    that, the three-cluster shape. Duty video rides inside the
    duty jobs (heavy + protected)."""
    import schedule as _sched
    morning = TimedJob(9 * 60 + 30, "morning duty", day.morning,
                       heavy=True, protected=True)
    if _sched.is_maintenance(day.date):
        # A closing marker keeps the executor offering free time
        # all day, so the model-trial exception can actually run
        # after the morning duty instead of the house sleeping
        # to midnight.
        return [morning,
                TimedJob(21 * 60 + 30, "maintenance close",
                         lambda: print("maintenance day: closing",
                                       flush=True))]
    evening = TimedJob(20 * 60, "evening duty", day.evening,
                       heavy=True, protected=True)
    diary = TimedJob(21 * 60 + 30, "diary",
                     lambda: day.diary(site_export_path), retries=1)
    if _sched.is_new_form(day.date):
        jobs = [morning,
                TimedJob(_sched.MOCHIYORI_MINUTES, "mochiyori",
                         lambda: day.mochiyori()),
                evening]
        if _sched.SOLOPAIR_AFTER_TRIAL == "separate":
            jobs.append(TimedJob(20 * 60 + 45, "solo/pair",
                                 lambda: day.solo_pair()))
        jobs.append(diary)
        return jobs
    return [
        morning,
        TimedJob(10 * 60 + 30, "living 1", lambda: day.living()),
        TimedJob(12 * 60 + 30, "living 2", lambda: day.living()),
        TimedJob(14 * 60 + 30, "living 3", lambda: day.living()),
        evening,
        # The solo/pair trial slot (2026-12-07..12-20, solopair.py):
        # in the window before the diary, inert outside the trial.
        TimedJob(20 * 60 + 45, "solo/pair", lambda: day.solo_pair()),
        diary,
    ]
