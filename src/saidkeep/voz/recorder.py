"""Gravador do molde de voz: qualidade própria (24 ou 48 kHz), separado do gravador das reuniões (16 kHz).

Sem tratamento nenhum no áudio (nada de cancelamento de ruído ou ganho automático): o motor de voz copia o que ouvir.
"""
from __future__ import annotations

import json
import queue
import shutil
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# nome -> (rótulo, taxa em Hz, subtipo do WAV)
QUALITIES = {
    "padrao": ("Padrão · 24 kHz, 16 bits", 24000, "PCM_16"),   # a taxa nativa dos motores de voz atuais
    "alta": ("Alta · 48 kHz, 24 bits", 48000, "PCM_24"),       # arquivo de estúdio; é reduzido na hora de usar o motor
}
DEFAULT_QUALITY = "alta"
GAP_S = 0.4  # silêncio entre as frases ao montar o molde


@dataclass(frozen=True)
class Report:
    seconds: float
    peak_db: float
    speech_db: float      # nível médio só dos trechos com fala
    noise_db: float       # nível do "silêncio" (ruído de fundo)
    clipped: int          # amostras no talo
    warnings: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.warnings


def _db(x: float) -> float:
    return 20 * np.log10(max(float(x), 1e-9))


def analyze(audio: np.ndarray, sr: int) -> Report:
    """Confere a gravação: curta demais, estourada, baixa, com ruído. Os limites são pontos de partida a ajustar no uso."""
    a = np.asarray(audio, dtype="float32").reshape(-1)
    secs = len(a) / sr
    if len(a) == 0:
        return Report(0.0, -120.0, -120.0, -120.0, 0, ("Nada foi gravado.",))
    frame = max(int(sr * 0.02), 1)
    n = len(a) // frame
    rms = np.sqrt((a[: n * frame].reshape(n, frame) ** 2).mean(axis=1)) if n else np.array([np.sqrt((a ** 2).mean())])
    noise = float(np.percentile(rms, 10))
    voiced = rms[rms > max(noise * 4, 10 ** (-50 / 20))]
    speech = float(np.sqrt((voiced ** 2).mean())) if len(voiced) else 0.0
    peak = float(np.abs(a).max())
    clipped = int((np.abs(a) >= 0.999).sum())
    w: list[str] = []
    if secs < 1.0:
        w.append("Gravação muito curta.")
    if clipped >= 3 or peak >= 0.999:
        w.append("O som estourou (volume alto demais): afaste-se do microfone ou baixe o ganho e regrave.")
    if len(voiced) == 0 or _db(speech) < -32:
        w.append("Volume baixo: fale mais perto do microfone ou aumente o ganho do microfone no Windows.")
    if _db(noise) > -50:
        w.append("Ruído de fundo alto: procure um lugar mais silencioso e desligue ventilador/ar-condicionado.")
    return Report(round(secs, 2), round(_db(peak), 1), round(_db(speech), 1), round(_db(noise), 1), clipped, tuple(w))


class Capture:
    """Acumula o áudio do microfone, já convertido para a taxa de gravação escolhida (mono, float32)."""

    def __init__(self, native_rate: int, channels: int, quality: str = DEFAULT_QUALITY):
        import soxr

        if quality not in QUALITIES:
            raise ValueError(f"Qualidade '{quality}' desconhecida. Use: {', '.join(QUALITIES)}.")
        self.quality, self.sr = quality, QUALITIES[quality][1]
        self.channels = max(int(channels), 1)
        self._rs = soxr.ResampleStream(native_rate, self.sr, 1, dtype="float32")
        self._chunks: list[np.ndarray] = []
        self.q: queue.Queue = queue.Queue()  # blocos novos, para o medidor de nível da tela

    def push(self, raw: bytes) -> None:
        x = np.frombuffer(raw, dtype=np.float32).reshape(-1, self.channels).mean(axis=1)
        y = self._rs.resample_chunk(x)
        if len(y):
            self._chunks.append(y)
            self.q.put(y)

    def audio(self) -> np.ndarray:
        tail = self._rs.resample_chunk(np.zeros(0, dtype="float32"), last=True)
        if len(tail):
            self._chunks.append(tail)
        return np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype="float32")


