"""Tela "Gerar em lote" do Voz Avatar: lista de falas de outro app → áudios prontos, com ouvir e refazer."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .ui_voz_aviso import Banner
from .voz import engines
from .voz.batch import Batch, BatchJob, Item, keep_list, kept_lists, load_list, percent


class _Signals(QObject):
    begin = Signal(object)              # Item que começou a ser gerado
    item = Signal(object, object, str)  # Item, dados (ou None), erro
    finished = Signal(str, str)         # erro ("" = certo) e os detalhes dele


class BatchDialog(QDialog):
    def __init__(self, parent, store, voice: str, engine: str, out_root: Path | None = None,
                 style: str = ""):
        super().__init__(parent)
        if out_root is None:
            from .runtime import data_dir
            out_root = data_dir() / "voz" / "lotes"
        self.store, self.voice, self.engine_id, self.out_root = store, voice, engine, Path(out_root)
        self.lists_dir = self.out_root.parent / "listas"  # cópia das listas abertas, para não procurar o arquivo de novo
        self.job: BatchJob | None = None
        self.errors: dict[str, str] = {}
        self._thread: threading.Thread | None = None
        self._cancel, self._closing = threading.Event(), False
        self.sig = _Signals()
        self.sig.begin.connect(self._on_begin)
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
        self.btn_open = QPushButton("Abrir outra…", objectName="ghost")
        self.btn_open.clicked.connect(self.choose_list)
        self.only_check = QCheckBox("Mostrar só as que precisam de atenção")
        self.only_check.toggled.connect(self.refresh)
        from .ui_voz import fill_styles
        self.style_box = QComboBox()
        fill_styles(self.style_box, store, voice, style)
        self.style_box.currentIndexChanged.connect(self._style_changed)
        self.lists = QComboBox()
        self.lists.setPlaceholderText("Nenhuma lista guardada")
        self.lists.setMinimumWidth(260)
        self.lists.activated.connect(lambda _i: self.open_list(self.lists.currentData()))
        pick = QHBoxLayout()
        pick.addWidget(QLabel("Lista"))
        pick.addWidget(self.lists, 1)
        pick.addWidget(self.btn_open)
        lay.addLayout(pick)
        top.addWidget(QLabel("Jeito de falar"))
        top.addWidget(self.style_box)
        top.addStretch()
        top.addWidget(self.only_check)
        self.btn_all = QPushButton("Selecionar todas", objectName="ghost")
        self.btn_all.setAutoDefault(False)
        self.btn_all.clicked.connect(self.toggle_all)
        top.addSpacing(8)
        top.addWidget(self.btn_all)
        lay.addLayout(top)
        total = QHBoxLayout()
        self.total_bar = QProgressBar(objectName="total")
        self.total_bar.setTextVisible(False)
        self.total_bar.setFixedHeight(14)
        self.total_text = QLabel(objectName="avisoTitulo")
        total.addWidget(self.total_bar, 1)
        total.addWidget(self.total_text)
        lay.addLayout(total)
        self.status = Banner()  # em cima da lista: é o que diz se está trabalhando, se acabou ou se falhou
        self.status.show_state("info", "Abra a lista de falas", "É o arquivo .json feito pelo outro app.")
        self._doing: Item | None = None
        self._total = self._count = 0
        self._first = 0.0
        lay.addWidget(self.status)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Fala", "Situação"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 330)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.itemSelectionChanged.connect(self.refresh)
        self.table.itemDoubleClicked.connect(lambda _: self.play())
        lay.addWidget(self.table, 1)
        end = QHBoxLayout()
        close = QPushButton("← Voltar", objectName="ghost")
        self.btn_play = QPushButton("▶ Ouvir", objectName="ghost")
        self.btn_redo = QPushButton("Refazer selecionadas", objectName="ghost")
        self.btn_zip = QPushButton("Salvar pacote (.zip)…", objectName="ghost")
        self.btn_cancel = QPushButton("Parar", objectName="stop")
        self.btn_run = QPushButton("Gerar", objectName="primary")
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
        self._fill_lists()
        if self.lists.count():  # volta para a última lista usada, na etapa em que ela parou
            self.open_list(self.lists.itemData(0))

    # ---- estado ----
    def busy(self) -> bool:
        return self._thread is not None

    def choose_list(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Abrir lista de falas", str(Path.home() / "Downloads"), "Lista de falas (*.json)")
        if path:
            self.open_list(Path(path))

    def _job(self, batch: Batch) -> BatchJob:
        # pasta própria por lista, voz e motor: trocar de voz não mistura os áudios
        return BatchJob(batch, self.store, self.voice, self.engine_id,
                        self.out_root / f"{batch.name}_{self.voice}_{self.engine_id}", self.style_box.currentData() or "")

    @staticmethod
    def _progress(job: BatchJob) -> tuple[int, int]:
        total = len(job.batch.items)
        return total - len(job.pending()), total

    def _fill_lists(self) -> None:
        self.lists.clear()
        for path, batch in kept_lists(self.lists_dir):
            done, total = self._progress(self._job(batch))
            self.lists.addItem(self._list_label(batch.name, done, total), path)

    @staticmethod
    def _list_label(name: str, done: int, total: int) -> str:
        return f"{name}  ·  {done} de {total} prontas  ·  {percent(done, total)}%"

    def _show_total(self) -> None:
        done, total = self._progress(self.job) if self.job else (0, 0)
        for w in (self.total_bar, self.total_text):
            w.setVisible(bool(total))
        self.total_bar.setRange(0, total or 1)
        self.total_bar.setValue(done)
        self.total_text.setText(f"{percent(done, total)}% da lista  ·  {done} de {total}")
        if self.job and self.lists.currentIndex() >= 0:
            self.lists.setItemText(self.lists.currentIndex(), self._list_label(self.job.batch.name, done, total))

    def open_list(self, path: Path) -> None:
        try:
            batch = load_list(path)
            keep_list(path, self.lists_dir)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, "Voz Avatar", str(e))
            return
        self._release_player()
        self.job = self._job(batch)
        self._fill_lists()
        self.lists.setCurrentIndex(0)
        self.errors.clear()
        self.table.setRowCount(len(batch.items))
        for r, it in enumerate(batch.items):
            for c, t in enumerate((it.text, "")):
                self.table.setItem(r, c, QTableWidgetItem(t))
            self.table.item(r, 0).setToolTip(it.file)
        self.refresh()
        self._summary()

    def _style_changed(self, _i: int) -> None:
        if self.job:
            self.job.style = self.style_box.currentData() or ""
            self.refresh()
            self._summary()
            self._relist()

    def _relist(self) -> None:
        """Atualiza a situação de cada lista no seletor, sem trocar a que está aberta."""
        now = self.lists.currentIndex()
        self._fill_lists()
        self.lists.setCurrentIndex(now)

    def _state(self, it: Item) -> tuple[str, bool]:
        """(texto da situação, precisa de atenção)"""
        info = self.job.info(it)
        if it == self._doing:
            return "⏳ Gerando agora…", False
        if it.file in self.errors:
            return "❌ Erro: " + self.errors[it.file], True
        if info is None:
            plan = self.job.style_for(it)
            return "Falta gerar" + (f"  ·  {plan}" if plan else ""), False
        how = self.job.used(info)
        if self.job.outdated(it):
            return f"Falta refazer  ·  {self.job.style_for(it)} (está em {how})", False
        return f"✅ {info['segundos']:.1f} s" + (f"  ·  {how}" if how else "") + ("  ·  ⚠ conferir" if info["conferir"] else ""), info["conferir"]

    def _summary(self) -> None:
        total, missing = len(self.job.batch.items), len(self.job.pending())
        check = sum(self._state(i)[1] for i in self.job.batch.items)
        extra = f"{check} para conferir: ouça e refaça se saiu estranha." if check else ""
        redo = sum(self.job.outdated(i) for i in self.job.batch.items)
        if missing:
            todo = f"Faltam {missing}" + (f", sendo {redo} para refazer com outro jeito" if redo else "")
            self.status.show_state("info", f"{total - missing} de {total} falas prontas",
                                   " ".join(x for x in (f"{todo}. Clique em Gerar para começar.", extra) if x))
        else:
            self.status.show_state("ok", f"As {total} falas estão prontas", extra or "Salve o pacote para levar ao outro app.")

    def selected(self) -> list[Item]:
        return [self.job.batch.items[r] for r in sorted({i.row() for i in self.table.selectedIndexes()})
                if not self.table.isRowHidden(r)] if self.job else []

    def _all_selected(self) -> bool:
        shown = sum(not self.table.isRowHidden(r) for r in range(self.table.rowCount()))
        return shown > 0 and len(self.selected()) == shown

    def toggle_all(self) -> None:
        """Marca todas as falas que estão à vista; se já estão todas marcadas, desmarca."""
        if self._all_selected():
            self.table.clearSelection()
        else:
            self.table.selectAll()

    def refresh(self) -> None:
        busy, missing = self.busy(), len(self.job.pending()) if self.job else 0
        if self.job:
            for r, it in enumerate(self.job.batch.items):
                text, attention = self._state(it)
                self.table.item(r, 1).setText(text)
                self.table.item(r, 1).setToolTip(text)
                self.table.setRowHidden(r, self.only_check.isChecked() and not attention)
        sel = self.selected()
        self._show_total()
        self.btn_all.setText("Desmarcar todas" if self._all_selected() else "Selecionar todas")
        self.btn_all.setEnabled(bool(self.job) and not busy)
        self.btn_open.setEnabled(not busy)
        self.lists.setEnabled(not busy and self.lists.count() > 0)
        self.style_box.setEnabled(not busy and self.style_box.count() > 1)
        self.btn_run.setVisible(not busy)
        self.btn_run.setEnabled(missing > 0)
        self.btn_run.setText(f"Gerar {missing} falas" if missing > 1 else "Gerar")
        self.btn_redo.setText(f"Refazer {len(sel)} selecionada{'s' if len(sel) > 1 else ''}" if sel else "Refazer selecionadas")
        self.btn_redo.setToolTip("" if sel else "Clique antes nas falas da lista que quer refazer (Ctrl ou Shift para várias)")
        self.btn_redo.setVisible(not busy)
        self.btn_zip.setVisible(not busy)
        self.btn_cancel.setEnabled(not self._cancel.is_set())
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
        self._total, self._count, self._doing = len(items), 0, None
        self.status.show_state("work", "Abrindo o motor de voz…", "Pode levar alguns minutos na primeira vez. Depois as falas saem em sequência.")

        def work():
            error = details = ""
            try:
                engines.get_engine(self.engine_id)
                self.job.run(items, self.sig.item.emit, self._cancel.is_set, chosen, self.sig.begin.emit)
            except engines.Cancelled:
                pass
            except Exception as e:  # noqa: BLE001
                error, details = str(e) or type(e).__name__, getattr(e, "details", "")
            self.sig.finished.emit(error, details)
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        self.refresh()

    def _row(self, it: Item) -> None:
        r = self.job.batch.items.index(it)
        self.table.item(r, 1).setText(self._state(it)[0])
        self.table.scrollToItem(self.table.item(r, 0))

    def _on_begin(self, it: Item) -> None:
        if self._cancel.is_set():
            return
        self._first = self._first if self._count else time.monotonic()
        self._doing = it
        self._row(it)
        left = ""
        if self._count >= 3:  # antes disso a conta ainda não diz nada
            mins = round((time.monotonic() - self._first) / self._count * (self._total - self._count) / 60)
            left = f"  ·  faltam uns {mins} min" if mins else "  ·  falta menos de 1 min"
        self.status.show_state("work", f"Gerando {self._count + 1} de {self._total}  ·  {percent(self._count, self._total)}%{left}", f"“{it.text}”",
                               done=self._count, total=self._total)

    def _on_item(self, it: Item, info: dict | None, error: str) -> None:
        if error:
            self.errors[it.file] = error
        self._doing = None
        self._count += 1
        self._row(it)
        self._show_total()

    def _on_finished(self, error: str, details: str) -> None:
        self._thread, self._doing = None, None
        stopped = self._cancel.is_set()
        self._relist()
        self.refresh()
        self._summary()
        if stopped:
            self.status.show_state("info", "Parado", f"{self._count} feita{'s' if self._count != 1 else ''} agora. "
                                                     "O que ficou pronto está guardado; clique em Gerar para continuar.")
        elif error:
            self.status.show_state("error", "Não consegui gerar: nada está rodando", error, details)
        elif self.errors:
            self.status.show_state("error", f"{len(self.errors)} de {self._total} falas deram erro",
                                   "Elas estão marcadas na lista: selecione e clique em Refazer para tentar de novo.",
                                   "\n".join(f"{k}: {v}" for k, v in self.errors.items()))
        if self._cancel.is_set():
            engines.close_active()  # parado enquanto o motor abria: ele pode ter ficado carregado
        if self._closing:
            self.reject()
        elif hasattr(self.parent(), "free_gpu"):
            self.parent().free_gpu()

    def cancel(self) -> None:
        self._cancel.set()
        self.status.show_state("work", "Parando…")
        self.btn_cancel.setEnabled(False)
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
                self.status.show_state("ok", f"Pacote com {n} falas salvo", name)
            except OSError as e:
                QMessageBox.warning(self, "Voz Avatar", f"Não consegui salvar: {e}")

    def done(self, r: int) -> None:
        if self.busy():
            self._closing = True
            self.cancel()
            return
        self._release_player()
        super().done(r)
