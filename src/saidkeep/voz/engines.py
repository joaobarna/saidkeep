"""Os motores de voz: quais existem, qual é o recomendado, como instalar, escolher e usar.

Cada motor vive num ambiente Python só dele (as dependências são incompatíveis entre si e pesadas demais para o instalador):
%APPDATA%\\saidkeep\\voz\\motores\\<motor>\\{env,modelos}. O app fala com ele por um processo à parte (motores/worker.py).
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..cuda_setup import Cancelled, _download, wheel_info
from .profiles import Reference

log = logging.getLogger(__name__)
UV_VERSION = "0.14.0"
PYTHON = "3.11"
HERE = Path(__file__).resolve().parent / "motores"
NEED_GB = 20  # folga em disco para instalar um motor (pacotes, modelos e temporários)


class EngineError(ValueError):
    """`details`: o fim do registro do motor, para mostrar em "Ver detalhes"."""

    def __init__(self, message: str, details: str = ""):
        super().__init__(message)
        self.details = details


@dataclass(frozen=True)
class EngineSpec:
    id: str
    label: str
    note: str
    torch_backend: str
    lock_version: str          # muda quando a lista de pacotes ou o modelo mudar: força reinstalar
    recommended: bool = False
    no_binary: tuple[str, ...] = ()   # só estes pacotes podem ser compilados na instalação

    @property
    def lock(self) -> Path:
        return HERE / f"{self.id}.txt"


# Só entram aqui motores que falam português. A ordem é a da tela.
ENGINES = {e.id: e for e in (
    EngineSpec("qwen3", "Qwen3-TTS 1.7B", "Projeto ativo (Alibaba), licença Apache 2.0. Usa o áudio e o texto que você leu.",
               "cu126", "1", recommended=True, no_binary=("sox",)),
    EngineSpec("chatterbox", "Chatterbox pt-BR",
               "Modelo só para português do Brasil, licença MIT. Sem manutenção desde agosto de 2026; "
               "põe uma marca-d'água inaudível no áudio.", "cu124", "1"),
)}
DEFAULT_ENGINE = next(e.id for e in ENGINES.values() if e.recommended)


def engines_dir() -> Path:
    from ..runtime import data_dir
    return data_dir() / "voz" / "motores"


def spec(engine_id: str) -> EngineSpec:
    if engine_id not in ENGINES:
        raise EngineError(f"Motor '{engine_id}' desconhecido. Use: {', '.join(ENGINES)}.")
    return ENGINES[engine_id]


def _python(engine_id: str) -> Path:
    env = engines_dir() / engine_id / "env"
    return env / "Scripts" / "python.exe" if os.name == "nt" else env / "bin" / "python"


def _marker(engine_id: str) -> Path:
    return engines_dir() / engine_id / f".ok-{spec(engine_id).lock_version}"


def installed(engine_id: str) -> bool:
    return _marker(engine_id).exists() and _python(engine_id).exists()


def _without_app(env: dict[str, str], app_dirs: list[Path]) -> dict[str, str]:
    """Tira do ambiente o que é do próprio app: as DLLs dele (outro Python, outra CUDA) derrubariam o Python do motor.

    O app instalado (PyInstaller) põe a pasta dele no PATH e nas variáveis do Qt, e a transcrição põe as DLLs da CUDA."""
    roots = [os.path.normcase(os.path.abspath(d)) for d in app_dirs]

    def ours(p: str) -> bool:
        # só caminho completo: com o app aberto na pasta dele, um valor comum ("AMD64") viraria "pasta do app\AMD64"
        q = os.path.normcase(os.path.abspath(p)) if os.path.isabs(p) else ""
        return any(q == r or q.startswith(r + os.sep) for r in roots)
    out = {}
    for k, v in env.items():
        if k.upper() == "PATH":
            out[k] = os.pathsep.join(p for p in v.split(os.pathsep) if p and not ours(p))
        elif not any(ours(p) for p in v.split(os.pathsep)):
            out[k] = v
    return out


def _app_dirs() -> list[Path]:
    from ..runtime import cuda_dir, dll_search_dirs, is_frozen
    dirs = [cuda_dir(), *dll_search_dirs()]
    if is_frozen():
        dirs += [Path(sys.executable).resolve().parent, Path(sys._MEIPASS)]
    return dirs


def _env(engine_id: str) -> dict[str, str]:
    root = engines_dir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "UV_", "VIRTUAL_ENV", "HF_", "ANTHROPIC_", "NEXTCLOUD_", "_PYI", "_MEIPASS", "QT_", "QML"))}
    env = _without_app(env, _app_dirs())
    env.update(HF_HOME=str(root / engine_id / "modelos"), HF_HUB_DISABLE_TELEMETRY="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1",
               UV_CACHE_DIR=str(root / ".cache"), UV_PYTHON_INSTALL_DIR=str(root / "python"), UV_NO_CONFIG="1",
               PYTHONUTF8="1")
    return env


def _popen(cmd: list[str], **kw) -> subprocess.Popen:
    """Popen que não deixa o Python do motor carregar as DLLs do app instalado (o PyInstaller muda a busca de DLLs)."""
    kw.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    frozen = os.name == "nt" and getattr(sys, "frozen", False)
    if not frozen:
        return subprocess.Popen(cmd, **kw)
    import ctypes
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        return subprocess.Popen(cmd, **kw)
    finally:
        ctypes.windll.kernel32.SetDllDirectoryW(sys._MEIPASS)


# ---- instalação ----

def _uv(say, stop) -> str:
    """O instalador de pacotes `uv`: um executável só, baixado do PyPI e conferido pelo SHA-256."""
    if os.name != "nt":  # fora do Windows (desenvolvimento) usa o do sistema
        found = shutil.which("uv")
        if not found:
            raise EngineError("O uv não está instalado.")
        return found
    import hashlib
    exe = engines_dir() / f"uv-{UV_VERSION}.exe"
    if exe.exists():
        return str(exe)
    say("Baixando o instalador…")
    url, sha, _ = wheel_info("uv", UV_VERSION)
    wheel = engines_dir() / "uv.whl"
    try:
        _download(url, wheel, lambda n: None, stop)
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != sha:
            raise EngineError("O instalador baixado não confere (SHA-256); tente de novo.")
        with zipfile.ZipFile(wheel) as z:
            member = next(m for m in z.namelist() if m.endswith("/scripts/uv.exe"))
            tmp = exe.with_suffix(".tmp")
            tmp.write_bytes(z.read(member))
            tmp.replace(exe)
    finally:
        wheel.unlink(missing_ok=True)
    return str(exe)


def _run(cmd: list[str], env: dict, say, stop) -> None:
    """Roda um passo, repassando a última linha como andamento; `stop()` interrompe."""
    proc = _popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tail: list[str] = []

    def pump():
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip().split("\r")[-1].strip()  # strip antes: no Windows a linha acaba em \r\n
            if line:
                log.info("motor de voz: %s", line)
                tail.append(line)
                del tail[:-15]
    th = threading.Thread(target=pump, daemon=True)
    th.start()
    while True:
        try:
            code = proc.wait(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if stop():
                proc.kill()
                proc.wait()
                raise Cancelled() from None
    th.join(timeout=5)
    if code:
        raise EngineError("A instalação falhou: " + (" | ".join(tail[-4:]) or f"código {code}"))


def install(engine_id: str, progress: Callable[[str], None] | None = None, cancel: Callable[[], bool] | None = None) -> None:
    """Instala o motor (Python próprio, pacotes e modelos). Seguro repetir: o que já foi baixado é aproveitado."""
    s, say, stop = spec(engine_id), progress or (lambda m: None), cancel or (lambda: False)
    if installed(engine_id):
        return
    root = engines_dir()
    home = root / engine_id
    home.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(home).free / 1e9
    if free < NEED_GB:
        raise EngineError(f"Pouco espaço em disco: há {free:.0f} GB livres e a instalação pede uns {NEED_GB} GB.")
    env = _env(engine_id)
    uv = _uv(say, stop)
    say(f"{s.label}: preparando o Python…")
    _run([uv, "venv", "--clear", "--managed-python", "--python", PYTHON, str(home / "env")], env, say, stop)
    say(f"{s.label}: baixando os pacotes (alguns GB, pode demorar)…")
    cmd = [uv, "pip", "install", "--python", str(_python(engine_id)), "--torch-backend", s.torch_backend,
           "--only-binary", ":all:"]
    for name in s.no_binary:
        cmd += ["--no-binary", name]
    _run([*cmd, "-r", str(s.lock)], env, say, stop)
    say(f"{s.label}: baixando a voz-base (3 a 5 GB)…")
    _run([str(_python(engine_id)), "-I", str(HERE / "worker.py"), engine_id, "--baixar"], env, say, stop)
    _marker(engine_id).write_text("ok", encoding="utf-8")
    shutil.rmtree(root / ".cache", ignore_errors=True)  # os pacotes já estão no ambiente do motor
    say(f"{s.label}: instalado.")


def _python_error(engine_id: str) -> str:
    """Vazio se o Python do motor abre; senão, o motivo e onde ele deveria estar."""
    try:
        r = _popen([str(_python(engine_id)), "-I", "-c", ""], env=_env(engine_id), stdin=subprocess.DEVNULL,
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = r.communicate()[0].decode("utf-8", "replace").strip()
        if r.returncode == 0:
            return ""
    except OSError as e:
        out = str(e)
    try:
        cfg = (engines_dir() / engine_id / "env" / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace").strip()
    except OSError as e:
        cfg = str(e)
    base = engines_dir() / "python"
    found = [f"{p.name} (abre: {p.exists()})" for p in sorted(base.iterdir())] if base.is_dir() else ["a pasta não existe"]
    return f"{out}\n\n{cfg}\n\n{base}: {', '.join(found)}"


def _ensure_python(engine_id: str) -> None:
    """O Python do motor é só um atalho para o Python base, em `motores/python`. Se ele não abre, refaz os dois.

    Os pacotes e os modelos ficam como estão: o conserto baixa só o Python (dezenas de MB)."""
    error = _python_error(engine_id)
    if not error:
        return
    log.warning("o Python do motor %s não abre, consertando:\n%s", engine_id, error)
    say, stop, env = (lambda m: None), (lambda: False), _env(engine_id)
    try:
        uv = _uv(say, stop)
        _run([uv, "python", "install", "--reinstall", PYTHON], env, say, stop)
        _run([uv, "venv", "--allow-existing", "--managed-python", "--python", PYTHON,
              str(engines_dir() / engine_id / "env")], env, say, stop)
    except Exception as e:
        raise EngineError(f"O Python do motor de voz não abre e não consegui consertar: {e}", error) from e
    if after := _python_error(engine_id):
        raise EngineError("O Python do motor de voz não abre, mesmo depois do conserto.", after)
    log.info("Python do motor %s consertado", engine_id)


def uninstall(engine_id: str) -> None:
    spec(engine_id)
    close_active()
    shutil.rmtree(engines_dir() / engine_id)


# ---- uso ----

class WorkerEngine:
    """Um motor carregado na placa de vídeo, num processo próprio. Carregar demora; depois fica pronto até `close()`."""

    def __init__(self, engine_id: str):
        self.name = spec(engine_id).id
        self.sample_rate = 0
        self.device, self.vram_gb = "", 0.0
        self._n = 0
        self._tmp = Path(tempfile.mkdtemp(prefix="saidkeep-voz-"))
        self._log = open(engines_dir() / engine_id / "motor.log", "wb")
        cmd = [str(_python(engine_id)), "-I", "-X", "faulthandler", str(HERE / "worker.py"), engine_id]
        self._p = _popen(cmd, env={**_env(engine_id), "HF_HUB_OFFLINE": "1"}, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=self._log)

    def _tail(self) -> str:
        """O fim do registro. O motor.log é refeito a cada abertura: a falha também fica no log do app."""
        try:
            text = Path(self._log.name).read_text(encoding="utf-8", errors="replace")[-6000:].strip()
        except OSError:
            text = ""
        text = text or "O motor não escreveu nada antes de fechar."
        log.error("motor de voz %s falhou:\n%s", self.name, text)
        return f"{text}\n\nRegistro: {self._log.name}"

    def _read(self) -> dict:
        line = self._p.stdout.readline()
        if not line:
            try:
                self._p.wait(timeout=5)  # espera sair sozinho: o kill() no Windows trocaria o código real por 1
            except subprocess.TimeoutExpired:
                self._p.kill()  # garante que o processo acabou, para o próximo pedido abrir outro
                self._p.wait()
            code = self._p.returncode
            raise EngineError(f"O motor de voz fechou sozinho (código {code & 0xFFFFFFFF:#x}).", self._tail())
        return json.loads(line)

    def wait_ready(self) -> None:
        r = self._read()
        if not r.get("ready"):
            raise EngineError(f"O motor de voz não abriu: {r.get('error')}", self._tail())
        self.device = r["device"]

    def synthesize(self, text: str, ref: Reference, language: str) -> np.ndarray:
        import soundfile as sf

        self._n += 1
        out = self._tmp / f"{self._n}.wav"
        req = {"id": self._n, "text": text, "ref_audio": str(ref.audio), "ref_text": ref.text, "language": language,
               "out": str(out)}
        try:
            self._p.stdin.write(json.dumps(req).encode() + b"\n")
            self._p.stdin.flush()
        except OSError as e:
            raise EngineError("O motor de voz foi encerrado.", self._tail()) from e
        r = self._read()
        if not r["ok"]:
            raise EngineError(f"O motor não conseguiu falar o trecho: {r['error']}")
        self.sample_rate, self.vram_gb = r["sample_rate"], r["vram_gb"]
        audio, _ = sf.read(str(out), dtype="float32")
        out.unlink(missing_ok=True)
        return audio

    def alive(self) -> bool:
        return self._p.poll() is None

    def close(self) -> None:
        if self.alive():
            self._p.kill()
        self._p.wait()
        self._log.close()
        shutil.rmtree(self._tmp, ignore_errors=True)


_active: WorkerEngine | None = None  # um motor carregado por vez: a memória da placa de vídeo é uma só


def get_engine(engine_id: str):
    """Motor pronto para falar. Trocar de motor fecha o anterior."""
    global _active
    if engine_id == "teste":
        from .synth import ToneEngine
        return ToneEngine()
    s = spec(engine_id)
    if _active is not None and _active.name == engine_id and _active.alive():
        return _active
    close_active()
    if not installed(engine_id):
        raise EngineError(f"O motor {s.label} não está instalado. Instale no botão 🎙 ou com: saidkeep voz instalar --motor {engine_id}")
    _ensure_python(engine_id)
    _active = WorkerEngine(engine_id)
    try:
        _active.wait_ready()
    except Exception:
        close_active()
        raise
    return _active


def close_active() -> None:
    """Fecha o motor carregado e libera a placa de vídeo. Também interrompe uma fala em andamento (de outra thread)."""
    global _active
    e, _active = _active, None
    if e is not None:
        e.close()


atexit.register(close_active)
