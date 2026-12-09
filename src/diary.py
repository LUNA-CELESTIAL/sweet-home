"""Diary module (offline composition).

Pipeline: event pool -> sections by time block -> diary.md + diary.json.
Rules from docs/SPEC_v0.md and the Step 1/1.5 prototypes:
- Sections are time blocks (max 5), never one per topic; topics the
  writer did not pick still land in diary.json's topic list.
- Quotes from the day are carried verbatim (no paraphrase drift of
  proper nouns: the seed keeps an exact quote and the source member).
- The next-morning seed is a FRAGMENT (topic + quote + one connector
  line without its own time words), so the morning duty can embed it
  without duplicating "yesterday".
- The writer rotates by date.
"""

import datetime

from personas import PERSONAS

BLOCKS = [
    ("朝のこと", 0, 11 * 60),
    ("昼のこと", 11 * 60, 14 * 60),
    ("午後のこと", 14 * 60, 17 * 60),
    ("夕方のこと", 17 * 60, 20 * 60),
    ("夜のこと", 20 * 60, 24 * 60),
]


def writer_for(date: datetime.date) -> dict:
    return PERSONAS[(date.toordinal() + 2) % len(PERSONAS)]


def block_of(minutes: int) -> str:
    for name, start, end in BLOCKS:
        if start <= minutes < end:
            return name
    return "夜のこと"


def _shared_run(a: str, b: str) -> int:
    """Longest common substring length (chars)."""
    best = 0
    for i in range(len(a)):
        for j in range(len(b)):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                k += 1
            best = max(best, k)
    return best


def _same_topic(a: str, b: str) -> bool:
    """Same conversation, allowing wording variants ("Pingツール"
    vs "Pingツールの続き"): equal, or sharing a >=3-char run."""
    return a == b or _shared_run(a, b) >= 3


def build_diary(date: datetime.date, events: list[dict],
                consumed_topics: set[str] | None = None) -> tuple[dict, str]:
    """events: {minutes, member, topic, quote (optional), open (optional)}

    consumed_topics: the topics today itself was handed (yesterday's
    seed, a share, the day's prepared theme, a related past topic).
    The diary never hands any of them on again — a topic the house
    spent a day on has had its day; tomorrow's talk comes from a
    share, a prepared theme, or a quiet day. (Without this, the
    living room's open events re-seeded the same topic every night
    and the house talked about it forever, 2026-11-28.)
    """
    writer = writer_for(date)
    sections: dict[str, list[dict]] = {}
    for ev in events:
        sections.setdefault(block_of(ev["minutes"]), []).append(ev)

    section_list = []
    body_parts = [f"# {date.isoformat()} の日記 — 書き手: {writer['name']}", ""]
    for block, _, _ in BLOCKS:
        evs = sections.get(block)
        if not evs:
            continue
        topic_line = "、".join(dict.fromkeys(e["topic"] for e in evs))
        section_list.append({"heading": block, "topic": topic_line})
        body_parts.append(f"## {block} — {topic_line}")
        for e in evs:
            line = f"{e['member']}の「{e['topic']}」の話があった。"
            if e.get("quote"):
                line += f"「{e['quote']}」と言っていた。"
            body_parts.append(line)
        body_parts.append("")

    topics = list(dict.fromkeys(e["topic"] for e in events))

    seed = None
    open_threads = []
    open_events = [e for e in events if e.get("open")]
    if consumed_topics:
        open_events = [e for e in open_events
                       if not any(_same_topic(e.get("topic", ""), c)
                                  for c in consumed_topics)]
    for e in open_events:
        frag = {
            "topic": e["topic"],
            "sourceMember": e["member"],
            "quote": e.get("quote", ""),
            "note": f"{e['member']}の{e['topic']}の話、途中で終わっていたのが気になってる。",
        }
        # One fragment per topic: a later event on the same topic
        # replaces the earlier one (the newest words win). The seed
        # is the last thread; the rest used to be lost here — they
        # now ride into the open-threads ledger (cycle.update_ledger)
        # so an unfinished topic can be returned to on a later day.
        open_threads = [t for t in open_threads
                        if not _same_topic(t["topic"], frag["topic"])]
        open_threads.append(frag)
    if open_threads:
        seed = open_threads[-1]

    data = {
        "date": date.isoformat(),
        "writer": writer["id"],
        "writerName": writer["name"],
        "sections": section_list,
        "topics": topics,
        "participants": list(dict.fromkeys(e["member"] for e in events)),
        "seed": seed,
        "openThreads": open_threads,
    }
    body_parts.append("## 今日わかったこと")
    body_parts.append("今日の出来事は、明日の種になる。")
    body_parts.append("")
    body_parts.append(f"— {writer['name']}")
    return data, "\n".join(body_parts)


def _split_block(block: str, limit: int) -> list[str]:
    """Split one over-long block at line boundaries; a single line
    longer than the limit is cut hard. Nothing is dropped."""
    parts: list[str] = []
    cur = ""
    for line in block.split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        joined = f"{cur}\n{line}" if cur else line
        if len(joined) <= limit:
            cur = joined
        else:
            parts.append(cur)
            cur = line
    if cur:
        parts.append(cur)
    return parts


def split_post(text: str, limit: int = 1900) -> list[str]:
    """Split a diary post into Discord-sized messages, in order.

    Blocks begin at section headings (## …) and at the ―― いまの話 ――
    signpost; blocks are packed so a message ends at a boundary
    whenever one fits. Until 2026-12-09 the post was instead cut at
    1900 chars with a "…", which silently ate the diary's tail —
    the closing sections, the signature and the thread — on every
    rich day (2026-12-08 and 2026-12-09 in a row). Splitting keeps
    the whole diary in #日記, which is also what the weekly carry
    to the site reads.
    """
    blocks: list[str] = []
    cur: list[str] = []
    for line in text.split("\n"):
        if (line.startswith("## ") or line.startswith("―― ")) and cur:
            blocks.append("\n".join(cur))
            cur = []
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur))

    chunks: list[str] = []
    cur = ""
    for block in blocks:
        block = block.strip("\n")
        if not block.strip():
            continue
        if len(block) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.extend(_split_block(block, limit))
            continue
        joined = f"{cur}\n\n{block}" if cur else block
        if len(joined) <= limit:
            cur = joined
        else:
            chunks.append(cur)
            cur = block
    if cur:
        chunks.append(cur)
    return chunks
