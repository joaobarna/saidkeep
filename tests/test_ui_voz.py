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
    vid = store.create("Eu", m, True).id
    (store.root / vid / "tomadas").mkdir()
    for n in ("01.wav", "03.wav"):
        (store.root / vid / "tomadas" / n).write_bytes(b"x")
    (store.root / vid / "tomadas" / "roteiro.json").write_text(json.dumps(
        [{"file": "01.wav", "style": "Normal", "text": "n"}, {"file": "03.wav", "style": "Animado", "text": "a"}]))
    d.load_voices(vid)
    assert d.style_box.currentData() == "auto"
    d.style_box.setCurrentIndex(d.style_box.findData("Animado"))
    assert Config.load().voice_style == "Animado"
    d.btn_compare.click()
    _wait(app, lambda: not d.busy())
    assert set(d.results) == set(engines.ENGINES) and all(p.exists() for p in d.results.values()), d.status.text()
    assert json.loads(d.results["qwen3"].with_suffix(".json").read_text(encoding="utf-8"))["style"] == "Animado"
    d.radio["chatterbox"].setChecked(True)
    assert Config.load().voice_engine == "chatterbox"   # a escolha vale também fora da tela

    started = []

    def slow(e, say, cancel):
        started.append(1)
        while not cancel():
            pass
        raise engines.Cancelled()
    monkeypatch.setattr(engines, "install", slow)
    d.install(["qwen3"])
    d.cancel()
    _wait(app, lambda: not d.busy())
    assert started and d.status.text() == "Cancelado."


def test_page_opens_recorder_and_batch_in_place(app, tmp_path, monkeypatch):
    import soundfile as sf

    from saidkeep import ui_voz
    from saidkeep.config import Config
    from saidkeep.voz import engines

    monkeypatch.setattr(engines, "installed", lambda e: True)
    monkeypatch.setattr(ui_voz, "_microphones", lambda: ([{"index": 1, "name": "Mic", "defaultSampleRate": 48000.0, "maxInputChannels": 1}], None))
    closed = []
    monkeypatch.setattr(engines, "close_active", lambda: closed.append(1))
    m = tmp_path / "m.wav"
    sf.write(str(m), np.zeros(24000, dtype="float32"), 24000)
    store = ProfileStore(tmp_path / "p")
    store.create("Eu", m, True)
    page = ui_voz.VozPage(Config(), store, tmp_path / "out")
    page.enter()
    page.studio.btn_record.click()
    rec = page.currentWidget()
    assert isinstance(rec, ui_voz.VozDialog) and not rec.isWindow()   # na própria aba, sem outra janela
    rec._factory = FakeMic
    rec.toggle()
    page.leave()                                                      # trocar de aba solta o microfone e libera a placa
    assert rec.rec is None and closed
    rec.reject()
    assert page.currentWidget() is page.studio and page.count() == 1
    page.studio.btn_batch.click()
    assert page.count() == 2 and not page.currentWidget().isWindow()
    page.currentWidget().reject()
    assert page.currentWidget() is page.studio


def test_main_window_tabs(app, monkeypatch):
    from saidkeep import ui
    from saidkeep.config import Config

    w = ui.Window()
    assert [w.tabs.tabText(i) for i in range(2)] == ["Transcrição", "Voz Avatar"] and w.voz is None
    w.tabs.setCurrentIndex(1)
    assert w.pages.currentWidget() is w.voz_scroll and w.voz.active and Config.load().start_tab == "voz"
    assert w.side_meetings.isHidden() and w.columns.widget(0).minimumWidth() >= w.tabs.sizeHint().width()   # as duas abas inteiras
    assert ui.Window().tabs.currentIndex() == 1                       # abre na última aba usada
    w.tabs.setCurrentIndex(0)
    w._lock_voz(True)
    assert not w.tabs.isTabEnabled(1) and not w.voz.active
    w._lock_voz(False)
    assert w.tabs.isTabEnabled(1)
    w.close()


