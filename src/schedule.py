"""Day-shape switches (Ruru's decision, 2026-12-20).

2026-12-21 is a maintenance day: morning duty only, everything
else rests, and the Glimmer model trial is the one exception
that may pass through the experiment lane. It is a day for
thinking about the new shape of the day, not for starting it.

The mochiyori (bring-and-share) living room is a candidate
skeleton only (Ruru's correction, 2026-12-20 night): it must
NOT start automatically on 2026-12-22. NEW_FORM_START stays
None until Ruru and Luna settle the final form and a fresh
implementation instruction sets it. Until then the house runs
the current production shape.

Two choices are deliberately left as switches, to be set by the
2026-12-21 judgment with Ruru — implementation must not decide
them first:
- MOCHIYORI_MODEL: None = the house model (current production).
  Set an Ollama tag to run the sitting on another model.
- SOLOPAIR_AFTER_TRIAL: the trial ended 2026-12-20. "off"
  (current production: no slot), "folded" (no slot; the
  mochiyori anchor rotation carries it), or "separate" (the
  20:45 slot continues daily on solopair.MODEL).
"""

import datetime

MAINTENANCE_DATE = datetime.date(2026, 12, 21)
NEW_FORM_START: datetime.date | None = None  # set only by a fresh decision
MOCHIYORI_MINUTES = 14 * 60 + 30

MOCHIYORI_MODEL: str | None = None
SOLOPAIR_AFTER_TRIAL = "off"


def is_maintenance(date: datetime.date) -> bool:
    return date == MAINTENANCE_DATE


def is_new_form(date: datetime.date) -> bool:
    return NEW_FORM_START is not None and date >= NEW_FORM_START


def job_minutes(date: datetime.date) -> tuple[int, ...]:
    """The day's fixed job times, for gates that must finish
    before the next one (model trial headroom)."""
    if is_maintenance(date):
        return (9 * 60 + 30,)
    if is_new_form(date):
        times = [9 * 60 + 30, MOCHIYORI_MINUTES, 20 * 60, 21 * 60 + 30]
        if SOLOPAIR_AFTER_TRIAL == "separate":
            times.insert(3, 20 * 60 + 45)
        return tuple(times)
    return (9 * 60 + 30, 10 * 60 + 30, 12 * 60 + 30,
            14 * 60 + 30, 20 * 60, 20 * 60 + 45, 21 * 60 + 30)
