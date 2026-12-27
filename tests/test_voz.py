import json
import threading
import urllib.error
import urllib.request

import numpy as np
import pytest
import soundfile as sf

from saidkeep.voz.profiles import ProfileStore, slug
from saidkeep.voz.render import encode, normalize_peak
from saidkeep.voz.server import load_token, make_server
from saidkeep.voz.synth import render, split_sentences


@pytest.fixture
def store(tmp_path):
    molde = tmp_path / "m.wav"
    sf.write(str(molde), np.zeros(24000, dtype="float32"), 24000)
    s = ProfileStore(tmp_path / "perfis")
    s.create("João Barnabé", molde, consent=True)
    return s


def test_profile_requires_consent_and_has_safe_ids(tmp_path, store):
    with pytest.raises(ValueError):
        store.create("outro", tmp_path / "m.wav", consent=False)
    assert slug("João Barnabé") == "joao-barnabe" and [p.id for p in store.list()] == ["joao-barnabe"]
    for bad in ("../x", "A B", ""):
        with pytest.raises(KeyError):
            store.get(bad)
    store.create("João Barnabé", tmp_path / "m.wav", consent=True)  # mesmo nome: id novo, sem sobrescrever
    assert {p.id for p in store.list()} == {"joao-barnabe", "joao-barnabe-2"}


def test_split_sentences_and_long_sentence():
    assert split_sentences("Oi! Tudo bem? Sim.\nOutra linha.") == ["Oi!", "Tudo bem?", "Sim.", "Outra linha."]
    long = ", ".join(["palavra"] * 80)
    assert all(len(s) <= 300 for s in split_sentences(long))


@pytest.mark.parametrize("fmt,rate", [("wav", 48000), ("wav24", 44100), ("flac", 24000), ("ogg", 48000), ("wavf32", 16000)])
def test_encode_formats_and_rates(tmp_path, fmt, rate):
    audio = (0.1 * np.sin(np.arange(24000) / 5)).astype("float32")
    enc = encode(audio, 24000, fmt, rate)
    f = tmp_path / f"a.{enc.ext}"
    f.write_bytes(enc.data)
    data, sr = sf.read(str(f))
    assert sr == rate and abs(len(data) / sr - 1.0) < 0.02
    assert abs(np.abs(data).max() - 10 ** (-1 / 20)) < 0.05  # pico normalizado em -1 dBFS


def test_encode_rejects_unknown():
    with pytest.raises(ValueError):
        encode(np.zeros(10, dtype="float32"), 24000, "mp9", 48000)
    with pytest.raises(ValueError):
        encode(np.zeros(10, dtype="float32"), 24000, "wav", 12345)
    assert normalize_peak(np.zeros(5, dtype="float32")).max() == 0


def test_render_gives_segment_timestamps(store):
    enc, meta = render(store, "joao-barnabe", "Primeira frase. Segunda frase!", "teste")
    segs = meta["segments"]
    assert [s["text"] for s in segs] == ["Primeira frase.", "Segunda frase!"]
    assert segs[0]["end"] <= segs[1]["start"] and abs(segs[-1]["end"] - meta["duration_s"]) < 0.05
    assert meta["version"] == 1 and meta["sample_rate"] == 48000
    with pytest.raises(ValueError):
        render(store, "joao-barnabe", "   ", "teste")
    with pytest.raises(ValueError):
        render(store, "joao-barnabe", "oi", engine_name="inexistente")


def _call(srv, path, body=None, token="tok"):
    req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}"})
    return urllib.request.urlopen(req, timeout=10)


