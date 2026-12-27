"""Do texto ao áudio: divide em frases, chama o motor e devolve o áudio com a marcação de tempo de cada frase."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from .engines import get_engine
from .estilo import resolve
from .profiles import Profile, ProfileStore, Reference
from .render import DEFAULT_FORMAT, DEFAULT_RATE, FORMATS, SAMPLE_RATES, Encoded, encode


class Engine(Protocol):
    name: str
    sample_rate: int

    def synthesize(self, text: str, ref: Reference, language: str) -> np.ndarray:
        """Áudio mono float32 de UMA frase, na `sample_rate` do motor (válida depois da primeira fala)."""


class ToneEngine:
    """Motor de teste: um tom por frase. Serve para desenvolver o app de destino sem placa de vídeo nem modelo."""
    name, sample_rate = "teste", 24000

    def synthesize(self, text: str, ref: Reference, language: str) -> np.ndarray:
        n = int(self.sample_rate * max(0.4, 0.06 * len(text)))
        t = np.arange(n) / self.sample_rate
        return (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")


@dataclass
class Result:
    audio: np.ndarray
    sample_rate: int
    segments: list[dict] = field(default_factory=list)


_SENT = re.compile(r"(?<=[.!?…])\s+|\n+")


def split_sentences(text: str, max_chars: int = 300) -> list[str]:
    """Frases curtas rendem voz melhor e dão marcação de tempo; frase longa demais é cortada em vírgulas/espaços."""
    out: list[str] = []
    for s in (x.strip() for x in _SENT.split(text) if x and x.strip()):
        while len(s) > max_chars:
            cut = max(s.rfind(", ", 0, max_chars), s.rfind(" ", 0, max_chars))
            cut = cut if cut > 0 else max_chars
            out.append(s[:cut].strip(" ,"))
            s = s[cut:].strip(" ,")
        out.append(s)
    return [s for s in out if s]


def speak(engine: Engine, profile: Profile, ref: Reference, text: str, language: str | None = None,
          pause_s: float = 0.25) -> Result:
    sents = split_sentences(text)
    if not sents:
        raise ValueError("O texto está vazio.")
    audios = [np.asarray(engine.synthesize(s, ref, language or profile.language), dtype="float32").reshape(-1) for s in sents]
    sr, gap = engine.sample_rate, np.zeros(int(engine.sample_rate * pause_s), dtype="float32")
    parts, segs, pos = [], [], 0
    for i, (s, a) in enumerate(zip(sents, audios)):
        segs.append({"text": s, "start": round(pos / sr, 3), "end": round((pos + len(a)) / sr, 3)})
        parts.append(a)
        pos += len(a)
        if i < len(sents) - 1:
            parts.append(gap)
            pos += len(gap)
    return Result(np.concatenate(parts), sr, segs)


def render(store: ProfileStore, voice: str, text: str, engine_name: str | None = None, language: str | None = None,
           fmt: str = DEFAULT_FORMAT, sample_rate: int = DEFAULT_RATE, style: str = "") -> tuple[Encoded, dict]:
    """Ponto único usado pela API, pela linha de comando e por outros apps Python. Retorna (áudio codificado, metadados)."""
    profile = store.get(voice)
    if fmt not in FORMATS or sample_rate not in SAMPLE_RATES:  # confere antes: falar demora
        encode(np.zeros(1, dtype="float32"), sample_rate, fmt, sample_rate)
    style = resolve(style, text, store.styles(voice))
    ref = store.reference(voice, style)
    if engine_name is None:
        from ..config import Config
        engine_name = Config.load().voice_engine
    res = speak(get_engine(engine_name), profile, ref, text, language)
    enc = encode(res.audio, res.sample_rate, fmt, sample_rate)
    meta = {"version": 1, "voice": profile.id, "engine": engine_name, "style": style, "language": language or profile.language,
            "text": text, "format": fmt, "sample_rate": enc.sample_rate, "duration_s": round(enc.duration_s, 3),
            "segments": res.segments}
    return enc, meta
