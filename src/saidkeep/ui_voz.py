"""Aba Voz Avatar: `VozPage` troca, no mesmo lugar, entre `VozStudio` (motor e falas), `VozDialog` (gravar a voz) e o lote."""
from __future__ import annotations

import json
import shutil
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QProgressBar, QPushButton,
                               QRadioButton, QStackedWidget, QTextEdit, QVBoxLayout, QWidget)

from .ui_voz_aviso import Banner
from .voz import engines
from .voz.estilo import AUTO
from .voz.profiles import ProfileStore
from .voz.recorder import DEFAULT_QUALITY, QUALITIES, MicRecorder, MoldeSession
from .voz.render import FORMATS
from .voz.roteiro import ROTEIRO
from .voz.synth import render

SAMPLE_TEXT = "Oi, aqui é a minha voz de avatar! Você acha que ficou parecida comigo? Amanhã às nove eu conto o resto da história."


def _microphones() -> tuple[list[dict], int | None]:
    """(microfones, índice do padrão); lista vazia se o áudio do Windows não responder."""
    try:
        from .audio import default_devices, list_devices
        mics = list_devices()["mics"]
    except Exception:  # noqa: BLE001
        return [], None
    try:
        return mics, default_devices()[0]["index"]
    except Exception:  # noqa: BLE001
        return mics, None