def test_api_auth_speak_render_and_localhost_only(store, tmp_path):
    srv = make_server(store, "tok", "teste", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            _call(srv, "/v1/voices", token="errado")
        assert e.value.code == 401
        assert json.loads(_call(srv, "/v1/voices").read())[0]["id"] == "joao-barnabe"
        r = _call(srv, "/v1/speak", {"voice": "joao-barnabe", "text": "Olá. Tudo bem?", "format": "flac", "sample_rate": 44100})
        assert r.headers["Content-Type"] == "audio/flac" and json.loads(r.headers["X-Voz-Segments"])[1]["text"] == "Tudo bem?"
        out = json.loads(_call(srv, "/v1/render", {"voice": "joao-barnabe", "text": "Fala do jogo.", "format": "ogg",
                                                   "out_dir": str(tmp_path / "saida"), "name": "npc 1"}).read())
        assert (tmp_path / "saida").glob("npc-1-*.ogg") and json.loads(open(out["meta"]).read())["format"] == "ogg"
        with pytest.raises(urllib.error.HTTPError) as e:
            _call(srv, "/v1/speak", {"voice": "naoexiste", "text": "x"})
        assert e.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as e:
            _call(srv, "/v1/render", {"voice": "joao-barnabe", "text": "x", "out_dir": "relativo"})
        assert e.value.code == 400
    finally:
        srv.shutdown()
    with pytest.raises(ValueError):
        make_server(store, "tok", host="0.0.0.0")


def test_token_is_created_once(tmp_path):
    a = load_token(tmp_path / "v" / "token.txt")
    assert len(a) > 20 and load_token(tmp_path / "v" / "token.txt") == a


# ---- gravador do molde ----
from saidkeep.voz.recorder import Capture, MoldeSession, QUALITIES, analyze
from saidkeep.voz.roteiro import ROTEIRO


def _voice(sr, secs=2.0, amp=0.3, noise=0.0005):
    rng = np.random.default_rng(1)
    t = np.arange(int(sr * secs)) / sr
    env = (np.sin(2 * np.pi * 3 * t) > -0.3).astype("float32")  # "sílabas": trechos com fala e pausas
    return (amp * env * np.sin(2 * np.pi * 180 * t) + noise * rng.standard_normal(len(t))).astype("float32")


def test_analyze_good_recording_has_no_warnings():
    r = analyze(_voice(48000), 48000)
    assert r.ok and -30 < r.speech_db < -5 and r.noise_db < -50, r


def test_analyze_flags_clipping_low_volume_noise_and_short():
    assert any("estourou" in w for w in analyze(np.clip(_voice(24000, amp=3.0), -1, 1), 24000).warnings)
    assert any("Volume baixo" in w for w in analyze(_voice(24000, amp=0.005), 24000).warnings)
    assert any("Ruído" in w for w in analyze(_voice(24000, noise=0.03), 24000).warnings)
    assert any("curta" in w for w in analyze(_voice(24000, secs=0.3), 24000).warnings)
    assert analyze(np.zeros(0, dtype="float32"), 24000).warnings == ("Nada foi gravado.",)


@pytest.mark.parametrize("quality", list(QUALITIES))
def test_capture_converts_stereo_native_rate_to_chosen_quality(quality):
    native, ch = 44100, 2
    mono = _voice(native, secs=1.0)
    cap = Capture(native, ch, quality)
    stereo = np.stack([mono, mono], axis=1).astype("float32")
    for i in range(0, len(stereo), 4410):  # blocos de 0,1 s como o microfone entrega
        cap.push(stereo[i:i + 4410].tobytes())
    a = cap.audio()
    assert cap.sr == QUALITIES[quality][1] and abs(len(a) / cap.sr - 1.0) < 0.02
    with pytest.raises(ValueError):
        Capture(native, ch, "inexistente")


def test_molde_session_takes_rerecord_and_assemble(tmp_path):
    s = MoldeSession(tmp_path / "sess", ROTEIRO[:3], "alta")
    assert s.done() == [False] * 3
    with pytest.raises(ValueError):
        s.assemble(tmp_path / "m.wav")
    assert s.save_take(0, _voice(48000, 2.0)).ok
    s.save_take(2, _voice(48000, 3.0))
    s.save_take(0, _voice(48000, 1.5))  # regravou a primeira
    assert s.done() == [True, False, True] and abs(s.total_seconds() - 4.5) < 0.05
    out = s.assemble(tmp_path / "m.wav")
    info = sf.info(str(out))
    assert info.samplerate == 48000 and info.subtype == "PCM_24" and abs(info.duration - (4.5 + 0.4)) < 0.05
    with pytest.raises(IndexError):
        s.save_take(9, _voice(48000))
    s.clear()
    assert not (tmp_path / "sess").exists()


# ---- motores ----
from saidkeep.voz import engines
from saidkeep.voz.profiles import Reference


def test_engines_registry_recommends_one_and_all_have_windows_lock():
    assert [e.id for e in engines.ENGINES.values() if e.recommended] == [engines.DEFAULT_ENGINE] == ["qwen3"]
    from saidkeep.config import Config
    assert Config().voice_engine == engines.DEFAULT_ENGINE
    for e in engines.ENGINES.values():
        assert f"+{e.torch_backend}" in e.lock.read_text(encoding="utf-8")   # PyTorch com placa de vídeo, versão fixa
    with pytest.raises(ValueError):
        engines.spec("f5")


def test_reference_prefers_recorded_take_with_its_text(tmp_path, store):
    assert store.reference("joao-barnabe") == Reference(store.molde_path("joao-barnabe"), "")
    s = MoldeSession(tmp_path / "sess", ROTEIRO, "padrao")
    s.save_take(0, _voice(24000))
    p = s.finish(store, "Nova", True)
    ref = store.reference(p.id)
    assert ref.audio.name == "01.wav" and ref.text == ROTEIRO[0][1]


FAKE_WORKER = """
import json, sys, os
assert not any(k.startswith("ANTHROPIC") for k in os.environ)
import numpy as np, soundfile as sf
print(json.dumps({"ready": True, "device": "cpu"}), flush=True)
for line in sys.stdin:
    r = json.loads(line)
    if r["text"] == "Morre.": sys.exit(1)
    if r["text"] == "Falha.":
        print(json.dumps({"id": r["id"], "ok": False, "error": "ruim"}), flush=True); continue
    sf.write(r["out"], np.full(2400, .1, dtype="float32"), 24000)
    print(json.dumps({"id": r["id"], "ok": True, "sample_rate": 24000, "vram_gb": 0}), flush=True)
"""


@pytest.fixture
def fake_engines(tmp_path, monkeypatch):
    import sys
    here = tmp_path / "here"
    here.mkdir()
    (here / "worker.py").write_text(FAKE_WORKER, encoding="utf-8")
    root = tmp_path / "motores"
    for e in engines.ENGINES:
        (root / e).mkdir(parents=True)
    monkeypatch.setattr(engines, "HERE", here)
    monkeypatch.setattr(engines, "engines_dir", lambda: root)
    monkeypatch.setattr(engines, "_python", lambda e: __import__("pathlib").Path(sys.executable))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "segredo")
    yield root
    engines.close_active()


