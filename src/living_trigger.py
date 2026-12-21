"""Triggered living room (decision 2026-12-21): mochiyori and
pair sittings are not timed jobs. Luna opens one from the work
channel when there is a reason to; the house generates a
preview into the work channel; Luna reads it and only then
posts it to the living room (or closes it). No unmanaged time.

Request shapes (work channel):
    リビング開始：持ち寄り
    持ち寄り：セレーネ
    応える：ステラ、ナノ
    糸：朝の散歩で気になったこと   (optional; default her thread)

    リビング開始：ペア
    ペア：ルナ×ナノ
    糸：...                        (optional)

Approval / rejection:
    リビング上映：<preview title>
    リビング却下：<reason>

Skip is a complete answer: if the anchor passes, the sitting
does not open and no substitute is stood up. If a responder
passes, the sitting proceeds with who remains. Weekly soft
caps: mochiyori 3, pair 2 (程度 — Luna may still open one by
adding 上限超え可 to the request).
"""

import datetime
import json
import re
from pathlib import Path

from personas import PERSONAS, by_id

_BY_NAME = {p["name"]: p for p in PERSONAS}
WEEKLY_CAPS = {"mochiyori": 3, "pair": 2}


def parse_living_request(content: str) -> dict | None:
    text = (content or "").strip()
    if not text.startswith("リビング開始"):
        return None
    lines = text.splitlines()
    head = re.split(r"[:：]", lines[0], maxsplit=1)[-1].strip()
    mode = "pair" if "ペア" in head else "mochiyori"
    req = {"kind": "living", "mode": mode, "anchor": "",
           "responders": [], "pair": [], "thread": "",
           "over_cap": "上限超え可" in text}
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("持ち寄り"):
            name = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
            if name in _BY_NAME:
                req["anchor"] = _BY_NAME[name]["id"]
        elif s.startswith("応える"):
            names = re.split(r"[:：]", s, maxsplit=1)[-1]
            for name in names.replace("、", ",").split(","):
                name = name.strip()
                if name in _BY_NAME:
                    req["responders"].append(_BY_NAME[name]["id"])
        elif s.startswith("ペア"):
            names = re.split(r"[:：]", s, maxsplit=1)[-1]
            for name in names.replace("×", "x").split("x"):
                name = name.strip()
                if name in _BY_NAME:
                    req["pair"].append(_BY_NAME[name]["id"])
        elif s.startswith("糸"):
            req["thread"] = re.split(r"[:：]", s, maxsplit=1)[-1].strip()
    if mode == "mochiyori" and not req["anchor"]:
        return None
    if mode == "pair" and len(req["pair"]) != 2:
        return None
    req["responders"] = req["responders"][:2]
    return req


def parse_living_decision(content: str) -> dict | None:
    text = (content or "").strip()
    for prefix, action in (("リビング上映", "screen"),
                           ("リビング却下", "reject")):
        if text.startswith(prefix):
            rest = re.split(r"[:：]", text, maxsplit=1)[-1].strip()
            return {"action": action, "title": rest}
    return None


def _counts_path(out_dir: Path) -> Path:
    return out_dir / "living-counts.json"


def week_key(date: datetime.date) -> str:
    iso = date.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def counts_for(out_dir: Path, date: datetime.date) -> dict:
    try:
        data = json.loads(_counts_path(out_dir).read_text(
            encoding="utf-8"))
        return data.get(week_key(date), {"mochiyori": 0, "pair": 0})
    except Exception:
        return {"mochiyori": 0, "pair": 0}


def bump_count(out_dir: Path, date: datetime.date, mode: str) -> None:
    try:
        data = json.loads(_counts_path(out_dir).read_text(
            encoding="utf-8"))
    except Exception:
        data = {}
    week = data.setdefault(week_key(date),
                           {"mochiyori": 0, "pair": 0})
    week[mode] = week.get(mode, 0) + 1
    _counts_path(out_dir).write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def over_cap(out_dir: Path, date: datetime.date, req: dict) -> bool:
    if req.get("over_cap"):
        return False
    return counts_for(out_dir, date).get(req["mode"], 0) \
        >= WEEKLY_CAPS[req["mode"]]


def title_for(req: dict) -> str:
    if req["mode"] == "pair":
        a, b = (by_id(i)["name"] for i in req["pair"])
        return f"ペアの時間：{a} × {b}"
    return f"持ち寄り：{by_id(req['anchor'])['name']}"