class VozDialog(QDialog):
    def __init__(self, parent=None, mic_device: int | None = None, store: ProfileStore | None = None,
                 work_dir: Path | None = None, recorder_factory=MicRecorder, mics: list[dict] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Voz Avatar · Gravar minha voz")
        self.setModal(True)
        self.setStyleSheet(parent.styleSheet() if parent else "")
        self.store = store or ProfileStore()
        if work_dir is None:
            from .runtime import data_dir
            work_dir = data_dir() / "voz" / "gravando"
        self.work_dir, self._factory = Path(work_dir), recorder_factory
        self.rec = None  # gravador ativo
        self.saved_id = ""
        self.notes: dict[tuple[str, int], str] = {}  # (qualidade, frase) -> resultado da conferência

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(QLabel("Gravar minha voz", objectName="brand"))
        hint = QLabel("Leia cada trecho em voz alta, num lugar silencioso. Ouça e regrave só o que não ficou bom.",
                      objectName="note")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        form = QFormLayout()
        self.mic = QComboBox()
        default = None
        if mics is None:
            mics, default = _microphones()
        for d in mics:
            self.mic.addItem(d["name"], d)
        wanted = mic_device if mic_device is not None else default
        for i, d in enumerate(mics):
            if d["index"] == wanted:
                self.mic.setCurrentIndex(i)
        form.addRow(QLabel("Microfone"), self.mic)
        self.quality = QComboBox()
        for key, (label, _sr, _sub) in QUALITIES.items():
            self.quality.addItem(label, key)
        self.quality.setCurrentIndex(self.quality.findData(DEFAULT_QUALITY))
        form.addRow(QLabel("Qualidade"), self.quality)
        lay.addLayout(form)
        self.rate_note = QLabel("", objectName="note")
        self.rate_note.setWordWrap(True)
        lay.addWidget(self.rate_note)

        self.takes = QListWidget()
        self.takes.setFixedWidth(190)
        for title, _ in ROTEIRO:
            self.takes.addItem(title)
        reading = QHBoxLayout()  # trechos à esquerda, texto inteiro à direita
        reading.setSpacing(16)
        reading.addWidget(self.takes)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        self.text.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.text.setStyleSheet("font-size: 17px;")
        reading.addWidget(self.text, 1)
        lay.addLayout(reading)
        self.meter = QProgressBar()
        self.meter.setRange(-60, 0)
        self.meter.setValue(-60)
        self.meter.setTextVisible(False)
        lay.addWidget(self.meter)
        self.result = QLabel("", objectName="note")
        self.result.setWordWrap(True)
        lay.addWidget(self.result)

        row = QHBoxLayout()
        self.btn_rec = QPushButton("● Gravar", objectName="flat")
        self.btn_rec.clicked.connect(self.toggle)
        self.btn_play = QPushButton("▶ Ouvir", objectName="ghost")
        self.btn_play.clicked.connect(self.play)
        self.btn_next = QPushButton("Próximo trecho", objectName="ghost")
        self.btn_next.clicked.connect(lambda: self.takes.setCurrentRow(min(self.takes.currentRow() + 1, len(ROTEIRO) - 1)))
        for b in (self.btn_rec, self.btn_play, self.btn_next):
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)

        self.name = QLineEdit(placeholderText="Nome da voz (ex.: Minha voz)")
        self.consent = QCheckBox("Confirmo que esta voz é minha")
        who = QHBoxLayout()
        who.addWidget(self.name, 1)
        who.addWidget(self.consent)
        lay.addLayout(who)
        end = QHBoxLayout()
        self.btn_save = QPushButton("Salvar voz", objectName="flat")
        self.btn_save.clicked.connect(self.save)
        close = QPushButton("← Voltar", objectName="ghost")
        close.clicked.connect(self.reject)
        end.addStretch()
        end.addWidget(close)
        end.addWidget(self.btn_save)
        lay.addLayout(end)
        self.setMinimumWidth(740)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)  # Enter no campo do nome não pode disparar a gravação

        self.out = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.out)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.takes.setCurrentRow(0)  # antes de ligar o sinal: a sessão ainda não existe
        self.takes.currentRowChanged.connect(lambda _: self.refresh())
        self.mic.currentIndexChanged.connect(lambda _: self.refresh())
        self.quality.currentIndexChanged.connect(lambda _: self._open_session())
        self.name.textChanged.connect(lambda _: self.refresh())
        self.consent.toggled.connect(lambda _: self.refresh())
        self._open_session()

    def _open_session(self) -> None:
        """Uma pasta por qualidade: trocar a qualidade não mistura taxas e não perde o que já foi gravado."""
        q = self.quality.currentData()
        self.session = MoldeSession(self.work_dir / q, ROTEIRO, q)
        self.refresh()

    def refresh(self) -> None:
        i, on, done = max(self.takes.currentRow(), 0), self.rec is not None, self.session.done()
        for n, (title, _) in enumerate(ROTEIRO):
            note = self.notes.get((self.session.quality, n), "")
            self.takes.item(n).setText(f"{'✔' if done[n] else '○'}  {title}{'  ⚠' if note.startswith('⚠') else ''}")
        self.text.setText(ROTEIRO[i][1])
        self.result.setText("Gravando… leia o trecho e clique em Parar." if on
                            else self.notes.get((self.session.quality, i), ""))
        dev = self.mic.currentData()
        native = int(dev["defaultSampleRate"]) if dev else 0
        self.rate_note.setText("Nenhum microfone encontrado." if not dev else
                               f"Este microfone está em {native // 1000} kHz no Windows, abaixo da qualidade escolhida: use "
                               "outro microfone ou aumente a taxa nas configurações de som." if native < self.session.sr else "")
        self.btn_rec.setText("■ Parar" if on else ("● Regravar" if done[i] else "● Gravar"))
        self.btn_rec.setEnabled(on or dev is not None)
        self.btn_play.setEnabled(done[i] and not on)
        for w in (self.takes, self.mic, self.quality, self.btn_next):
            w.setEnabled(not on)
        self.btn_save.setEnabled(not on and any(done) and self.consent.isChecked() and bool(self.name.text().strip()))

    def resizeEvent(self, e) -> None:
        """Reserva a altura do trecho mais longo na largura atual: nada é cortado e a tela não pula ao trocar de trecho."""
        super().resizeEvent(e)
        self.text.ensurePolished()
        width = max(self.width() - 190 - 70, 200)
        fm = self.text.fontMetrics()
        need = max(fm.boundingRect(0, 0, width, 9999, Qt.TextWordWrap, t).height() for _, t in ROTEIRO)
        self.text.setMinimumHeight(max(need + 24, 200))

    def _tick(self) -> None:
        if self.rec is not None:
            self.meter.setValue(int(max(-60, min(0, self.rec.level_db()))))

    def _release_player(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())  # solta o arquivo: o Windows não deixa regravar um wav aberto

    def toggle(self) -> None:
        if self.rec is None:
            self._release_player()
            rec = self._factory(self.mic.currentData(), self.session.quality)
            try:
                rec.start()
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Microfone", f"Não consegui abrir o microfone: {e}")
                return
            self.rec = rec
            self.timer.start(60)
        else:
            i, audio = self.takes.currentRow(), self._stop()
            if len(audio):  # nada captado: mantém a tomada anterior
                r = self.session.save_take(i, audio)
                note = f"Ficou bom ({r.seconds:.0f} s)." if r.ok else "⚠ " + " ".join(r.warnings)
            else:
                note = "⚠ Nada foi gravado. Confira o microfone."
            self.notes[(self.session.quality, i)] = note
        self.refresh()

    def _stop(self):
        rec, self.rec = self.rec, None
        self.timer.stop()
        self.meter.setValue(-60)
        return rec.stop()

    def play(self) -> None:
        self.player.setSource(QUrl())
        self.player.setSource(QUrl.fromLocalFile(str(self.session.take_path(self.takes.currentRow()))))
        self.player.play()

    def save(self) -> None:
        self._release_player()
        try:
            p = self.session.finish(self.store, self.name.text(), self.consent.isChecked())
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Voz Avatar", f"Não consegui salvar a voz: {e}")
            return
        self.saved_id = p.id
        QMessageBox.information(self, "Voz Avatar", f"Voz “{p.name}” salva.")
        self.accept()

    def done(self, r: int) -> None:  # fechar no meio de uma gravação: solta o microfone e descarta só esse trecho
        if self.rec is not None:
            self._stop()
        self._release_player()
        super().done(r)