def test_worker_engine_speaks_switches_and_reports_errors(store, fake_engines):
    with pytest.raises(ValueError, match="não está instalado"):
        render(store, "joao-barnabe", "Oi.", "qwen3")
    for e in engines.ENGINES:
        engines._marker(e).write_text("ok")
    _, meta = render(store, "joao-barnabe", "Olá, coração. Tudo bem?", "qwen3")
    assert meta["engine"] == "qwen3" and len(meta["segments"]) == 2
    first = engines._active
    render(store, "joao-barnabe", "De novo.", "qwen3")
    assert engines._active is first                      # o motor continua carregado
    render(store, "joao-barnabe", "Outro.", "chatterbox")
    assert engines._active.name == "chatterbox" and not first.alive()   # um por vez na placa de vídeo
    with pytest.raises(ValueError, match="ruim"):
        render(store, "joao-barnabe", "Falha.", "chatterbox")
    with pytest.raises(ValueError, match="fechou sozinho"):
        render(store, "joao-barnabe", "Morre.", "chatterbox")
    render(store, "joao-barnabe", "Voltou.", "chatterbox")   # depois de cair, abre de novo sozinho


def test_install_runs_steps_marks_only_on_success_and_cancels(fake_engines, monkeypatch):
    calls = []
    monkeypatch.setattr(engines, "_uv", lambda say, stop: "uv")
    monkeypatch.setattr(engines, "NEED_GB", 0)

    def run(cmd, env, say, stop):
        calls.append(cmd)
        if len(calls) == 2:
            raise engines.EngineError("sem rede")
    monkeypatch.setattr(engines, "_run", run)
    with pytest.raises(ValueError):
        engines.install("qwen3")
    assert not engines.installed("qwen3")
    engines.install("qwen3")
    assert engines.installed("qwen3") and "--baixar" in calls[-1] and "cu126" in calls[-2]
    monkeypatch.setattr(engines, "NEED_GB", 10 ** 9)
    with pytest.raises(ValueError, match="espaço"):
        engines.install("chatterbox")


def test_run_step_fails_with_output_and_can_be_cancelled(tmp_path):
    import os
    import sys
    with pytest.raises(ValueError, match="explodiu"):
        engines._run([sys.executable, "-c", "print('explodiu'); raise SystemExit(2)"], dict(os.environ), None, lambda: False)
    crlf = "import sys; sys.stdout.buffer.write(b'10%\\r90%\\r\\nfim do disco\\r\\n'); raise SystemExit(2)"  # como no Windows
    with pytest.raises(ValueError, match=r"90% \| fim do disco"):
        engines._run([sys.executable, "-c", crlf], dict(os.environ), None, lambda: False)
    with pytest.raises(engines.Cancelled):
        engines._run([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), None, lambda: True)


def test_engine_env_drops_the_app_dlls(tmp_path, monkeypatch):
    import os
    app, other = tmp_path / "SaidKeep", tmp_path / "SaidKeepOutro"
    app.mkdir()
    monkeypatch.chdir(app)  # aberto na própria pasta: valor que não é caminho continua lá
    j = os.pathsep.join
    env = engines._without_app({"Path": j([str(app / "_internal"), str(other), str(app)]), "SSL_CERT_FILE": str(app / "_internal" / "c.pem"),
                                "TEMP": str(tmp_path), "ARCH": "AMD64"}, [app])
    assert env == {"Path": str(other), "TEMP": str(tmp_path), "ARCH": "AMD64"}


def test_engine_python_is_repaired_without_reinstalling(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    py = tmp_path / "qwen3" / "env" / "bin" / "python"
    calls, works = [], []
    monkeypatch.setattr(engines, "engines_dir", lambda: tmp_path)
    monkeypatch.setattr(engines, "_python", lambda e: Path(sys.executable) if works else py)
    monkeypatch.setattr(engines, "_uv", lambda say, stop: "uv")
    monkeypatch.setattr(engines, "_run", lambda cmd, *a: calls.append(cmd[1]))
    with pytest.raises(engines.EngineError, match="mesmo depois do conserto") as e:
        engines._ensure_python("qwen3")
    assert calls == ["python", "venv"] and "a pasta não existe" in e.value.details
    monkeypatch.setattr(engines, "_run", lambda cmd, *a: works.append(cmd))
    engines._ensure_python("qwen3")
    assert "--allow-existing" in works[1] and "--clear" not in works[1]   # os pacotes do motor ficam
    done = len(works)
    engines._ensure_python("qwen3")                                       # funcionando: não mexe
    assert len(works) == done
