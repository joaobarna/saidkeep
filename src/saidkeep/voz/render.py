"""Formato de saída: o mesmo áudio em qualquer taxa e formato que o app de destino pedir."""
from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np

# nome -> (formato do soundfile, subtipo, mime, extensão)
FORMATS = {
    "wav": ("WAV", "PCM_16", "audio/wav", "wav"),          # padrão: serve para quase tudo (Unity, Premiere, DaVinci…)
    "wav24": ("WAV", "PCM_24", "audio/wav", "wav"),        # edição de vídeo/áudio profissional
    "wavf32": ("WAV", "FLOAT", "audio/wav", "wav"),
    "flac": ("FLAC", "PCM_16", "audio/flac", "flac"),      # sem perdas, menor
    "ogg": ("OGG", "VORBIS", "audio/ogg", "ogg"),          # jogos (Unity, Godot) e web: leve
}
SAMPLE_RATES = (16000, 22050, 24000, 32000, 44100, 48000)  # 48000 é o padrão de vídeo; 44100, de música/jogos
DEFAULT_FORMAT, DEFAULT_RATE = "wav", 48000


@dataclass(frozen=True)
class Encoded:
    data: bytes
    mime: str
    ext: str
    sample_rate: int
    duration_s: float


def resample(audio: np.ndarray, sr: int, target: int) -> np.ndarray:
    if sr == target:
        return audio
    import soxr
    return soxr.resample(audio, sr, target)


def normalize_peak(audio: np.ndarray, peak_db: float = -1.0) -> np.ndarray:
    """Leva o pico a -1 dBFS (sem estourar e sem silenciar): volume parecido entre as frases."""
    m = float(np.max(np.abs(audio))) if len(audio) else 0.0
    return audio if m < 1e-6 else (audio * (10 ** (peak_db / 20) / m)).astype("float32")


def encode(audio: np.ndarray, sr: int, fmt: str = DEFAULT_FORMAT, target_sr: int = DEFAULT_RATE) -> Encoded:
    import soundfile as sf

    if fmt not in FORMATS:
        raise ValueError(f"Formato '{fmt}' desconhecido. Use: {', '.join(FORMATS)}.")
    if target_sr not in SAMPLE_RATES:
        raise ValueError(f"Taxa {target_sr} não suportada. Use: {', '.join(map(str, SAMPLE_RATES))}.")
    audio = np.asarray(audio, dtype="float32").reshape(-1)
    out = normalize_peak(resample(audio, sr, target_sr))
    kind, subtype, mime, ext = FORMATS[fmt]
    buf = io.BytesIO()
    sf.write(buf, out, target_sr, format=kind, subtype=subtype)
    return Encoded(buf.getvalue(), mime, ext, target_sr, len(out) / target_sr)