class _Signals(QObject):
    status = Signal(str)
    spoke = Signal(object)      # {engine, path, seconds, took}
    finished = Signal(str, str)  # erro ("" = certo) e os detalhes dele


def fill_styles(box: QComboBox, store: ProfileStore, voice: str | None, wanted: str) -> None:
    """Jeitos de falar gravados nesta voz; o `wanted` fica marcado se existir, senão o automático."""
    box.blockSignals(True)
    box.clear()
    styles = store.styles(voice) if voice else []
    if len(styles) > 1:
        box.addItem("Automático (pela frase)", AUTO)
    for s in styles:
        box.addItem(s, s)
    if not styles:
        box.addItem("Gravação inteira", "")
    box.setCurrentIndex(max(box.findData(wanted), 0))
    box.setEnabled(box.count() > 1)
    box.setToolTip("O motor imita o trecho que você gravou com este jeito de falar")
    box.blockSignals(False)


class VozPage(QStackedWidget):
    """O conteúdo da aba. Gravar a voz e gerar em lote abrem aqui dentro, no lugar do estúdio, e voltam para ele."""

    def __init__(self, cfg=None, store: ProfileStore | None = None, out_dir: Path | None = None):
        super().__init__()
        self.active = False  # a aba está na frente?
        self.studio = VozStudio(self, cfg, store, out_dir)
        self.addWidget(self.studio)
        # a rolagem em volta só refaz a conta do tamanho quando avisada
        self.currentChanged.connect(lambda _: QApplication.postEvent(self, QEvent(QEvent.LayoutRequest)))

    def minimumSizeHint(self):  # só a tela da frente conta: a maior delas não pode criar rolagem nas outras
        return self.currentWidget().minimumSizeHint()

    def open(self, d: QDialog, closed) -> None:
        d.setModal(False)
        d.setWindowFlags(Qt.Widget)
        d.setStyleSheet("")  # herda o tema da janela, inclusive quando ele muda
        self.addWidget(d)
        self.setCurrentWidget(d)

        def back(_r):
            self.setCurrentWidget(self.studio)
            self.removeWidget(d)
            d.deleteLater()
            closed(d)
        d.finished.connect(back)

    def enter(self) -> None:
        self.active = True
        self.studio.refresh()

    def leave(self) -> None:
        """Outra aba na frente: solta microfone e som. Um trabalho em andamento continua; sem ele, libera a placa de vídeo."""
        self.active = False
        for i in range(self.count()):
            w = self.widget(i)
            if isinstance(w, VozDialog) and w.rec is not None:
                w.toggle()  # encerra e guarda o trecho
            w.player.stop()
        self.free_gpu()

    def busy(self) -> bool:
        return any(w.busy() for i in range(self.count()) if hasattr(w := self.widget(i), "busy"))

    def free_gpu(self) -> None:
        if not self.active and not self.busy():
            engines.close_active()

    def stop_work(self) -> None:
        """A gravação de reunião tem prioridade na placa de vídeo: para o que a voz estiver gerando."""
        for i in range(self.count()):
            w = self.widget(i)
            if hasattr(w, "busy") and w.busy():
                w.cancel()
        self.leave()


