"""The day-to-day cycle: diary -> tomorrow's seed -> living -> diary.

State lives in out/ as plain JSON, written by the day itself:
- seed.json: the seed yesterday's diary left open (a fragment:
  topic + verbatim quote + source member + one connector line).
- diary-archive.json: past diary entries (date, topics, seed,
  excerpt), newest last, so a past topic can resurface when it
  relates to what the house is talking about now.
- shares-<date>.json: things shared in the house today (a video, a
  link) that can become the living room's topic.
- open-threads.json: the ledger of topics a diary left unfinished
  beyond the one seed.json carries (update_ledger) — the day's last
  cluster may return to the oldest one instead of an archive match.
  Entries expire after 14 days; deleting the file disables it.

Seed priority for a day's living room:
  1. a fresh share from this morning (after the morning duty)
  2. yesterday's diary seed (only a topic that newly opened —
     the diary never hands on a topic the day itself was handed)
  3. the day's prepared weekly topic (topics.py), when one is
     filed for the date — the floor under the living room
  4. a related past diary topic (the day's last cluster)
The morning duty always speaks from yesterday's seed; shares come
after it by design (the greeting goes out, then the house reacts).
"""

import datetime
import json
import re
from pathlib import Path


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def load_seed(out_dir: Path) -> dict | None:
    seed = _read(out_dir / "seed.json")
    return seed if isinstance(seed, dict) and seed.get("topic") else None


def save_seed(out_dir: Path, seed: dict | None) -> None:
    path = out_dir / "seed.json"
    if seed:
        _write(path, seed)
    elif path.exists():
        # The diary left nothing open: do not let a stale seed
        # repeat forever. Tomorrow falls back to the archive.
        path.unlink()


LEDGER_FILE = "open-threads.json"
LEDGER_CAP = 5
LEDGER_DAYS = 14


def _same_topic(a: str, b: str) -> bool:
    """Same conversation, allowing wording variants — the diary's
    rule (diary._same_topic): equal, or a shared >=3-char run."""
    return bool(a) and bool(b) and (a == b or _shared_run(a, b) >= 3)


def load_ledger(out_dir: Path, today: datetime.date | None = None) -> list[dict]:
    """The open-threads ledger: topics a diary left unfinished,
    kept as seed fragments with the date they opened. An entry that
    has been open for LEDGER_DAYS days quietly expires. A missing
    or unreadable file is an empty ledger — deleting the file is
    the off switch for the whole mechanism."""
    data = _read(out_dir / LEDGER_FILE)
    if not isinstance(data, list):
        return []
    entries = []
    for e in data:
        if not isinstance(e, dict) or not e.get("topic"):
            continue
        if today is not None:
            try:
                opened = datetime.date.fromisoformat(e.get("opened", ""))
            except ValueError:
                continue
            if (today - opened).days >= LEDGER_DAYS:
                continue
        entries.append(e)
    return entries


def update_ledger(out_dir: Path, date: datetime.date,
                  open_threads: list[dict], handed_topics: set[str],
                  seed_topic: str | None = None) -> list[dict]:
    """Nightly ledger upkeep, riding on the diary (no extra
    generation): threads handed to today are spent and removed —
    the diary's consumed rule, applied to the ledger — tonight's
    newly opened threads join, and past the cap the oldest fall
    off. The thread that became seed.json is not duplicated here;
    it has its own channel to tomorrow."""
    entries = load_ledger(out_dir, today=date)
    if handed_topics:
        entries = [e for e in entries
                   if not any(_same_topic(e["topic"], h)
                              for h in handed_topics)]
    for frag in open_threads:
        if seed_topic and _same_topic(frag["topic"], seed_topic):
            continue
        for e in entries:
            if _same_topic(e["topic"], frag["topic"]):
                # The same thread opened again: the newest words
                # win, but the opening date (and so the expiry)
                # stays — a thread's life is measured from when
                # it first opened.
                e["sourceMember"] = frag["sourceMember"]
                e["quote"] = frag.get("quote", "")
                e["note"] = frag.get("note", "")
                break
        else:
            entries.append({
                "topic": frag["topic"],
                "sourceMember": frag["sourceMember"],
                "quote": frag.get("quote", ""),
                "note": frag.get("note", ""),
                "opened": date.isoformat(),
            })
    while len(entries) > LEDGER_CAP:
        oldest = min(range(len(entries)),
                     key=lambda i: entries[i].get("opened", ""))
        entries.pop(oldest)
    _write(out_dir / LEDGER_FILE, entries)
    return entries