def _dir(out_dir: Path) -> Path:
    d = out_dir / "living"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_request(out_dir: Path, req: dict) -> None:
    (_dir(out_dir) / f"{req['id']}.json").write_text(
        json.dumps(req, ensure_ascii=False, indent=1),
        encoding="utf-8")


def save_decision(out_dir: Path, decision: dict, msg_id: str) -> None:
    decision = dict(decision, id=msg_id)
    (_dir(out_dir) / f"decision-{msg_id}.json").write_text(
        json.dumps(decision, ensure_ascii=False, indent=1),
        encoding="utf-8")


def _seed_for(out_dir: Path, req: dict) -> dict:
    import threads as _t
    if req["mode"] == "pair":
        anchor = by_id(req["pair"][0])
    else:
        anchor = by_id(req["anchor"])
    thread = _t.load_thread(out_dir, anchor)
    topic = req.get("thread") or thread["question"]
    return {"topic": topic, "sourceMember": anchor["name"],
            "quote": thread.get("last", ""), "note": thread["next"],
            "prepared": not thread.get("last")}


def run_pending(out_dir: Path, poster, llm,
                date: datetime.date) -> bool:
    """One piece of triggered-living work: screen an approved
    preview, close a rejected one, or generate the next preview
    into the work channel. Returns True when something ran."""
    d = _dir(out_dir)
    previews = {}
    for p in sorted(d.glob("preview-*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            previews[data["title"]] = (p, data)
        except Exception:
            continue
    for p in sorted(d.glob("decision-*.json")):
        try:
            dec = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        hit = previews.get(dec.get("title", ""))
        p.unlink(missing_ok=True)
        if hit is None:
            poster.post("work", "ルナ",
                        f"宛先なしのリビング判定があったよ：{dec.get('title','')}")
            return True
        preview_path, preview = hit
        preview_path.unlink(missing_ok=True)
        if dec["action"] == "reject":
            poster.post("work", "ルナ",
                        f"リビングのプレビューを閉じたよ：{preview['title']}")
            return True
        poster.post("living", "リビング",
                    f"―― {preview['title']} ――")
        for line in preview["lines"]:
            poster.post("living", line["name"], line["text"])
        bump_count(out_dir, date, preview["mode"])
        return True
    for p in sorted(d.glob("*.json")):
        if p.name.startswith(("preview-", "decision-")):
            continue
        try:
            req = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        p.unlink(missing_ok=True)
        if over_cap(out_dir, date, req):
            poster.post("work", "ルナ",
                        f"今週の{req['mode']}は上限の目安に達してるよ。"
                        "開くなら「上限超え可」を付けて出し直してね。")
            return True
        return _generate_preview(out_dir, poster, llm, date, req)
    return False


def _generate_preview(out_dir, poster, llm, date, req) -> bool:
    import mochiyori as _m
    import threads as _t
    from session import run_session
    seed = _seed_for(out_dir, req)
    title = title_for(req)
    if req["mode"] == "mochiyori":
        anchor = by_id(req["anchor"])
        thread = _t.load_thread(out_dir, anchor)
        quiet = _m.ask_pass(llm, anchor, seed)
        if quiet is not None:
            poster.post("work", "ルナ",
                        f"{anchor['name']}は今日はスキップだって。"
                        f"「{quiet}」持ち寄りは開かないよ。代役は立てないね。")
            return True
        people = [anchor] + [by_id(i) for i in req["responders"]
                             if i != req["anchor"]]
        transcript = _m.run_mochiyori(seed, date, llm,
                                      participants=people)
        if transcript:
            thread["last"] = transcript[-1]["text"]
            thread["updated"] = date.isoformat()
            _t.save_thread(out_dir, thread)
    else:
        a, b = (by_id(i) for i in req["pair"])
        transcript, _ = run_session(
            seed, [a["id"], b["id"], a["id"], b["id"], a["id"]], llm)
    if not transcript:
        poster.post("work", "ルナ",
                    f"リビングのプレビューが作れなかったよ：{title}")
        return True
    preview = {"title": title, "mode": req["mode"],
               "lines": [{"name": t["name"], "text": t["text"]}
                         for t in transcript]}
    (_dir(out_dir) / f"preview-{req['id']}.json").write_text(
        json.dumps(preview, ensure_ascii=False, indent=1),
        encoding="utf-8")
    body = "\n".join(f"{t['name']}: {t['text']}" for t in transcript)
    poster.post("work", "ルナ",
                f"リビングのプレビューだよ。\nタイトル: {title}\n{body}\n"
                f"出すなら「リビング上映：{title}」、"
                "閉じるなら「リビング却下：理由」を作業場へ。")
    return True
