"""ComfyUI boundary: workflow template -> 5-second video file.

The workflow JSON lives outside the code (COMFYUI_WORKFLOW_PATH in
env); the template may contain {prompt} and {seed} placeholders in
string values. The client queues the prompt, polls history, and
downloads the first produced video/gif file. Heavy by definition:
callers must go through the scheduler's budget/interval/thermal
rules, never call this directly in a loop.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def fill_template(node, prompt: str, seed: int, image: str = "",
                  duration: float = 5, audio: str = ""):
    if isinstance(node, dict):
        return {k: fill_template(v, prompt, seed, image, duration, audio)
                for k, v in node.items()}
    if isinstance(node, list):
        return [fill_template(v, prompt, seed, image, duration, audio)
                for v in node]
    if isinstance(node, str):
        if node == "{seed}":
            return seed
        if node == "{duration}":
            return duration
        return (node.replace("{prompt}", prompt).replace("{seed}", str(seed))
                .replace("{image}", image).replace("{audio}", audio))
    return node


# Situation staging, in chibi_bot's shape: the duty line is spoken
# to camera first, then a small closing gesture. The mood describes
# the room and light only — never the character — so it cannot fight
# the first-frame image (the lesson of the identity-drift accident).
SITUATIONS = {
    "sunny": (
        "Looking straight at the camera with a cheerful expression",
        "Smiling softly and waving one hand warmly",
        "bright cozy room with warm sunbeams streaming through a window, cheerful morning atmosphere",
    ),
    "cloudy": (
        "Looking at the viewer with a gentle expression",
        "Blinking softly and offering a warm gentle wave",
        "soft overcast daylight, gentle diffuse morning light, calm atmosphere",
    ),
    "rainy": (
        "Near a window with rain droplets on the glass, turning to the camera",
        "Smiling gently and gesturing softly",
        "cozy room near a rainy window, soft warm indoor light, rainy day atmosphere outside",
    ),
    "night": (
        "Sitting in a cozy dimly lit room, turning to the viewer",
        "Smiling softly and giving a small peaceful night wave",
        "cozy room at night, dim warm lamp light, starry night sky outside the window, relaxed peaceful atmosphere",
    ),
}


def situation_for(slot: str, weather: dict | None) -> str:
    if slot != "morning":
        return "night"
    if weather and weather.get("rainy"):
        return "rainy"
    if weather and any(kw in weather.get("raw", "") for kw in ("くもり", "曇")):
        return "cloudy"
    return "sunny"


def build_video_prompt(member: dict, slot: str, speech: str | None = None,
                       weather: dict | None = None, duration: float = 5,
                       situation: dict | None = None,
                       speak_seconds: float | None = None) -> str:
    """Timed H3 prompt. With a speech line, the video speaks it —
    chibi_bot's way: the phrase is embedded in the action segment
    and H3's native audio carries the voice with lip sync. The
    member's actual look anchors identity, as before.

    `situation` carries Luna's directed staging for the duty
    (dutyprompt.py): scene / mood / closing override the matching
    fields of the staging table, per field, so a partial direction
    still stands on the table's defaults."""
    look = member.get("look", "chibi anime girl")
    if not speech:
        if slot == "morning":
            action = "waves one hand cheerfully in a morning greeting and smiles at the viewer"
            light = "soft morning light"
        else:
            action = "waves one hand gently in an evening greeting and smiles warmly at the viewer"
            light = "warm evening light"
        return (
            f"Cinematic anime motion, starting from the image of {look}.\n\n"
            f"00:00-00:02 (SHOT 1): The chibi girl steps forward toward the camera with a lively motion, "
            f"her hair swaying naturally in {light}.\n\n"
            f"00:02-00:05 (SHOT 2): She {action}. Creative anime transition, vivid colors, smooth motion."
        )
    pose, closing, mood = SITUATIONS[situation_for(slot, weather)]
    if situation:
        pose = situation.get("scene") or pose
        closing = situation.get("closing") or closing
        mood = situation.get("mood") or mood
    speak_end = speak_seconds or duration * 0.7
    return (
        f"Cinematic 2D anime motion starting from <Picture 1>. The character is {look}. "
        f"Maintain exact character design, face, and clothing from <Picture 1>. "
        f"Natural lip sync animation, speaking in Japanese. {mood}. "
        # Opening guard (2026-12-25): Spica's duty held the reference
        # image as a white-background character sheet for ~2s before
        # entering the scene. The reference is identity only; the
        # first frame must already be inside the staged scene.
        f"The first frame is already inside the scene below, mid-action. "
        f"Never show the reference image itself, a character sheet, a plain "
        f"white background, symbols, or text. "
        f"Smooth animation, high quality, zero distortion.\n\n"
        f"[0.00s-{speak_end:.2f}s] {pose}, speaking the phrase: \"{speech}\".\n\n"
        f"[{speak_end:.2f}s-{duration:.2f}s] {closing}."
    )


