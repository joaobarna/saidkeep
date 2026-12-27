"""Geração em lote: uma lista de falas entra, uma pasta de áudios com os nomes pedidos sai (jogos, apps, vídeos).

Lista (.json): {"nome": "artplay", "formato": "ogg", "taxa": 24000, "falas": [{"arquivo": "oi-arthur", "texto": "Oi, Arthur!", "idioma": "pt"}]}
`formato`, `taxa` e `idioma` são opcionais. Pode parar e continuar: só gera o que falta ou o que mudou de texto.
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .engines import Cancelled, get_engine
from .estilo import AUTO, resolve
from .profiles import ProfileStore, slug
from .render import FORMATS, SAMPLE_RATES, encode
from .synth import speak

MANIFEST = "lote.json"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,149}")  # vira nome de arquivo: sem pastas, pontos nem espaços
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)", re.I)  # nomes que o Windows não aceita


@dataclass(frozen=True)
class Item:
    file: str       # sem extensão
    text: str
    language: str = "pt"


@dataclass
class Batch:
    name: str
    items: list[Item] = field(default_factory=list)
    fmt: str = "ogg"
    sample_rate: int = 24000


def load_list(path: Path) -> Batch:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise ValueError(f"Não consegui ler a lista: {e}") from e
    if not isinstance(d, dict) or not isinstance(d.get("falas"), list) or not d["falas"]:
        raise ValueError("A lista não tem falas.")
    b = Batch(slug(str(d.get("nome") or Path(path).stem)), fmt=d.get("formato", "ogg"), sample_rate=d.get("taxa", 24000))
    if b.fmt not in FORMATS or b.sample_rate not in SAMPLE_RATES:
        raise ValueError(f"Formato ou taxa não suportados na lista: {b.fmt}, {b.sample_rate}")
    seen = set()
    for n, f in enumerate(d["falas"], 1):
        file, text = (str(f.get(k, "")).strip() for k in ("arquivo", "texto")) if isinstance(f, dict) else ("", "")
        file = file.removesuffix("." + FORMATS[b.fmt][3])
        if not _NAME.fullmatch(file) or _RESERVED.fullmatch(file):
            raise ValueError(f"Fala {n}: nome de arquivo inválido: {file!r}")
        if not text:
            raise ValueError(f"Fala {n} ({file}): sem texto")
        if file.lower() in seen:  # no Windows, maiúscula e minúscula são o mesmo arquivo
            raise ValueError(f"Fala {n}: o arquivo {file} aparece duas vezes")
        seen.add(file.lower())
        b.items.append(Item(file, text, str(f.get("idioma") or "pt")))
    return b


def keep_list(path: Path, folder: Path) -> Path:
    """Guarda uma cópia da lista em `folder`, para reabrir sem procurar o arquivo. Mesmo nome: a nova substitui a antiga."""
    dest = Path(folder) / f"{load_list(path).name}.json"
    if Path(path).resolve() != dest.resolve():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".novo")
        tmp.write_bytes(Path(path).read_bytes())
        os.replace(tmp, dest)
    os.utime(dest)  # a última usada fica em primeiro
    return dest


def kept_lists(folder: Path) -> list[tuple[Path, Batch]]:
    """As listas guardadas, da última usada para a mais antiga. Uma estragada fica de fora."""
    out = []
    for p in sorted(Path(folder).glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            out.append((p, load_list(p)))
        except ValueError:
            continue
    return out


def percent(done: int, total: int) -> int:
    """Arredonda para baixo: 100% só quando acabou mesmo."""
    return done * 100 // total if total else 0


def trim(audio: np.ndarray, sr: int, pad_s: float = 0.04) -> np.ndarray:
    """Tira o silêncio das pontas, para a fala entrar na hora do toque, com uma rampa curta contra estalo."""
    x = np.array(audio, dtype="float32").reshape(-1)
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak < 1e-6:
        return x
    loud, pad = np.where(np.abs(x) > 0.02 * peak)[0], int(pad_s * sr)
    x = x[max(0, loud[0] - pad):loud[-1] + 1 + pad]
    n = min(int(0.01 * sr), len(x) // 2)
    if n:
        x[:n] *= np.linspace(0, 1, n, dtype="float32")
        x[-n:] *= np.linspace(1, 0, n, dtype="float32")
    return x


def suspicious(text: str, seconds: float) -> bool:
    """Duração que não combina com o texto: o motor pode ter enrolado, repetido ou engolido palavras."""
    return seconds > 1.5 + 0.14 * len(text) or seconds < 0.03 * len(text)


class BatchJob:
    """Uma lista, uma voz e um motor, numa pasta. O `lote.json` da pasta guarda o que já foi gerado e com qual texto."""

    def __init__(self, batch: Batch, store: ProfileStore, voice: str, engine: str, out_dir: Path, style: str = ""):
        self.batch, self.store, self.engine, self.out = batch, store, engine, Path(out_dir)
        self.profile = store.get(voice)
        self.style = style  # vale para as próximas falas; as prontas ficam como estão (dá para misturar jeitos)
        self.styles = store.styles(voice)
        try:
            m = json.loads((self.out / MANIFEST).read_text(encoding="utf-8"))
            same = (m["voz"], m["motor"], m["taxa"]) == (voice, engine, batch.sample_rate)
            self.done: dict[str, dict] = m["falas"] if same else {}
        except (OSError, ValueError, KeyError, TypeError):
            self.done = {}

    def path(self, it: Item) -> Path:
        return self.out / f"{it.file}.{FORMATS[self.batch.fmt][3]}"

    def info(self, it: Item) -> dict | None:
        """O que se sabe da fala já gerada; None se falta gerar."""
        d = self.done.get(it.file)
        return d if d and d["texto"] == it.text and d["idioma"] == it.language and self.path(it).exists() else None

    def style_for(self, it: Item) -> str:
        return resolve(self.style, it.text, self.styles)

    def used(self, info: dict) -> str:
        """Jeito com que uma fala pronta foi feita; vazio (ou não anotado, nas primeiras versões) é o primeiro trecho."""
        return info.get("jeito") or (self.styles[0] if self.styles else "")

    def outdated(self, it: Item) -> bool:
        """No automático: pronta, mas com outro jeito que não o da frase. O que a pessoa refez escolhendo o jeito fica."""
        info = self.info(it)
        return bool(info) and self.style == AUTO and not info.get("escolhido") and self.used(info) != self.style_for(it)

    def pending(self) -> list[Item]:
        return [i for i in self.batch.items if self.info(i) is None or self.outdated(i)]

    def _save(self) -> None:
        m = {"voz": self.profile.id, "motor": self.engine, "taxa": self.batch.sample_rate, "falas": self.done}
        tmp = self.out / (MANIFEST + ".novo")
        tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.out / MANIFEST)

    def generate(self, it: Item, chosen: bool = False) -> dict:
        style = self.style_for(it)
        ref = self.store.reference(self.profile.id, style)
        res = speak(get_engine(self.engine), self.profile, ref, it.text, it.language)
        enc = encode(trim(res.audio, res.sample_rate), res.sample_rate, self.batch.fmt, self.batch.sample_rate)
        self.out.mkdir(parents=True, exist_ok=True)
        tmp = self.path(it).with_suffix(".novo")
        tmp.write_bytes(enc.data)
        os.replace(tmp, self.path(it))  # parar no meio nunca deixa um áudio pela metade
        self.done[it.file] = {"texto": it.text, "idioma": it.language, "jeito": style, "escolhido": chosen and self.style != AUTO,
                              "segundos": round(enc.duration_s, 2),
                              "conferir": suspicious(it.text, enc.duration_s)}
        self._save()
        return self.done[it.file]

    def run(self, items: list[Item], report: Callable[[Item, dict | None, str], None],
            cancelled: Callable[[], bool] = lambda: False, chosen: bool = False,
            begin: Callable[[Item], None] = lambda it: None) -> int:
        """Gera as falas pedidas (`chosen`: a pessoa escolheu estas a dedo). Uma que falha não para as outras, mas 3 seguidas param tudo. Devolve quantas falharam."""
        failed = streak = 0
        for it in items:
            if cancelled():
                raise Cancelled()
            begin(it)
            try:
                info = self.generate(it, chosen)
            except Exception as e:  # noqa: BLE001
                if cancelled():
                    raise Cancelled() from e
                failed, streak = failed + 1, streak + 1
                report(it, None, str(e) or type(e).__name__)
                if streak == 3:
                    raise
                continue
            streak = 0
            report(it, info, "")
        return failed

    def export_zip(self, dest: Path) -> int:
        """Um .zip só com os áudios da lista (mais o lote.json), pronto para levar ao outro app."""
        ready = [i for i in self.batch.items if self.info(i)]
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_STORED) as z:
            for i in ready:
                z.write(self.path(i), self.path(i).name)
            z.write(self.out / MANIFEST, MANIFEST)
        return len(ready)
