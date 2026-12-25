"""Janela do gravador de voz (offscreen), com um microfone falso."""
import json
import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from saidkeep.voz.profiles import ProfileStore  # noqa: E402
from saidkeep.voz.recorder import QUALITIES  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class FakeMic:
    stopped = 0

    def __init__(self, device, quality):
        self.sr = QUALITIES[quality][1]

    def start(self):
        pass

    def level_db(self):
        return -12.0

    def stop(self):
        FakeMic.stopped += 1
        return (0.3 * np.sin(np.arange(self.sr * 2) / 20)).astype("float32")


def test_record_switch_quality_and_save(app, tmp_path, monkeypatch):
    from saidkeep.ui_voz import VozDialog

    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a: None)
    mic = {"index": 3, "name": "Mic", "defaultSampleRate": 44100.0, "maxInputChannels": 1}
    store = ProfileStore(tmp_path / "perfis")
    d = VozDialog(None, 3, store, tmp_path / "g", FakeMic, [mic])
    assert "44 kHz" in d.rate_note.text() and not d.btn_save.isEnabled()  # microfone abaixo de 48 kHz: avisa
    d.toggle()
    assert d.rec is not None and not d.quality.isEnabled()
    d._tick()
    assert d.meter.value() == -12
    d.toggle()
    assert d.session.done()[0] and d.btn_play.isEnabled()
    d.quality.setCurrentIndex(d.quality.findData("padrao"))
    assert not any(d.session.done()) and d.rate_note.text() == ""   # outra qualidade, outra sessão
    d.quality.setCurrentIndex(d.quality.findData("alta"))
    assert d.session.done()[0]
    d.name.setText("Minha voz")
    assert not d.btn_save.isEnabled()  # falta confirmar que a voz é da pessoa
    d.consent.setChecked(True)
    d.save()
    items = json.loads((store.root / "minha-voz" / "tomadas" / "roteiro.json").read_text(encoding="utf-8"))
    assert items[0]["style"] == "Normal" and store.molde_path("minha-voz").exists()


def test_closing_while_recording_releases_mic(app, tmp_path):
    from saidkeep.ui_voz import VozDialog

    mic = {"index": 1, "name": "Mic", "defaultSampleRate": 48000.0, "maxInputChannels": 1}
    d = VozDialog(None, None, ProfileStore(tmp_path / "p"), tmp_path / "g", FakeMic, [mic])
    before = FakeMic.stopped
    d.toggle()
    d.reject()
    assert FakeMic.stopped == before + 1 and d.rec is None and not any(d.session.done())


def _wait(app, cond, secs=10):
    import time
    end = time.time() + secs
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(.01)
    assert cond()


def test_studio_install_choose_compare_and_close(app, tmp_path, monkeypatch):
    import soundfile as sf

    from saidkeep import ui_voz
    from saidkeep.config import Config
    from saidkeep.voz import engines, synth

    store = ProfileStore(tmp_path / "p")
    have: set[str] = set()
    monkeypatch.setattr(engines, "installed", lambda e: e in have)
    monkeypatch.setattr(engines, "install", lambda e, say, cancel: have.add(e))
    for mod in (engines, synth):
        monkeypatch.setattr(mod, "get_engine", lambda e: synth.ToneEngine())
    d = ui_voz.VozStudio(None, Config(), store, tmp_path / "out")
    assert d.engine() == "qwen3" and "recomendado" in d.radio["qwen3"].text()
    d.install(["qwen3", "chatterbox"])
    _wait(app, lambda: not d.busy())
    assert have == set(engines.ENGINES) and not d.btn_compare.isEnabled()   # ainda não há voz gravada
    m = tmp_path / "m.wav"
    sf.write(str(m), np.zeros(24000, dtype="float32"), 24000)
    d.load_voices(store.create("Eu", m, True).id)
    d.btn_compare.click()
    _wait(app, lambda: not d.busy())
    assert set(d.results) == set(engines.ENGINES) and all(p.exists() for p in d.results.values()), d.status.text()
    d.radio["chatterbox"].setChecked(True)
    assert Config.load().voice_engine == "chatterbox"   # a escolha vale também fora da tela

    started = []

    def slow(e, say, cancel):
        started.append(1)
        while not cancel():
            pass
        raise engines.Cancelled()
    monkeypatch.setattr(engines, "install", slow)
    d.show()
    d.install(["qwen3"])
    d.reject()                      # fechar no meio: cancela, espera parar e só então fecha
    assert d.isVisible()
    _wait(app, lambda: not d.isVisible())