def ledger_seed(out_dir: Path, today: datetime.date,
                current_topic: str) -> dict | None:
    """The oldest open thread that is not today's own topic, as a
    seed fragment — the return-visit candidate for the day's last
    living cluster. Preferred over an archive string match: the
    thread is genuinely unfinished and carries the speaker's own
    words, not a topic that merely shares some characters."""
    for e in load_ledger(out_dir, today=today):
        if _same_topic(e["topic"], current_topic):
            continue
        return {"topic": e["topic"], "sourceMember": e["sourceMember"],
                "quote": e.get("quote", ""), "note": e.get("note", "")}
    return None


def load_archive(out_dir: Path) -> list[dict]:
    data = _read(out_dir / "diary-archive.json")
    return data if isinstance(data, list) else []


def append_archive(out_dir: Path, meta: dict) -> None:
    archive = load_archive(out_dir)
    entry = {"date": meta["date"], "topics": meta.get("topics", []),
             "seed": meta.get("seed"),
             "excerpt": meta.get("siteExcerpt", "")}
    archive = [e for e in archive if e.get("date") != entry["date"]]
    archive.append(entry)
    _write(out_dir / "diary-archive.json", archive[-30:])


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


def related_past_seed(archive: list[dict], current_topic: str,
                      skip_dates: set[str]) -> dict | None:
    """A past diary topic that shares a real word-run (>=3 chars)
    with the current topic, as a seed fragment. The past diary's own
    seed quote is carried verbatim when there is one."""
    best_entry, best_len = None, 2
    for entry in archive:
        if entry.get("date") in skip_dates:
            continue
        for topic in entry.get("topics", []):
            n = _shared_run(topic, current_topic)
            if n > best_len:
                best_entry, best_len = entry, n
    if best_entry is None:
        return None
    past_seed = best_entry.get("seed") or {}
    topic = past_seed.get("topic") or best_entry["topics"][0]
    return {
        "topic": topic,
        "sourceMember": past_seed.get("sourceMember", ""),
        "quote": past_seed.get("quote") or best_entry.get("excerpt", ""),
        "note": f"前に日記で話した「{topic}」の話、今日の話と関係ありそうで気になってる。",
    }


def load_shares(out_dir: Path, date_iso: str) -> list[dict]:
    data = _read(out_dir / f"shares-{date_iso}.json")
    return data if isinstance(data, list) else []


def append_share(out_dir: Path, date_iso: str, share: dict) -> None:
    shares = load_shares(out_dir, date_iso)
    if any(s.get("id") == share.get("id") for s in shares):
        return
    shares.append(share)
    _write(out_dir / f"shares-{date_iso}.json", shares)


def share_to_seed(share: dict) -> dict:
    text = (share.get("text") or "").strip()
    url = share.get("url") or ""
    quote = text if text else url
    topic = share.get("topic") or "共有されたもの"
    seed = {
        "topic": topic,
        "sourceMember": share.get("member", "るる"),
        "quote": quote,
        "note": f"{share.get('member', 'るる')}が置いていった「{topic}」の話。",
    }
    if (share.get("id") or "").startswith("vlog-") \
            or share.get("theme") or share.get("highlight"):
        # A screened vlog: say which thing it is from its own
        # presentation material (見どころ first, else the memo).
        about = f"今日 #vlog で上映した5秒「{topic}」"
        if share.get("highlight"):
            about += f"。見どころ：{share['highlight']}"
        else:
            first = _first_sentence(text)
            if first:
                about += f"。{first}"
        seed["about"] = about
        # The quote is Luna's screening memo, but the scene is not
        # necessarily hers — the living header drops the member
        # name for these (2026-12-17: 「ルナの『マフラーを整える』
        # の話」read as Luna's scene; it was Selene's).
        seed["kind"] = "vlog-share"
    else:
        about = _first_sentence(quote)
        if about:
            seed["about"] = about
    return seed


_URL_RE = re.compile(r"https?://\S+")


def _first_sentence(text: str, limit: int = 60) -> str:
    """The first sentence of a text, URLs stripped — a one-line
    explanation a reader can glance at. Empty when there is no
    sentence to take (e.g. a bare URL)."""
    t = _URL_RE.sub("", text or "").strip()
    t = re.split(r"[。！？]", t)[0].strip()
    return t[:limit]


def about_for_seed(seed: dict) -> str:
    """The header's explanation line for any seed: its stored about
    when it has one, else the first sentence of its quote. Composed
    by code from material the seed already carries — the living
    room never spends a generation on a signpost."""
    if seed.get("about"):
        return seed["about"]
    return _first_sentence(seed.get("quote", ""))


def share_topic(text: str, has_video: bool, has_image: bool) -> str:
    """A short topic label for a share: its own words when it has
    any, otherwise what kind of thing it is."""
    words = _URL_RE.sub("", text).strip()
    if words:
        return words[:24]
    if has_video:
        return "動画の共有"
    if has_image:
        return "画像の共有"
    return "リンクの共有"
