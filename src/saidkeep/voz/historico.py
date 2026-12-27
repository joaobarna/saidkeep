"""Histórico das falas geradas: as avulsas (`voz/falas`) e os lotes (`voz/lotes`). Lista, copia para outra pasta e exclui."""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .batch import MANIFEST
from .profiles import slug
from .render import FORMATS

_EXTS = {f[3] for f in FORMATS.values()}


@dataclass(frozen=True)
class Speech:
    path: Path
    text: str
    style: str
    seconds: float
    when: datetime
    engine: str = ""
    batch: Path | None = None  # pasta do lote; None = fala avulsa

    @property
    def nice_name(self) -> str:
        """Avulsa: o começo do texto. De um lote: o nome que o outro app espera."""
        return self.path.name if self.batch else slug(self.text[:50]) + self.path.suffix


@dataclass
class Group:
    name: str
    folder: Path
    items: list[Speech] = field(default_factory=list)
    is_batch: bool = False


def _read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _when(p: Path) -> datetime:
    return datetime.fromtimestamp(p.stat().st_mtime)


def load(speeches: Path, batches: Path) -> list[Group]:
    """Falas avulsas primeiro, depois um grupo por lote; o mais novo em cima. Só entra o que ainda existe no disco."""
    single = Group("Falas avulsas", Path(speeches))
    for p in Path(speeches).glob("*.*") if Path(speeches).is_dir() else []:
        if p.suffix.lstrip(".") in _EXTS:
            m = _read(p.with_suffix(".json"))
            single.items.append(Speech(p, str(m.get("text") or p.stem), str(m.get("style") or ""),
                                       float(m.get("duration_s") or 0), _when(p), str(m.get("engine") or "")))
    single.items.sort(key=lambda s: s.when, reverse=True)
    groups = []
    for d in Path(batches).iterdir() if Path(batches).is_dir() else []:
        m = _read(d / MANIFEST)
        falas = m.get("falas")
        if not isinstance(falas, dict):
            continue
        audio = {p.stem: p for p in d.iterdir() if p.suffix.lstrip(".") in _EXTS}
        g = Group(f"Lote {d.name.split('_')[0]}", d, is_batch=True)
        for file, f in falas.items():
            if file in audio:
                p = audio[file]
                g.items.append(Speech(p, str(f.get("texto") or file), str(f.get("jeito") or ""), float(f.get("segundos") or 0),
                                      _when(p), str(m.get("motor") or ""), d))
        if g.items:
            groups.append(g)
    groups.sort(key=lambda g: max(s.when for s in g.items), reverse=True)
    return ([single] if single.items else []) + groups


def _free(dest: Path) -> Path:
    n, p = 1, dest
    while p.exists():
        n += 1
        p = dest.with_stem(f"{dest.stem}-{n}")
    return p


def copy_to(items: list[Speech], folder: Path) -> list[Path]:
    """Copia para `folder` sem sobrescrever nada que já esteja lá."""
    out = []
    for s in items:
        dest = _free(Path(folder) / s.nice_name)
        shutil.copyfile(s.path, dest)
        out.append(dest)
    return out


def delete(items: list[Speech], trash=None) -> None:
    """Manda os áudios para a Lixeira. Num lote, a fala volta a constar como "falta gerar"."""
    if trash is None:
        from send2trash import send2trash as trash
    gone: dict[Path, set[str]] = {}
    try:
        for s in items:
            trash(str(s.path))
            if s.batch:
                gone.setdefault(s.batch, set()).add(s.path.stem)
            elif s.path.with_suffix(".json").exists():
                trash(str(s.path.with_suffix(".json")))
    finally:  # uma falha no meio não deixa o lote.json citando o que já saiu
        for folder, files in gone.items():
            m = _read(folder / MANIFEST)
            m["falas"] = {k: v for k, v in m.get("falas", {}).items() if k not in files}
            tmp = folder / (MANIFEST + ".novo")
            tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, folder / MANIFEST)