class ComfyUIClient:
    def __init__(self, base_url: str, workflow_path: str, poll_seconds: int = 10,
                 timeout_seconds: int = 1800, pace_seconds: int = 0,
                 image_pace_seconds: int | None = None,
                 clock=time.monotonic, sleep=time.sleep):
        if not workflow_path or workflow_path.startswith("（"):
            raise ValueError("COMFYUI_WORKFLOW_PATH is unset or still a placeholder")
        self.base_url = base_url.rstrip("/")
        self.workflow_path = Path(workflow_path)
        self.workflow = json.loads(self.workflow_path.read_text(encoding="utf-8"))
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds
        # Execution-level spacing: however the jobs were planned, two
        # video generations never fire back to back — generate() waits
        # out the remainder of the interval. 0 disables (verification).
        # Still images are far lighter than a video render, so they
        # keep their own, shorter interval (2026-11-27: the video
        # interval was silently taxing every pixel experiment by up
        # to 30 minutes). None means "same as video".
        self.pace_seconds = pace_seconds
        self.image_pace_seconds = pace_seconds \
            if image_pace_seconds is None else image_pace_seconds
        self._clock = clock
        self._sleep = sleep
        self._last_gen_at: float | None = None

    def _json(self, path: str, payload: dict | None = None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(self.base_url + path, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:2000]
            raise RuntimeError(f"ComfyUI {path} -> HTTP {e.code}: {body}") from e

    def _bytes(self, path: str) -> bytes:
        with urllib.request.urlopen(self.base_url + path, timeout=300) as res:
            return res.read()

    def wait_ready(self, timeout_seconds: int = 180) -> None:
        """ComfyUI takes a while to open its port after (re)start, and
        systemd now restarts it automatically — so poll instead of
        failing on the first connection refused."""
        waited = 0
        while True:
            try:
                self._json("/system_stats")
                return
            except Exception:
                if waited >= timeout_seconds:
                    raise
                time.sleep(5)
                waited += 5

    def _wait_queue_clear(self) -> None:
        """The house is a guest on this GPU. If someone else's job is
        running or queued in ComfyUI (an experiment, a hand-run
        render), wait until the queue is empty — a duty video can
        afford to be late; an experiment should not be collided with.
        A broken queue check never blocks the house."""
        waited = 0
        while waited < self.timeout_seconds:
            try:
                q = self._json("/queue")
                busy = (q.get("queue_running") or []) + (q.get("queue_pending") or [])
            except Exception:
                return
            if not busy:
                return
            time.sleep(15)
            waited += 15

    def generate(self, member: dict, slot: str, seed: int, out_path: Path,
                 image: str | None = None, speech: str | None = None,
                 weather: dict | None = None, duration: float = 5,
                 situation: dict | None = None) -> Path:
        image = image or f"deformer_{member['id']}.png"
        return self.generate_raw(
            build_video_prompt(member, slot, speech, weather, duration,
                               situation),
            seed, out_path, image, duration)

    def generate_voice_duty(self, member: dict, slot: str, seed: int,
                            out_path: Path, speech: str,
                            situation: dict | None, wav_path: Path,
                            variant: str, duration: float,
                            speak_seconds: float) -> Path:
        """Duty render in a prepared voice (Irodori, 2026-12-17):
        variant B forces the audio latent so the mouth follows the
        voice; C replaces the track only. The workflow files live
        beside the duty workflow. Raises on failure — the caller
        walks the fallback ladder."""
        audio_name = self.upload_audio(
            Path(wav_path), f"sweet-home-duty-voice-{out_path.stem}.wav")
        workflow = self.workflow_path.parent / f"duty_h3_irodori_{variant}.json"
        prompt = build_video_prompt(member, slot, speech, None, duration,
                                    situation, speak_seconds=speak_seconds)
        return self.generate_workflow_file(
            workflow, prompt, seed, out_path,
            f"deformer_{member['id']}.png", duration, audio=audio_name)

    def generate_raw(self, prompt_text: str, seed: int, out_path: Path,
                     image: str, duration: float = 5) -> Path:
        """One render with a caller-written prompt, verbatim — the
        path experiment jobs use (the prompt is Luna's, the house
        only renders). Same courtesies as duty: pace, readiness,
        queue-wait."""
        workflow = fill_template(self.workflow, prompt_text, seed, image, duration)
        return self._run_workflow(workflow, out_path)

    def missing_nodes(self, names: list[str]) -> list[str]:
        """Which of these node classes ComfyUI does not have — checked
        before an experiment queues anything (2026-12-17, the audio
        experiment's B variant needs nodes the duty workflow never
        used)."""
        info = self._json("/object_info")
        return [n for n in names if n not in info]

    def generate_workflow_file(self, workflow_path: Path, prompt_text: str,
                               seed: int, out_path: Path, image: str,
                               duration: float, audio: str = "") -> Path:
        """One render from a named workflow file (the audio
        experiment's B/C variants live beside the duty workflow).
        Same courtesies as every other render: pace, readiness,
        queue-wait, all inside _run_workflow."""
        workflow = fill_template(
            json.loads(Path(workflow_path).read_text(encoding="utf-8")),
            prompt_text, seed, image, duration, audio)
        return self._run_workflow(workflow, out_path)

    def generate_image(self, workflow: dict, out_path: Path) -> Path:
        """Submit a caller-built API workflow (pixel i2i) and
        download its image. Same courtesies as video — readiness,
        queue-wait — but paced by the shorter image interval."""
        return self._run_workflow(workflow, out_path, kinds=("images",),
                                  pace_seconds=self.image_pace_seconds)

    def upload_image(self, image_path: Path, name: str) -> str:
        return self.upload_file(image_path, name, "image/png")

    def upload_audio(self, audio_path: Path, name: str) -> str:
        return self.upload_file(audio_path, name, "audio/wav")

    def upload_file(self, file_path: Path, name: str,
                    content_type: str) -> str:
        """Upload an image into ComfyUI's input folder (multipart
        POST /upload/image) and return the name the workflow's
        image node should use. Born for vlog chaining: the last
        frame of a previous take is produced on this side of the
        API, so it has to be carried over explicitly — files the
        house did not place in the input folder itself are not
        visible to ComfyUI."""
        boundary = "----sweet-home-upload"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"type\"\r\n\r\ninput\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"overwrite\"\r\n\r\ntrue\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"image\"; filename=\"{name}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode() + Path(file_path).read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(
            self.base_url + "/upload/image", data=body, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                out = json.loads(res.read())
        except urllib.error.HTTPError as e:
            body_text = e.read().decode("utf-8", "replace")[:2000]
            raise RuntimeError(
                f"ComfyUI /upload/image -> HTTP {e.code}: {body_text}") from e
        stored = out.get("name") or name
        sub = out.get("subfolder") or ""
        return f"{sub}/{stored}" if sub else stored

    def _run_workflow(self, workflow: dict, out_path: Path,
                      kinds=("videos", "gifs", "images"),
                      pace_seconds: float | None = None) -> Path:
        pace = self.pace_seconds if pace_seconds is None else pace_seconds
        if pace > 0 and self._last_gen_at is not None:
            remaining = pace - (self._clock() - self._last_gen_at)
            if remaining > 0:
                self._sleep(remaining)
        self.wait_ready()
        self._wait_queue_clear()
        queued = self._json("/prompt", {"prompt": workflow})
        prompt_id = queued["prompt_id"]
        waited = 0
        while True:
            history = self._json(f"/history/{prompt_id}")
            entry = history.get(prompt_id) or {}
            outputs = entry.get("outputs") or {}
            for node_out in outputs.values():
                for kind in kinds:
                    files = node_out.get(kind) or []
                    if files:
                        f = files[0]
                        q = urllib.parse.urlencode(
                            {"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                             "type": f.get("type", "output")})
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        out_path.write_bytes(self._bytes(f"/view?{q}"))
                        self._last_gen_at = self._clock()
                        return out_path
            if waited >= self.timeout_seconds:
                raise TimeoutError(f"ComfyUI job {prompt_id} did not finish")
            time.sleep(self.poll_seconds)
            waited += self.poll_seconds
