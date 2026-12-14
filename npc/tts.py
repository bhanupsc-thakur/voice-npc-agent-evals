"""Text-to-speech via NVIDIA Riva/Magpie TTS on build.nvidia.com (gRPC).

Reuses a persistent gRPC channel singleton per (uri, function_id) so time-to-first-audio
(TTFA) measures streaming synthesis latency instead of repeated TLS handshakes.
Strips *stage directions* before voicing so narration is never read aloud.
"""
import os, re, time, wave
import numpy as np

MOCK = os.getenv("NPC_MOCK", "0") == "1"
URI = os.getenv("NPC_TTS_URI", "grpc.nvcf.nvidia.com:443")
FUNCTION_ID = os.getenv("NPC_TTS_FUNCTION_ID", "877104f7-e885-42b9-8de8-f6e4c6303969")
VOICE = os.getenv("NPC_TTS_VOICE", "Magpie-Multilingual.EN-US.Leo")
RATE = 22050

STAGE_DIR_RE = re.compile(r"\*[^*]+\*")
THIRD_PERSON_PREFIX_RE = re.compile(r'^\s*Bhim\s+[a-z]+(?:,\s*|\.\s*)"?(.+?)"?\s*$', re.S)

_CLIENTS: dict[tuple[str, str], object] = {}


def is_mock() -> bool:
    return os.getenv("NPC_MOCK", "1" if MOCK else "0") == "1"


def has_stage_directions(text: str) -> bool:
    return bool(STAGE_DIR_RE.search(text or ""))


def clean_for_tts(text: str) -> str:
    """Remove *stage directions* and stray markdown before sending text to TTS."""
    if not text:
        return ""
    cleaned = STAGE_DIR_RE.sub(" ", text)
    m = THIRD_PERSON_PREFIX_RE.match(cleaned.strip())
    if m:
        cleaned = m.group(1)
    cleaned = cleaned.replace('"', "").replace("_", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _get_service(uri: str | None = None, function_id: str | None = None):
    uri = uri or URI
    function_id = function_id or FUNCTION_ID
    key = (uri, function_id)
    if key not in _CLIENTS:
        import riva.client
        auth = riva.client.Auth(
            None,
            use_ssl=uri.endswith(":443"),
            uri=uri,
            metadata_args=[
                ["function-id", function_id],
                ["authorization", f"Bearer {os.environ['NVIDIA_API_KEY']}"],
            ],
        )
        _CLIENTS[key] = riva.client.SpeechSynthesisService(auth)
    return _CLIENTS[key]


def reset_clients() -> None:
    _CLIENTS.clear()


def warmup() -> float:
    """Open and warm the persistent gRPC TTS channel once before timed eval calls."""
    if is_mock():
        return 0.0
    t0 = time.perf_counter()
    svc = _get_service()
    for _ in svc.synthesize_online("Ready.", voice_name=VOICE, language_code="en-US", sample_rate_hz=RATE):
        break
    return round(time.perf_counter() - t0, 3)


def speak(text: str, out_wav: str) -> dict:
    """Synthesize speech and return dict(ttfa_s, total_s, audio_s, spoken_text, stripped_stage_dir)."""
    spoken = clean_for_tts(text)
    stripped = has_stage_directions(text)
    if not spoken:
        spoken = text.strip()
    t0 = time.perf_counter()
    if is_mock():
        pcm = _mock_pcm(spoken)
        ttfa = 0.14
    else:
        svc = _get_service()
        chunks, ttfa = [], None
        for resp in svc.synthesize_online(
            spoken, voice_name=VOICE, language_code="en-US", sample_rate_hz=RATE
        ):
            if ttfa is None:
                ttfa = time.perf_counter() - t0
            chunks.append(resp.audio)
        pcm = b"".join(chunks)
        if ttfa is None:
            ttfa = time.perf_counter() - t0
    with wave.open(out_wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return {
        "ttfa_s": round(ttfa, 3),
        "total_s": round(time.perf_counter() - t0, 3),
        "audio_s": round(len(pcm) / 2 / RATE, 2),
        "spoken_text": spoken,
        "stripped_stage_dir": stripped,
    }


def _mock_pcm(text: str) -> bytes:
    dur = max(0.6, len(text.split()) * 0.32)
    t = np.linspace(0, dur, int(RATE * dur), endpoint=False)
    f = 140 + 30 * np.sin(2 * np.pi * 3 * t)
    sig = 0.25 * np.sin(2 * np.pi * f * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t) ** 2)
    return (sig * 32767).astype(np.int16).tobytes()