class VozStudio(QWidget):
    """Escolhe o motor, instala, escreve um texto e gera a fala; ou gera com os dois para comparar."""

    def __init__(self, parent=None, cfg=None, store: ProfileStore | None = None, out_dir: Path | None = None):
        super().__init__(parent)
        from .config import Config
        self.page = parent if isinstance(parent, VozPage) else None
        self.cfg, self.store = cfg or Config.load(), store or ProfileStore()
        if out_dir is None:
            from .runtime import data_dir
            out_dir = data_dir() / "voz" / "falas"
        self.out_dir = Path(out_dir)
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self.results: dict[str, Path] = {}
        self.sig = _Signals()
        self.sig.status.connect(self._on_status)
        self.sig.spoke.connect(self._on_spoke)
        self.sig.finished.connect(self._on_finished)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        row = QHBoxLayout()
        row.addWidget(QLabel("Voz"))
        self.voice = QComboBox()
        row.addWidget(self.voice, 1)
        row.addSpacing(8)
        row.addWidget(QLabel("Jeito de falar"))
        self.style_box = QComboBox()
        self.style_box.currentIndexChanged.connect(self.choose_style)
        self.voice.currentIndexChanged.connect(
            lambda _: fill_styles(self.style_box, self.store, self.voice.currentData(), self.cfg.voice_style))
        row.addWidget(self.style_box, 1)
        self.btn_record = QPushButton("🎙 Gravar nova voz", objectName="ghost")
        self.btn_record.clicked.connect(self.record)
        row.addWidget(self.btn_record)
        lay.addLayout(row)

        lay.addWidget(QLabel("Motor de voz"))
        self.group = QButtonGroup(self)
        self.radio, self.btn_install, self.state = {}, {}, {}
        self.btn_play, self.btn_export = {}, {}
        for e in engines.ENGINES.values():
            box = QFrame(objectName="toolbox")
            g = QGridLayout(box)
            g.setContentsMargins(12, 10, 12, 10)
            g.setColumnStretch(0, 1)
            r = QRadioButton(e.label + ("  ·  recomendado" if e.recommended else ""))
            r.setStyleSheet("font-weight: 600;")
            r.setChecked(e.id == self.cfg.voice_engine)
            r.toggled.connect(lambda on, eid=e.id: on and self.choose(eid))
            self.group.addButton(r)
            note = QLabel(e.note, objectName="note")
            note.setWordWrap(True)
            note.setMinimumHeight(38 if len(e.note) > 90 else 0)  # duas linhas: o Qt corta o texto quebrado dentro do quadro
            state = QLabel("", objectName="note")
            inst, play, exp = (QPushButton(t, objectName="ghost") for t in ("Instalar", "▶ Ouvir", "Salvar como…"))
            inst.clicked.connect(lambda _=0, eid=e.id: self.install([eid]))
            play.clicked.connect(lambda _=0, eid=e.id: self.play(eid))
            exp.clicked.connect(lambda _=0, eid=e.id: self.export(eid))
            buttons = QHBoxLayout()
            for b in (inst, play, exp):
                buttons.addWidget(b)
            g.addWidget(r, 0, 0)
            g.addLayout(buttons, 0, 1)
            g.addWidget(note, 1, 0, 1, 2)
            g.addWidget(state, 2, 0, 1, 2)
            self.radio[e.id], self.btn_install[e.id], self.state[e.id] = r, inst, state
            self.btn_play[e.id], self.btn_export[e.id] = play, exp
            lay.addWidget(box)
        if self.group.checkedButton() is None:
            self.radio[engines.DEFAULT_ENGINE].setChecked(True)
        self.btn_both = QPushButton("Instalar os dois", objectName="ghost")
        self.btn_both.clicked.connect(lambda: self.install(list(engines.ENGINES)))
        lay.addWidget(self.btn_both, 0, Qt.AlignLeft)

        lay.addWidget(QLabel("Texto para falar"))
        self.text = QTextEdit()
        self.text.setAcceptRichText(False)
        self.text.setPlainText(SAMPLE_TEXT)
        self.text.setMinimumHeight(64)
        self.text.textChanged.connect(self.refresh)
        lay.addWidget(self.text)
        self.status, self._last = Banner(), ""
        lay.addWidget(self.status)
        end = QHBoxLayout()
        self.btn_cancel = QPushButton("Cancelar", objectName="stop")
        self.btn_cancel.clicked.connect(self.cancel)
        self.btn_compare = QPushButton("Comparar os dois", objectName="ghost")
        self.btn_compare.clicked.connect(lambda: self.speak(list(engines.ENGINES)))
        self.btn_speak = QPushButton("Gerar fala", objectName="primary")
        self.btn_speak.clicked.connect(lambda: self.speak([self.engine()]))
        self.btn_batch = QPushButton("Gerar em lote…", objectName="ghost")
        self.btn_batch.setToolTip("Muitas falas de uma vez, a partir de uma lista feita por outro app")
        self.btn_batch.clicked.connect(self.batch)
        self.btn_history = QPushButton("Histórico", objectName="ghost")
        self.btn_history.setToolTip("Tudo o que já foi gerado: ouvir, baixar, copiar ou excluir")
        self.btn_history.clicked.connect(self.history)
        end.addWidget(self.btn_history)
        end.addStretch()
        for b in (self.btn_cancel, self.btn_batch, self.btn_compare, self.btn_speak):
            end.addWidget(b)
        lay.addLayout(end)
        self.setMinimumWidth(680)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
        self.out = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.out)
        self.load_voices()
        from .cuda_setup import gpu_present
        if not gpu_present():
            self.status.show_state("info", "Não encontrei uma placa NVIDIA: os motores funcionam, mas ficam muito lentos.")

    # ---- estado da tela ----
    def engine(self) -> str:
        return next(k for k, r in self.radio.items() if r.isChecked())

    def busy(self) -> bool:
        return self._thread is not None

    def load_voices(self, select: str = "") -> None:
        self.voice.clear()
        for p in self.store.list():
            self.voice.addItem(p.name, p.id)
        if select:
            self.voice.setCurrentIndex(max(self.voice.findData(select), 0))
        fill_styles(self.style_box, self.store, self.voice.currentData(), self.cfg.voice_style)
        self.refresh()

    def refresh(self) -> None:
        busy, ok = self.busy(), {e: engines.installed(e) for e in engines.ENGINES}
        for e in engines.ENGINES:
            self.btn_install[e].setVisible(not ok[e])
            self.btn_install[e].setEnabled(not busy)
            self.btn_play[e].setVisible(e in self.results)
            self.btn_export[e].setVisible(e in self.results)
            if e not in self.results:
                self.state[e].setText("Instalado" if ok[e] else "Não instalado (ocupa cerca de 10 GB)")
            self.radio[e].setEnabled(not busy)
        ready = not busy and self.voice.count() > 0 and bool(self.text.toPlainText().strip())
        self.btn_both.setVisible(not any(ok.values()))
        self.btn_both.setEnabled(not busy)
        self.btn_speak.setEnabled(ready and ok[self.engine()])
        self.btn_compare.setEnabled(ready and all(ok.values()))
        self.btn_batch.setEnabled(not busy and self.voice.count() > 0 and ok[self.engine()])
        self.btn_cancel.setVisible(busy)
        for w in (self.voice, self.btn_record, self.btn_history, self.text):
            w.setEnabled(not busy)
        self.style_box.setEnabled(not busy and self.style_box.count() > 1)

    def choose_style(self, _i: int) -> None:
        self.cfg.voice_style = self.style_box.currentData() or ""
        self.cfg.save()

    def choose(self, engine_id: str) -> None:
        self.cfg.voice_engine = engine_id  # vale também para a linha de comando e a API
        self.cfg.save()
        if hasattr(self, "btn_cancel"):
            self.refresh()

    # ---- ações ----
    def record(self) -> None:
        self._release_player()
        self.page.open(VozDialog(self.page, self.cfg.mic_device, self.store),
                       lambda d: d.saved_id and self.load_voices(d.saved_id))

    def history(self) -> None:
        from .ui_voz_historico import HistoryDialog
        self._release_player()

        def back(_d):  # o que foi excluído lá não pode continuar com botão de ouvir aqui
            self.results = {e: p for e, p in self.results.items() if p.exists()}
            self.refresh()
        self.page.open(HistoryDialog(self.page, self.out_dir, self.out_dir.parent / "lotes"), back)

    def batch(self) -> None:
        from .ui_voz_lote import BatchDialog
        self._release_player()
        self.page.open(BatchDialog(self.page, self.store, self.voice.currentData(), self.engine(),
                                   style=self.style_box.currentData() or ""), lambda d: self.page.free_gpu())

    def _start(self, job) -> None:
        self._cancel.clear()

        def run():
            error = details = ""
            try:
                job()
            except engines.Cancelled:
                error = "Cancelado."
            except Exception as e:  # noqa: BLE001
                error = "Cancelado." if self._cancel.is_set() else str(e) or type(e).__name__
                details = getattr(e, "details", "")
            self.sig.finished.emit(error, details)
        self.status.show_state("work", "Começando…")
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        self.refresh()

    def install(self, ids: list[str]) -> None:
        def job():
            for e in ids:
                engines.install(e, self.sig.status.emit, self._cancel.is_set)
            self.sig.status.emit("Pronto: motor instalado.")
        self._start(job)

    def speak(self, ids: list[str]) -> None:
        text, voice, style = self.text.toPlainText().strip(), self.voice.currentData(), self.style_box.currentData() or ""
        self._release_player()
        self.results.clear()

        def job():
            import time
            self.out_dir.mkdir(parents=True, exist_ok=True)
            stamp = f"{datetime.now():%Y-%m-%d_%H%M%S}"
            for e in ids:  # um depois do outro: os dois juntos disputariam a memória da placa de vídeo
                if self._cancel.is_set():
                    raise engines.Cancelled()
                self.sig.status.emit(f"{engines.ENGINES[e].label}: abrindo o motor (a primeira vez demora mais)…")
                engines.get_engine(e)
                if self._cancel.is_set():
                    raise engines.Cancelled()
                self.sig.status.emit(f"{engines.ENGINES[e].label}: gerando a fala…")
                t = time.perf_counter()
                enc, meta = render(self.store, voice, text, e, style=style)
                path = self.out_dir / f"{stamp}_{e}.{enc.ext}"
                path.write_bytes(enc.data)
                path.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
                self.sig.spoke.emit({"engine": e, "path": path, "seconds": enc.duration_s, "took": time.perf_counter() - t})
            self.sig.status.emit("Ouça os dois e marque o motor que ficou mais parecido com você." if len(ids) > 1 else "Pronto.")
        self._start(job)

    def cancel(self) -> None:
        self._cancel.set()
        self.status.show_state("work", "Cancelando…")
        engines.close_active()  # interrompe uma fala no meio; a instalação para sozinha pelo aviso acima

    def _on_status(self, m: str) -> None:
        self._last = m
        if not self._cancel.is_set():
            self.status.show_state("work", m)

    def _on_spoke(self, r: dict) -> None:
        self.results[r["engine"]] = r["path"]
        self.state[r["engine"]].setText(f"Fala de {r['seconds']:.0f} s, gerada em {r['took']:.0f} s")
        self.refresh()

    def _on_finished(self, error: str, details: str) -> None:
        self._thread = None
        if self._cancel.is_set():
            self.status.show_state("info", "Cancelado.")
        elif error:
            self.status.show_state("error", "Não deu certo", error, details)
        else:
            self.status.show_state("ok", self._last)
        if self._cancel.is_set():
            engines.close_active()  # cancelado enquanto o motor abria: ele pode ter ficado carregado
        self.refresh()
        if self.page:
            self.page.free_gpu()

    def _release_player(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())

    def play(self, engine_id: str) -> None:
        self._release_player()
        self.player.setSource(QUrl.fromLocalFile(str(self.results[engine_id])))
        self.player.play()

    def export(self, engine_id: str) -> None:
        src = self.results[engine_id]
        name, _ = QFileDialog.getSaveFileName(self, "Salvar fala", str(Path.home() / src.name), f"Áudio (*.{FORMATS['wav'][3]})")
        if name:
            try:
                shutil.copyfile(src, name)
                shutil.copyfile(src.with_suffix(".json"), Path(name).with_suffix(".json"))
            except OSError as e:
                QMessageBox.warning(self, "Voz Avatar", f"Não consegui salvar: {e}")
