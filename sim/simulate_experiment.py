"""Experiment job verification (offline): request parsing, the
work-channel watcher, the free-time runner, and the executor's
idle hook. The render itself is faked; wiring is what is checked.
Run: python3 sim/simulate_experiment.py  (stdlib only)
"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import experiment  # noqa: E402
from executor import Executor, TimedJob  # noqa: E402
from experiment import ExperimentWatcher, parse_request, run_pending  # noqa: E402
from poster import ConsolePoster  # noqa: E402

REQUEST = """実験：フレーム切り出しテスト（待ってる姿）
画像：deformer_luna.png
尺：5
プロンプト：
The girl in the image is waiting quietly in place. She breathes gently,
blinks slowly a few times, and sways very slightly."""


class FakeClock:
    def __init__(self):
        self.minutes = 0.0
        self.sleeps: list[float] = []

    def now(self):
        return self.minutes

    def sleep(self, m):
        self.sleeps.append(m)
        self.minutes += m


def main():
    req = parse_request(REQUEST)
    assert req is not None and req["image"] == "deformer_luna.png", req
    assert req["duration"] == 5.0 and req["prompt"].startswith("The girl"), req
    assert req["note"].startswith("フレーム切り出し"), req
    assert parse_request("おはよう") is None
    assert parse_request("実験：プロンプトなし") is None

    # Pixel i2i requests: member by name resolves to the id, the
    # workflow follows spec v1 exactly, and the runner posts the
    # PNG with the tags used.
    import pixel
    from experiment import parse_pixel_request
    preq = parse_pixel_request(
        "画像実験：セレーネの同一性\n対象：セレーネ\ndenoise：0.6")
    assert preq is not None and preq["kind"] == "pixel", preq
    assert preq["member"] == "selene" and preq["denoise"] == 0.6, preq
    assert parse_pixel_request("画像実験：対象なし") is None
    assert parse_request("画像実験：セレーネの同一性\n対象：セレーネ") is None
    wf = pixel.build_workflow("deformer_selene.png",
                              pixel.prompt_for("selene"), 0.6)
    assert wf["5"]["inputs"]["image"] == "deformer_selene.png"
    assert wf["2"]["inputs"]["lora_name"] == pixel.DEFAULT_LORA
    assert wf["2"]["inputs"]["strength_model"] == 1.0
    assert wf["7"]["inputs"]["steps"] == 10 and wf["7"]["inputs"]["cfg"] == 7
    assert wf["7"]["inputs"]["sampler_name"] == "dpmpp_sde"
    assert wf["7"]["inputs"]["scheduler"] == "karras"
    assert wf["7"]["inputs"]["denoise"] == 0.6
    assert wf["7"]["inputs"]["seed"] == pixel.DEFAULT_SEED
    assert wf["4"]["inputs"]["text"] == ""  # negative stays empty
    assert wf["3"]["inputs"]["text"].startswith("pixelart, pixel,")
    assert "heart-shaped eyewear" in wf["3"]["inputs"]["text"]
    assert set(pixel.IDENTITY_TAGS) == {
        "luna", "sirius", "spica", "stella", "selene", "nano",
        "hina", "kohaku"}

    # Costume lane: multi-line costume text is flattened in, the
    # workflow has no LoRA and no pixel trigger, steps are at
    # illustration level, and the identity block carries no outfit.
    import costume
    from experiment import parse_costume_request
    creq = parse_costume_request(
        "衣装実験：No.16パイロット\n対象：ルナ\ndenoise：0.75\n衣装：\n"
        "fitted icy-blue dress,\ntranslucent trapezoid skirt panels")
    assert creq is not None and creq["kind"] == "costume", creq
    assert creq["member"] == "luna" and creq["denoise"] == 0.75, creq
    assert creq["costume"] == ("fitted icy-blue dress, "
                               "translucent trapezoid skirt panels"), creq
    assert parse_costume_request("衣装実験：衣装なし") is None
    assert parse_pixel_request("衣装実験：x\n衣装：y") is None
    assert parse_request("衣装実験：x\n衣装：y") is None
    cwf = costume.build_workflow(
        "deformer_luna.png",
        costume.prompt_for("luna", creq["costume"]), 0.75)
    assert all(n["class_type"] != "LoraLoader" for n in cwf.values())
    assert cwf["4"]["inputs"]["image"] == "deformer_luna.png"
    assert cwf["6"]["inputs"]["steps"] == 25 and cwf["6"]["inputs"]["cfg"] == 6
    assert cwf["6"]["inputs"]["denoise"] == 0.75
    assert cwf["6"]["inputs"]["seed"] == costume.DEFAULT_SEED
    assert cwf["3"]["inputs"]["text"] == ""  # negative stays empty
    ctext = cwf["2"]["inputs"]["text"]
    assert ctext.startswith("1girl, solo, long hair, light blue hair"), ctext
    assert "pixelart" not in ctext and "sailor" not in ctext, ctext
    assert "translucent trapezoid skirt panels" in ctext, ctext
    assert set(costume.IDENTITY_TAGS) == {"luna"}

    # Audio experiment: parse, and the plain experiment parser must
    # not swallow it (it starts with 音声実験, not 実験).
    from experiment import parse_audio_request
    areq = parse_audio_request(
        "音声実験：口が声に追従するか（C案）\n方式：C\n対象：ルナ\n"
        "台詞：こんばんは、るる。\n尺：11")
    assert areq is not None and areq["kind"] == "audio", areq
    assert areq["variant"] == "C" and areq["member"] == "luna", areq
    assert areq["line"] == "こんばんは、るる。" and areq["duration"] == 11.0
    assert parse_audio_request("音声実験：方式なし\n台詞：x") is None
    assert parse_request("音声実験：x\n方式：C\n台詞：y") is None

    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        batches = [
            [{"id": "10", "author": {"id": "owner"}, "content": REQUEST}],
            [{"id": "11", "author": {"id": "bot"}, "content": REQUEST},
             {"id": "12", "author": {"id": "stranger"}, "content": REQUEST}],
        ]
        state = {"i": 0}

        def fetch(after):
            b = batches[state["i"]] if state["i"] < len(batches) else []
            state["i"] += 1
            return list(reversed(b))

        watcher = ExperimentWatcher("Bot x", "work", out, out / "state.json",
                                    {"owner", "bot"}, fetch=fetch)
        assert watcher.poll_once() is None  # baseline: history ignored
        assert watcher.poll_once() is not None  # bot relay counts
        pending = experiment.pending_requests(out)
        assert len(pending) == 1 and pending[0].stem == "11", pending

        class FakeVideo:
            def __init__(self):
                self.calls = []

            def generate_raw(self, prompt, seed, out_path, image, duration):
                self.calls.append((prompt, image, duration))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"fake mp4")
                return out_path

        video = FakeVideo()
        poster = ConsolePoster()
        experiment.extract_frame_sheet = lambda p: None  # no ffmpeg here

        # A pixel request runs through generate_image, not the
        # video path, and closes with the tags posted.
        import json as _json
        (out / "experiments" / "09.json").write_text(_json.dumps(
            {"kind": "pixel", "note": "ステラの同一性", "member": "stella",
             "denoise": 0.45, "extra": "", "id": "09"}), encoding="utf-8")

        class FakeImageVideo(FakeVideo):
            def generate_image(self, workflow, out_path):
                self.calls.append(("image", workflow))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"fake png")
                return out_path

        ivideo = FakeImageVideo()
        assert run_pending(out, ivideo, poster) is True
        assert ivideo.calls and ivideo.calls[0][0] == "image", ivideo.calls
        iwf = ivideo.calls[0][1]
        assert iwf["5"]["inputs"]["image"] == "deformer_stella.png"
        assert "braid" in iwf["3"]["inputs"]["text"]
        itexts = [p["text"] for p in poster.posts if p["channel"] == "work"]
        assert any("画像実験の結果" in t and "stella" in t for t in itexts), itexts

        # A costume request runs through generate_image too, on
        # the costume workflow (no LoRA), and posts its result.
        (out / "experiments" / "10.json").write_text(_json.dumps(
            {"kind": "costume", "note": "No.16パイロット", "member": "luna",
             "denoise": 0.75,
             "costume": "fitted icy-blue dress, translucent skirt panels",
             "id": "10"}), encoding="utf-8")
        ivideo.calls.clear()
        assert run_pending(out, ivideo, poster) is True
        assert ivideo.calls and ivideo.calls[0][0] == "image", ivideo.calls
        cwf2 = ivideo.calls[0][1]
        # The costume lane anchors on the full-body version, not
        # the chibi deformer anchor the duty/pixel lanes use.
        assert costume.anchor_for("luna") == "fullbody_luna.png"
        assert cwf2["4"]["inputs"]["image"] == "fullbody_luna.png"
        assert all(n["class_type"] != "LoraLoader" for n in cwf2.values())
        assert "translucent skirt panels" in cwf2["2"]["inputs"]["text"]
        ctexts = [p["text"] for p in poster.posts if p["channel"] == "work"]
        assert any("衣装実験の結果" in t and "luna" in t for t in ctexts), ctexts

        # An audio request runs through the named workflow variant,
        # uploads its wav, and posts the result; a missing node
        # fails it closed with a report, never a silent retry.
        (out / "experiments" / "08.wav").write_bytes(b"fake wav")
        (out / "experiments" / "08.json").write_text(_json.dumps(
            {"kind": "audio", "note": "口が声に追従するか（C案）",
             "variant": "C", "member": "luna",
             "line": "こんばんは、るる。", "duration": 11.0,
             "seed": 20261217, "audio_file": "08.wav", "id": "08"},
            ensure_ascii=False), encoding="utf-8")

        class FakeAudioVideo(FakeVideo):
            def missing_nodes(self, names):
                return []

            def upload_audio(self, path, name):
                self.calls.append(("upload", name))
                return name

            def generate_workflow_file(self, workflow, prompt, seed,
                                       out_path, image, duration, audio=""):
                self.calls.append(("audio", workflow.name, image,
                                   duration, audio))
                assert "こんばんは、るる。" in prompt
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"fake mp4")
                return out_path

        avideo = FakeAudioVideo()
        assert run_pending(out, avideo, poster) is True
        assert ("audio", "duty_h3_irodori_C.json", "deformer_luna.png",
                11.0, "sweet-home-audio-exp-08.wav") in avideo.calls, avideo.calls
        atexts = [p["text"] for p in poster.posts if p["channel"] == "work"]
        assert any("音声実験の結果" in t and "C案" in t for t in atexts), atexts

        assert run_pending(out, video, poster) is True
        assert video.calls and video.calls[0][1].startswith("deformer_luna"), video.calls
        texts = [p["text"] for p in poster.posts if p["channel"] == "work"]
        assert any("実験の結果" in t and "The girl" in t for t in texts), texts
        assert experiment.pending_requests(out) == []
        assert run_pending(out, video, poster) is False  # nothing left

        # Empty channel at first start: sentinel baseline, so the
        # first real request is saved, not swallowed (2026-11-25).
        batches_e = [[],
                     [{"id": "21", "author": {"id": "bot"}, "content": REQUEST}]]
        state_e = {"i": 0}

        def fetch_e(after):
            b = batches_e[state_e["i"]] if state_e["i"] < len(batches_e) else []
            state_e["i"] += 1
            return list(reversed(b))

        watcher_e = ExperimentWatcher("Bot x", "work", out,
                                      out / "state-e.json",
                                      {"owner", "bot"}, fetch=fetch_e)
        assert watcher_e.poll_once() is None
        assert watcher_e.poll_once() is not None
        assert (out / "experiments" / "21.json").exists()

    # Executor free-time checks (2026-11-25 shape): the wait is
    # sliced into ticks and the gap is offered throughout, so a
    # request posted mid-wait is picked up at the next check; one
    # piece per check, several across a long gap; the planned job
    # still starts exactly on time; a gap under the margin (15 min)
    # starts nothing.
    clock = FakeClock()
    used: list[float] = []
    pieces = {"left": 2}

    def idle():
        if pieces["left"] <= 0:
            return False
        pieces["left"] -= 1
        used.append(clock.minutes)
        clock.minutes += 3  # a render takes a few minutes
        return True

    ex = Executor(clock.now, clock.sleep, temp_c=lambda: 50.0, temp_limit_c=85)
    ran: list[float] = []
    ex.run([TimedJob(120, "living", lambda: ran.append(clock.minutes))], idle=idle)
    assert len(used) == 2 and used[0] == 0.0, used
    assert ran == [120.0], ran

    # A request that only "arrives" at t=50 is picked up mid-wait.
    clock2 = FakeClock()
    picked: list[float] = []

    def idle2():
        if clock2.minutes >= 50 and not picked:
            picked.append(clock2.minutes)
            return True
        return False

    ex2 = Executor(clock2.now, clock2.sleep, temp_c=lambda: 50.0, temp_limit_c=85)
    ran2: list[float] = []
    ex2.run([TimedJob(120, "living", lambda: ran2.append(clock2.minutes))], idle=idle2)
    assert picked and 50 <= picked[0] < 120, picked
    assert ran2 == [120.0], ran2

    # Margin: a job 10 minutes out never starts free-time work.
    clock3 = FakeClock()
    called3: list[float] = []
    ex3 = Executor(clock3.now, clock3.sleep, temp_c=lambda: 50.0, temp_limit_c=85)
    ex3.run([TimedJob(10, "duty", lambda: None)],
            idle=lambda: called3.append(1) or True)
    assert called3 == [], called3
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
