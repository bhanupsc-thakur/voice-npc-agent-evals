"""Text-to-speech via NVIDIA Riva/Magpie TTS on build.nvidia.com (gRPC), streamed so
we can measure time-to-first-audio. The function id comes from the model's page on
build.nvidia.com (set NPC_TTS_FUNCTION_ID); point NPC_TTS_URI at a local Riva/NIM
server to run on-device instead."""
import os, time, wave
import numpy as np

MOCK = os.getenv("NPC_MOCK", "0") == "1"
URI = os.getenv("NPC_TTS_URI", "grpc.nvcf.nvidia.com:443")
FUNCTION_ID = os.getenv("NPC_TTS_FUNCTION_ID", "877104f7-e885-42b9-8de8-f6e4c6303969")
VOICE = os.getenv("NPC_TTS_VOICE", "Magpie-Multilingual.EN-US.Aria")
RATE = 22050


def speak(text, out_wav):
    """Returns dict(ttfa_s, total_s, audio_s)."""
    t0 = time.time()
    if MOCK:
        pcm = _mock_pcm(text)
        ttfa = 0.12
    else:
        import riva.client
        auth = riva.client.Auth(None, use_ssl=URI.endswith(":443"), uri=URI, metadata_args=[
            ["function-id", FUNCTION_ID], ["authorization", f"Bearer {os.environ['NVIDIA_API_KEY']}"]])
        svc = riva.client.SpeechSynthesisService(auth)
        chunks, ttfa = [], None
        for resp in svc.synthesize_online(text, voice_name=VOICE, language_code="en-US",
                                          sample_rate_hz=RATE):
            if ttfa is None:
                ttfa = time.time() - t0
            chunks.append(resp.audio)
        pcm = b"".join(chunks)
    with wave.open(out_wav, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm)
    return {"ttfa_s": round(ttfa, 3), "total_s": round(time.time() - t0, 3),
            "audio_s": round(len(pcm) / 2 / RATE, 2)}


def _mock_pcm(text):
    dur = max(0.6, len(text.split()) * 0.32)
    t = np.linspace(0, dur, int(RATE * dur), endpoint=False)
    f = 140 + 30 * np.sin(2 * np.pi * 3 * t)
    sig = 0.25 * np.sin(2 * np.pi * f * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t) ** 2)
    return (sig * 32767).astype(np.int16).tobytes()
