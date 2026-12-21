"""Day-shape switches (Ruru's decision, 2026-12-20).

2026-12-21 is a maintenance day: morning duty only, everything
else rests, and the Glimmer model trial is the one exception
that may pass through the experiment lane. It is a day for
thinking about the new shape of the day, not for starting it.

Decided 2026-12-21: solo is where her own thread advances,
pair is where two relations move, mochiyori is where a thread
touches everyone. Daily: morning duty, one solo (14:30, same
model window), evening duty, diary. Mochiyori (~3/week) and
pair (~2/week) are triggered by Luna from the work channel
with a preview before posting — never timed jobs.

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
NEW_FORM_START: datetime.date | None = datetime.date(2026, 12, 22)  # decision 2026-12-21
MOCHIYORI_MINUTES = 14 * 60 + 30

MOCHIYORI_MODEL: str | None = "muse-glimmer-1.5:latest"  # fallback Qwen4 (solopair.MODEL)
SOLOPAIR_AFTER_TRIAL = "folded"  # solo daily + triggered pair/mochiyori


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
        return (9 * 60 + 30, MOCHIYORI_MINUTES, 20 * 60, 21 * 60 + 30)
    return (9 * 60 + 30, 10 * 60 + 30, 12 * 60 + 30,
            14 * 60 + 30, 20 * 60, 20 * 60 + 45, 21 * 60 + 30)
