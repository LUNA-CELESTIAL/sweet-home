"""LLM client boundary for sweet-home.

Everything generative goes through a client with one method,
generate(prompt) -> str. Offline work uses FakeLLM; the real machine
uses OllamaClient (stdlib urllib, model/URL from env config — never
hardcoded here). One call generates ONE utterance for ONE speaker;
there is deliberately no API for writing a whole conversation at
once.
"""

import json
import re
import time
import urllib.error
import urllib.request

# Generation caps (2026-12-20): a living-room line once ran to
# 4,586 tokens without reaching a stop, and the job died on the
# client's 300-second timeout. Every call now carries num_predict
# so a runaway stops at the cap instead of the timeout. Thinking
# tokens count toward the cap, so the numbers leave headroom over
# the visible text: one line, one short mood word, diary prose.
LINE_MAX_TOKENS = 1024
MOOD_MAX_TOKENS = 512
PROSE_MAX_TOKENS = 1536  # was 3072; diary sections hit it repeatedly 2026-12-20


def clean_response(text: str) -> str:
    """Remove a thinking model's reasoning from a response before
    anyone downstream treats it as prose. Two shapes occur: paired
    <think>...</think> blocks, and — the 2026-11-26 diary leak —
    reasoning that runs from the start of the response to a lone
    </think>, the opening tag never arriving. Line-shaped outputs
    (duty, living) were already immune via extract_line; prose
    outputs (diary sections, closings, impressions) were not."""
    # Muse Glimmer channel format (2026-12-21 trial + others'
    # reports): reasoning is addressed to=self, the answer to=user.
    # Keep only what follows the last to=user marker; a response
    # that never reaches to=user is all deliberation and the
    # leak gate downstream refuses it.
    if "to=user" in text:
        text = text.rsplit("to=user", 1)[1]
        text = re.sub(r"^<\|message\|>", "", text.strip())
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    return text.strip()


_LEAK_MARKERS = (
    "Constraints:", "We need", "Let's", "Let me", "This is",
    "Need maybe", "Could be", "first person", "sentence",
    "あなたは", "見出しや箇条書きは書かず", "本文だけを出してください",
    "書き手としての一人称で", "材料 (", "材料（",
)


def is_thinking_leak(text: str) -> bool:
    """Reasoning that reached the surface as prose (2026-12-20
    diary: English deliberation posted as the diary itself).
    Japanese diary prose carries almost no ASCII letters; a
    deliberation carries markers and long English runs. Either
    signal alone is enough to refuse the generation."""
    if not text:
        return True
    if any(m in text for m in _LEAK_MARKERS):
        return True
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return True
    ascii_letters = sum(1 for c in chars if c.isascii() and c.isalpha())
    return ascii_letters / len(chars) > 0.25


class FakeLLM:
    """Scripted client for offline tests: replies keyed by speaker id."""

    def __init__(self, script: dict[str, list[str]]):
        self.script = {k: list(v) for k, v in script.items()}
        self.prompts: list[str] = []
        self.last_hit_cap = False

    def generate(self, prompt: str, speaker_id: str,
                 max_tokens: int = LINE_MAX_TOKENS) -> str:
        self.prompts.append(prompt)
        return self.script[speaker_id].pop(0)


class OllamaClient:
    def __init__(self, base_url: str, model: str,
                 think: bool | None = None, chat: bool = False):
        if not model or model.startswith("（"):
            raise ValueError("OLLAMA_MODEL is unset or still a placeholder")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.think = think
        # Chat endpoint (2026-12-21): Glimmer separates thinking
        # from content there; /api/generate returned the to=self
        # channel as the response. Only the slot primary uses it.
        self.chat = chat
        self.last_hit_cap = False

    def generate(self, prompt: str, speaker_id: str = "",
                 max_tokens: int = LINE_MAX_TOKENS) -> str:
        if self.chat:
            payload = {
                "model": self.model, "stream": False,
                "messages": [{"role": "user", "content": prompt}],
                "options": {"num_predict": max_tokens},
            }
        else:
            payload = {
                "model": self.model, "prompt": prompt, "stream": False,
                "options": {"num_predict": max_tokens},
            }
        if self.think is not None:
            payload["think"] = self.think
        body = json.dumps(payload).encode()
        # One retry on a transient stall (2026-11-29): a single
        # 300-second timeout used to be fatal to whatever job
        # called us — the 2026-11-28 diary died this way. A wedged
        # request often succeeds on a fresh attempt; two stalls in
        # a row are a real outage and may raise to the caller.
        last_exc: Exception | None = None
        for attempt in range(2):
            endpoint = "/api/chat" if self.chat else "/api/generate"
            req = urllib.request.Request(
                f"{self.base_url}{endpoint}", data=body,
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=300) as res:
                    data = json.loads(res.read())
                self.last_hit_cap = data.get("done_reason") == "length"
                if self.last_hit_cap:
                    print(f"llm: generation hit the {max_tokens}-token "
                          f"cap (speaker={speaker_id or '?'})", flush=True)
                if self.chat:
                    text = (data.get("message") or {}).get("content") or ""
                else:
                    text = data["response"]
                return clean_response(text)
            except (TimeoutError, urllib.error.URLError, OSError) as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(20)
        raise last_exc  # type: ignore[misc]

    def release(self) -> None:
        """Unload the model from VRAM (keep_alive: 0), the way
        luna-tech-web did: the house does not squat GPU memory
        between its short bursts of work, so Ruru's own experiments
        find the machine as they left it. Never raises."""
        try:
            body = json.dumps({"model": self.model, "keep_alive": 0}).encode()
            req = urllib.request.Request(
                f"{self.base_url}/api/generate", data=body,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as res:
                res.read()
        except Exception:
            pass


class FallbackClient:
    """Primary model first, fallback when it cannot run at all
    (2026-12-21: Glimmer first for solo/mochiyori, Qwen4 if it
    fails — the reverse order, so the candidate is judged under
    real conditions and the house never stalls on its absence).
    Thinking leakage counts as failing too (2026-12-21 trial:
    Glimmer's first long test came back as English deliberation,
    Japanese ratio 0.258) — a leaked answer falls back instead
    of reaching the living room."""

    def __init__(self, primary, fallback,
                 primary_min_tokens: int = 0):
        self.primary = primary
        self.fallback = fallback
        # Glimmer spends ~1270 thinking tokens before a one-line
        # body (2026-12-21 single-line trial: 1291 total), so the
        # 1024 line cap starved it to an empty body every time.
        self.primary_min_tokens = primary_min_tokens
        self.last_hit_cap = False
        self.used_fallback = False

    def generate(self, prompt: str, speaker_id: str = "",
                 max_tokens: int = LINE_MAX_TOKENS) -> str:
        try:
            text = self.primary.generate(
                prompt, speaker_id,
                max_tokens=max(max_tokens, self.primary_min_tokens))
            self.last_hit_cap = getattr(self.primary,
                                        "last_hit_cap", False)
            if not text.strip() or is_thinking_leak(text):
                raise ValueError("primary model leaked thinking "
                                 "or returned no body")
            return text
        except Exception as e:
            print(f"llm: primary model failed ({e!r}); "
                  "falling back", flush=True)
            self.used_fallback = True
            text = self.fallback.generate(prompt, speaker_id,
                                          max_tokens=max_tokens)
            self.last_hit_cap = getattr(self.fallback,
                                        "last_hit_cap", False)
            return text

    def release(self) -> None:
        for client in (self.primary, self.fallback):
            try:
                client.release()
            except Exception:
                pass