class MicRecorder:
    """Abre o microfone escolhido (WASAPI) e grava até `stop()`. Só funciona no Windows."""

    def __init__(self, device: dict, quality: str = DEFAULT_QUALITY):
        self.device = device
        self.cap = Capture(int(device["defaultSampleRate"]), int(device["maxInputChannels"]), quality)
        self._pa = self._stream = None

    @property
    def sr(self) -> int:
        return self.cap.sr

    def start(self) -> None:
        import pyaudiowpatch as pa

        rate = int(self.device["defaultSampleRate"])
        self._pa = pa.PyAudio()
        try:
            self._stream = self._pa.open(
                format=pa.paFloat32, channels=self.cap.channels, rate=rate, input=True,
                input_device_index=self.device["index"], frames_per_buffer=int(rate * 0.05),
                stream_callback=lambda data, frames, info, status: (self.cap.push(data), (None, pa.paContinue))[1])
        except Exception:
            self._pa.terminate()
            self._pa = None
            raise

    def level_db(self) -> float:
        """Nível (pico, dBFS) do que chegou desde a última chamada; para o medidor da tela."""
        peak = 0.0
        while True:
            try:
                peak = max(peak, float(np.abs(self.cap.q.get_nowait()).max()))
            except queue.Empty:
                return _db(peak)

    def stop(self) -> np.ndarray:
        if self._stream is not None:
            self._stream.stop_stream()
            self._stream.close()
            self._pa.terminate()
            self._stream = self._pa = None
        return self.cap.audio()


def save_wav(path: Path, audio: np.ndarray, sr: int, quality: str) -> None:
    import soundfile as sf

    sf.write(str(path), np.clip(audio, -1.0, 1.0), sr, subtype=QUALITIES[quality][2])


class MoldeSession:
    """Uma sessão de gravação do molde: uma tomada por frase do roteiro, regravável, e a montagem final."""

    def __init__(self, folder: Path, script: list[tuple[str, str]], quality: str = DEFAULT_QUALITY):
        self.folder, self.script, self.quality = Path(folder), script, quality
        self.sr = QUALITIES[quality][1]
        self.folder.mkdir(parents=True, exist_ok=True)

    def take_path(self, i: int) -> Path:
        return self.folder / f"{i + 1:02d}.wav"

    def save_take(self, i: int, audio: np.ndarray) -> Report:
        if not 0 <= i < len(self.script):
            raise IndexError(i)
        save_wav(self.take_path(i), audio, self.sr, self.quality)  # regravar sobrescreve a tomada
        return analyze(audio, self.sr)

    def done(self) -> list[bool]:
        return [self.take_path(i).exists() for i in range(len(self.script))]

    def total_seconds(self) -> float:
        import soundfile as sf

        return sum(sf.info(str(self.take_path(i))).duration for i, d in enumerate(self.done()) if d)

    def assemble(self, dest: Path) -> Path:
        """Junta as tomadas gravadas, com uma pausa curta entre elas, num único molde.wav."""
        import soundfile as sf

        parts, gap = [], np.zeros(int(self.sr * GAP_S), dtype="float32")
        for i, d in enumerate(self.done()):
            if d:
                data, _ = sf.read(str(self.take_path(i)), dtype="float32")
                parts += [data, gap]
        if not parts:
            raise ValueError("Grave ao menos uma frase do roteiro.")
        save_wav(Path(dest), np.concatenate(parts[:-1]), self.sr, self.quality)
        return Path(dest)

    def finish(self, store, name: str, consent: bool):
        """Cria o perfil com o molde montado e guarda as tomadas com o texto lido (o motor pode pedir áudio + texto)."""
        molde = self.assemble(self.folder / "molde.wav")
        profile = store.create(name, molde, consent=consent)
        dest = store.root / profile.id / "tomadas"
        dest.mkdir()
        items = []
        for i, d in enumerate(self.done()):
            if d:
                shutil.copyfile(self.take_path(i), dest / self.take_path(i).name)
                items.append({"file": self.take_path(i).name, "style": self.script[i][0], "text": self.script[i][1]})
        (dest / "roteiro.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        self.clear()
        return profile

    def clear(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
