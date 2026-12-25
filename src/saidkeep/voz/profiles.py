"""Perfis de voz: uma pasta por voz, com o molde e um perfil.json. Ficam na pasta de dados do app, fora do git."""
from __future__ import annotations

import json
import re
import shutil
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class Profile:
    id: str
    name: str
    created: str
    language: str = "pt"
    engine: str = ""            # motor com que a voz foi preparada (vazio = qualquer um)
    consent: bool = False       # o dono confirmou que a voz é dele


@dataclass(frozen=True)
class Reference:
    """O que o motor usa para imitar a voz: um áudio curto e o texto exato dito nele (vazio se não se sabe)."""
    audio: Path
    text: str = ""


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "voz"


class ProfileStore:
    def __init__(self, root: Path | None = None):
        if root is None:
            from ..runtime import data_dir
            root = data_dir() / "voz" / "perfis"
        self.root = Path(root)

    def molde_path(self, voice_id: str) -> Path:
        return self.root / voice_id / "molde.wav"

    def create(self, name: str, molde: Path, consent: bool, language: str = "pt", engine: str = "") -> Profile:
        """Só a SUA voz: `consent` precisa ser True (a tela do app pergunta). O molde é copiado para a pasta do perfil."""
        if not consent:
            raise ValueError("Confirme que a voz é sua: o Voz Avatar só cria perfil da própria voz do usuário.")
        molde = Path(molde)
        if not molde.is_file():
            raise ValueError(f"Molde não encontrado: {molde}")
        vid, n = slug(name), 1
        while (self.root / vid).exists():
            n += 1
            vid = f"{slug(name)}-{n}"
        folder = self.root / vid
        folder.mkdir(parents=True)
        shutil.copyfile(molde, folder / "molde.wav")
        p = Profile(vid, name.strip(), datetime.now().isoformat(timespec="seconds"), language, engine, True)
        (folder / "perfil.json").write_text(json.dumps(asdict(p), ensure_ascii=False, indent=1), encoding="utf-8")
        return p

    def get(self, voice_id: str) -> Profile:
        if not re.fullmatch(r"[a-z0-9-]+", voice_id or ""):  # nada de caminhos livres
            raise KeyError(voice_id)
        try:
            data = json.loads((self.root / voice_id / "perfil.json").read_text(encoding="utf-8"))
            return Profile(**data)
        except (OSError, ValueError, TypeError) as e:
            raise KeyError(voice_id) from e

    def _takes(self, voice_id: str) -> dict[str, Reference]:
        """Trechos gravados do roteiro: jeito de falar -> áudio e texto lido, na ordem do roteiro."""
        takes, out = self.root / self.get(voice_id).id / "tomadas", {}
        try:
            for item in json.loads((takes / "roteiro.json").read_text(encoding="utf-8")):
                audio = takes / Path(item["file"]).name
                if audio.is_file():
                    out.setdefault(str(item.get("style") or "Normal"), Reference(audio, item["text"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return out

    def styles(self, voice_id: str) -> list[str]:
        return list(self._takes(voice_id))

    def reference(self, voice_id: str, style: str = "") -> Reference:
        """O trecho que o motor imita. Sem `style`, o primeiro gravado (o "Normal", se existir); sem trechos, o molde inteiro."""
        takes = self._takes(voice_id)
        if style:
            for name, ref in takes.items():
                if name.casefold() == style.casefold():
                    return ref
            raise ValueError(f"Esta voz não tem o jeito de falar '{style}'. Tem: {', '.join(takes) or 'nenhum'}.")
        return next(iter(takes.values()), Reference(self.molde_path(voice_id)))

    def list(self) -> list[Profile]:
        out = []
        for d in sorted(self.root.iterdir()) if self.root.exists() else []:
            try:
                out.append(self.get(d.name))
            except KeyError:
                continue
        return out

    def delete(self, voice_id: str) -> None:
        self.get(voice_id)
        shutil.rmtree(self.root / voice_id)