def test_batch_dialog_generates_filters_and_redoes(app, tmp_path, monkeypatch):
    import soundfile as sf

    from saidkeep.ui_voz_lote import BatchDialog
    from saidkeep.voz import batch

    m = tmp_path / "m.wav"
    sf.write(str(m), np.zeros(24000, dtype="float32"), 24000)
    store = ProfileStore(tmp_path / "p")
    voice = store.create("Eu", m, True).id
    lst = tmp_path / "l.json"
    lst.write_text(json.dumps({"nome": "jogo", "falas": [{"arquivo": "oi", "texto": "Oi!"}, {"arquivo": "vai", "texto": "Vai!"}]}))
    monkeypatch.setattr(batch, "suspicious", lambda text, s: text == "Vai!")
    d = BatchDialog(None, store, voice, "teste", tmp_path / "lotes")
    assert not d.btn_run.isEnabled()
    d.open_list(lst)
    assert d.btn_run.text() == "Gerar 2 falas"
    d.btn_run.click()
    _wait(app, lambda: not d.busy())
    assert not d.job.pending() and d.status.kind == "ok" and "2 falas estão prontas" in d.status.text() and d.btn_zip.isEnabled()
    d.only_check.setChecked(True)
    assert d.table.isRowHidden(0) and not d.table.isRowHidden(1)
    d.table.selectRow(1)
    assert d.btn_play.isEnabled() and [i.file for i in d.selected()] == ["vai"]
    assert d.btn_redo.text() == "Refazer 1 selecionada"
    d.btn_redo.click()
    assert d.status.kind == "work" and d.status.bar.isVisibleTo(d) and d.btn_cancel.isVisibleTo(d)   # clicou: aparece na hora
    _wait(app, lambda: not d.busy())
    from saidkeep.voz import engines

    def broken(e):
        raise engines.EngineError("O motor de voz fechou sozinho (código 0xc0000005).", "Fatal Python error")
    monkeypatch.setattr(engines, "get_engine", broken)
    d.btn_redo.click()
    _wait(app, lambda: not d.busy())
    assert d.status.kind == "error" and "0xc0000005" in d.status.text() and d.status.more.isVisibleTo(d)
    d.reject()
    lst.write_text(json.dumps({"nome": "outra", "falas": [{"arquivo": "a", "texto": "A!"}, {"arquivo": "b", "texto": "B!"}]}))
    d.open_list(lst)
    lst.unlink()                                             # o arquivo original não faz mais falta
    d = BatchDialog(None, store, voice, "teste", tmp_path / "lotes")
    assert d.lists.currentText() == "outra  ·  0 de 2 prontas  ·  0%" and d.btn_run.text() == "Gerar 2 falas"   # reabre a última
    d.lists.setCurrentIndex(1)
    d.lists.activated.emit(1)
    d.btn_all.click()
    assert len(d.selected()) == 2 and d.btn_all.text() == "Desmarcar todas" and d.btn_redo.text() == "Refazer 2 selecionadas"
    d.btn_all.click()
    assert not d.selected() and d.btn_all.text() == "Selecionar todas" and not d.btn_redo.isEnabled()
    assert [d.lists.itemText(i).split()[0] for i in range(2)] == ["jogo", "outra"]
    assert d.job.batch.name == "jogo" and d.total_text.text() == "100% da lista  ·  2 de 2" and d.lists.isEnabled()
    d.reject()


def test_history_selects_group_filters_and_deletes(app, tmp_path, monkeypatch):
    from saidkeep.ui_voz_historico import HistoryDialog
    from saidkeep.voz import historico

    falas = tmp_path / "falas"
    falas.mkdir()
    for n, t in (("a", "Bom dia"), ("b", "Boa noite")):
        (falas / f"{n}.wav").write_bytes(b"x")
        (falas / f"{n}.json").write_text(json.dumps({"text": t}))
    d = HistoryDialog(None, falas, tmp_path / "lotes")
    assert not d.btn_save.isEnabled()
    d.tree.topLevelItem(0).setSelected(True)               # o título vale pelo grupo
    assert len(d.selected()) == 2 and d.btn_save.isEnabled() and not d.btn_play.isEnabled()
    d.search.setText("noite")
    assert [s.text for s in d.selected()] == ["Boa noite"]  # o que a busca escondeu fica de fora
    d.copy()
    assert [u.fileName() for u in app.clipboard().mimeData().urls()] == ["b.wav"]
    app.clipboard().clear()                                # sem isto o Qt cai ao encerrar o processo de teste
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a: QtWidgets.QMessageBox.Yes)
    real = historico.delete
    monkeypatch.setattr(historico, "delete", lambda sel: real(sel, lambda p: os.unlink(p)))
    d.delete()
    assert sorted(p.name for p in falas.iterdir()) == ["a.json", "a.wav"]
    d.reject()
