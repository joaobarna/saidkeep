"""Tela "Gerar em lote" do Voz Avatar: lista de falas de outro app → áudios prontos, com ouvir e refazer."""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .voz import engines
from .voz.batch import BatchJob, Item, load_list


class _Signals(QObject):
    item = Signal(object, object, str)  # Item, dados (ou None), erro
    finished = Signal(str)


class BatchDialog(QDialog):
    def __init__(self, parent, store, voice: str, engine: str, out_root: Path | None = None,
                 style: str = ""):
        super().__init__(parent)
        if out_root is None:
            from .runtime import data_dir
            out_root = data_dir() / "voz" / "lotes"
        self.store, self.voice, self.engine_id, self.out_root = store, voice, engine, Path(out_root)
        self.job: BatchJob | None = None
        self.errors: dict[str, str] = {}
        self._thread: threading.Thread | None = None
        self._cancel, self._closing = threading.Event(), False
        self.sig = _Signals()
        self.sig.item.connect(self._on_item)
        self.sig.finished.connect(self._on_finished)

        self.setWindowTitle("Voz Avatar · Gerar em lote")
        self.setModal(True)
        self.setStyleSheet(parent.styleSheet() if parent else "")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(QLabel("Gerar em lote", objectName="brand"))
        label = engines.ENGINES[engine].label if engine in engines.ENGINES else engine
        lay.addWidget(QLabel(f"Voz: {store.get(voice).name}  ·  Motor: {label}", objectName="note"))
        top = QHBoxLayout()
        self.btn_open = QPushButton("Abrir lista…", objectName="ghost")
        self.btn_open.clicked.connect(self.choose_list)
        self.only_check = QCheckBox("Mostrar só as que precisam de atenção")
        self.only_check.toggled.connect(self.refresh)
        from .ui_voz import fill_styles
        self.style_box = QComboBox()
        fill_styles(self.style_box, store, voice, style)
        self.style_box.currentIndexChanged.connect(self._style_changed)
        top.addWidget(self.btn_open)
        top.addSpacing(12)
        top.addWidget(QLabel("Jeito de falar"))
        top.addWidget(self.style_box)
        top.addStretch()
        top.addWidget(self.only_check)
        lay.addLayout(top)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Fala", "Situação"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 270)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.itemSelectionChanged.connect(self.refresh)
        self.table.itemDoubleClicked.connect(lambda _: self.play())
        lay.addWidget(self.table, 1)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        self.status = QLabel("Abra a lista de falas (.json) feita pelo outro app.", objectName="note")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        end = QHBoxLayout()
        close = QPushButton("← Voltar", objectName="ghost")
        self.btn_play = QPushButton("▶ Ouvir", objectName="ghost")
        self.btn_redo = QPushButton("Refazer selecionadas", objectName="ghost")
        self.btn_zip = QPushButton("Salvar pacote (.zip)…", objectName="ghost")
        self.btn_cancel = QPushButton("Parar", objectName="ghost")
        self.btn_run = QPushButton("Gerar", objectName="flat")
        for b, fn in ((close, self.reject), (self.btn_play, self.play), (self.btn_redo, self.redo),
                      (self.btn_zip, self.save_zip), (self.btn_cancel, self.cancel), (self.btn_run, self.run)):
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=0, f=fn: f())
        end.addWidget(close)
        end.addStretch()
        for b in (self.btn_play, self.btn_redo, self.btn_zip, self.btn_cancel, self.btn_run):
            end.addWidget(b)
        lay.addLayout(end)
        self.resize(820, 620)
        self.out = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.out)
        self.refresh()

    # ---- estado ----
    def busy(self) -> bool:
        return self._thread is not None

    def choose_list(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Abrir lista de falas", str(Path.home() / "Downloads"), "Lista de falas (*.json)")
        if path:
            self.open_list(Path(path))

    def open_list(self, path: Path) -> None:
        try:
            batch = load_list(path)
        except ValueError as e:
            QMessageBox.warning(self, "Voz Avatar", str(e))
            return
        # pasta própria por lista, voz e motor: trocar de voz não mistura os áudios
        self.job = BatchJob(batch, self.store, self.voice, self.engine_id,
                            self.out_root / f"{batch.name}_{self.voice}_{self.engine_id}", self.style_box.currentData() or "")
        self.errors.clear()
        self.table.setRowCount(len(batch.items))
        for r, it in enumerate(batch.items):
            for c, t in enumerate((it.text, "")):
                self.table.setItem(r, c, QTableWidgetItem(t))
            self.table.item(r, 0).setToolTip(it.file)
        self.bar.setMaximum(len(batch.items))
        self.refresh()
        self._summary()

    def _style_changed(self, _i: int) -> None:
        if self.job:
            self.job.style = self.style_box.currentData() or ""
            self.refresh()
            self._summary()

    def _state(self, it: Item) -> tuple[str, bool]:
        """(texto da situação, precisa de atenção)"""
        info = self.job.info(it)
        if it.file in self.errors:
            return "Erro: " + self.errors[it.file], True
        if info is None:
            plan = self.job.style_for(it)
            return "Falta gerar" + (f"  ·  {plan}" if plan else ""), False
        how = self.job.used(info)
        if self.job.outdated(it):
            return f"Refazer  ·  {how} → {self.job.style_for(it)}", False
        return f"{info['segundos']:.1f} s" + (f"  ·  {how}" if how else "") + ("  ·  conferir" if info["conferir"] else ""), info["conferir"]

    def _summary(self) -> None:
        total, missing = len(self.job.batch.items), len(self.job.pending())
        check = sum(self._state(i)[1] for i in self.job.batch.items)
        extra = f" {check} para conferir: ouça e refaça se saiu estranha." if check else ""
        self.status.setText(f"{total - missing} de {total} falas prontas.{extra}")

    def selected(self) -> list[Item]:
        return [self.job.batch.items[r] for r in sorted({i.row() for i in self.table.selectedIndexes()})
                if not self.table.isRowHidden(r)] if self.job else []

    def refresh(self) -> None:
        busy, missing = self.busy(), len(self.job.pending()) if self.job else 0
        if self.job:
            for r, it in enumerate(self.job.batch.items):
                text, attention = self._state(it)
                self.table.item(r, 1).setText(text)
                self.table.item(r, 1).setToolTip(text)
                self.table.setRowHidden(r, self.only_check.isChecked() and not attention)
            self.bar.setValue(len(self.job.batch.items) - missing)
        sel = self.selected()
        self.btn_open.setEnabled(not busy)
        self.style_box.setEnabled(not busy and self.style_box.count() > 1)
        self.btn_run.setVisible(not busy)
        self.btn_run.setEnabled(missing > 0)
        self.btn_run.setText(f"Gerar {missing} falas" if missing > 1 else "Gerar")
        self.btn_cancel.setVisible(busy)
        self.btn_play.setEnabled(len(sel) == 1 and self.job.info(sel[0]) is not None)
        self.btn_redo.setEnabled(bool(sel) and not busy)
        self.btn_zip.setEnabled(bool(self.job) and not busy and any(self.job.info(i) for i in self.job.batch.items))

    # ---- ações ----
    def run(self) -> None:
        self._start(self.job.pending())

    def redo(self) -> None:
        self._start(self.selected(), chosen=True)

    def _start(self, items: list[Item], chosen: bool = False) -> None:
        self._release_player()  # o Windows não troca um arquivo que está tocando
        self._cancel.clear()
        self.job.style = self.style_box.currentData() or ""
        self.errors.clear()
        self.status.setText("Abrindo o motor (a primeira vez demora mais)…")

        def work():
            error = ""
            try:
                engines.get_engine(self.engine_id)
                self.job.run(items, self.sig.item.emit, self._cancel.is_set, chosen)
            except engines.Cancelled:
                error = "Parado. O que já foi gerado está guardado."
            except Exception as e:  # noqa: BLE001
                error = "Parado. O que já foi gerado está guardado." if self._cancel.is_set() else str(e) or type(e).__name__
            self.sig.finished.emit(error)
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        self.refresh()

    def _on_item(self, it: Item, info: dict | None, error: str) -> None:
        if error:
            self.errors[it.file] = error
        r = self.job.batch.items.index(it)
        self.table.item(r, 1).setText(self._state(it)[0])
        self.table.scrollToItem(self.table.item(r, 0))
        self.bar.setValue(len(self.job.batch.items) - len(self.job.pending()))
        if not self._cancel.is_set():
            self.status.setText(f"Gerando… {self.bar.value()} de {self.bar.maximum()} prontas. Pode deixar rodando.")

    def _on_finished(self, error: str) -> None:
        self._thread = None
        self.refresh()
        self._summary()
        if error:
            self.status.setText(error)
        if self._cancel.is_set():
            engines.close_active()  # parado enquanto o motor abria: ele pode ter ficado carregado
        if self._closing:
            self.reject()
        elif hasattr(self.parent(), "free_gpu"):
            self.parent().free_gpu()

    def cancel(self) -> None:
        self._cancel.set()
        self.status.setText("Parando…")
        engines.close_active()

    def _release_player(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())

    def play(self) -> None:
        sel = self.selected()
        if len(sel) == 1 and self.job.info(sel[0]):
            self._release_player()
            self.player.setSource(QUrl.fromLocalFile(str(self.job.path(sel[0]))))
            self.player.play()

    def save_zip(self) -> None:
        name, _ = QFileDialog.getSaveFileName(self, "Salvar pacote", str(Path.home() / "Downloads" / f"{self.job.batch.name}-vozes.zip"),
                                              "Pacote (*.zip)")
        if name:
            try:
                n = self.job.export_zip(Path(name))
                self.status.setText(f"Pacote com {n} falas salvo em {name}")
            except OSError as e:
                QMessageBox.warning(self, "Voz Avatar", f"Não consegui salvar: {e}")

    def done(self, r: int) -> None:
        if self.busy():
            self._closing = True
            self.cancel()
            return
        self._release_player()
        super().done(r)
