"""Tela "Histórico" do Voz Avatar: tudo o que já foi gerado, para ouvir, baixar, copiar para outro app ou excluir."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from .voz import historico
from .voz.engines import ENGINES
from .voz.historico import Speech


_copied: list[QUrl] = []


def _drop_clipboard() -> None:
    """Fechar o app com arquivos nossos ainda copiados derruba o Qt: solta a cópia antes, se ela ainda for a nossa."""
    board = QApplication.clipboard()
    if _copied and board.mimeData().urls() == _copied:
        board.clear()


class HistoryDialog(QDialog):
    def __init__(self, parent, speeches: Path, batches: Path):
        super().__init__(parent)
        self.speeches, self.batches = Path(speeches), Path(batches)
        self.setWindowTitle("Voz Avatar · Histórico")
        self.setModal(True)
        self.setStyleSheet(parent.styleSheet() if parent else "")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(QLabel("Histórico de falas", objectName="brand"))
        top.addStretch()
        self.search = QLineEdit(placeholderText="Buscar no texto")
        self.search.setMinimumWidth(260)
        self.search.textChanged.connect(self._filter)
        top.addWidget(self.search)
        lay.addLayout(top)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Fala", "Jeito", "Duração", "Motor", "Quando"])
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for c, w in ((1, 100), (2, 75), (3, 140), (4, 150)):
            self.tree.setColumnWidth(c, w)
        self.tree.itemSelectionChanged.connect(self.refresh)
        self.tree.itemDoubleClicked.connect(lambda i, _c: i.parent() and self.play())
        lay.addWidget(self.tree, 1)
        self.status = QLabel("", objectName="note")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        end = QHBoxLayout()
        close, self.btn_folder, self.btn_play, self.btn_copy, self.btn_save, self.btn_delete = (
            QPushButton(t, objectName=n) for t, n in (("← Voltar", "ghost"), ("Abrir pasta", "ghost"), ("▶ Ouvir", "ghost"),
                                                      ("Copiar", "ghost"), ("Baixar…", "flat"), ("Excluir", "ghost")))
        self.btn_copy.setToolTip("Copia os arquivos: cole com Ctrl+V numa pasta, e-mail ou conversa")
        self.btn_delete.setToolTip("Manda para a Lixeira do Windows")
        for b, fn in ((close, self.reject), (self.btn_folder, self.open_folder), (self.btn_play, self.play),
                      (self.btn_copy, self.copy), (self.btn_save, self.save), (self.btn_delete, self.delete)):
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=0, f=fn: f())
        end.addWidget(close)
        end.addStretch()
        for b in (self.btn_folder, self.btn_delete, self.btn_play, self.btn_copy, self.btn_save):
            end.addWidget(b)
        lay.addLayout(end)
        self.out = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.out)
        self.reload()

    def reload(self) -> None:
        opened = {self.tree.topLevelItem(i).text(0).split("  ·")[0] for i in range(self.tree.topLevelItemCount())
                  if self.tree.topLevelItem(i).isExpanded()}
        self.tree.clear()
        for g in historico.load(self.speeches, self.batches):
            head = QTreeWidgetItem([f"{g.name}  ·  {len(g.items)} fala{'s' if len(g.items) > 1 else ''}"])
            head.setData(0, Qt.UserRole, g.folder)
            for s in g.items:
                label = ENGINES[s.engine].label if s.engine in ENGINES else s.engine
                row = QTreeWidgetItem([" ".join(s.text.split()), s.style, f"{s.seconds:.1f} s", label, f"{s.when:%d/%m/%Y %H:%M}"])
                row.setData(0, Qt.UserRole, s)
                row.setToolTip(0, s.text[:500])
                head.addChild(row)
            self.tree.addTopLevelItem(head)
            head.setExpanded(not g.is_batch or g.name in opened)
        self._filter()

    def _filter(self, *_):
        want = self.search.text().strip().casefold()
        for i in range(self.tree.topLevelItemCount()):
            head = self.tree.topLevelItem(i)
            shown = 0
            for j in range(head.childCount()):
                hide = want not in head.child(j).text(0).casefold()
                head.child(j).setHidden(hide)
                shown += not hide
            head.setHidden(not shown)
            if want and shown:
                head.setExpanded(True)
        self.refresh()

    def selected(self) -> list[Speech]:
        """As falas marcadas; marcar o título de um grupo vale por todas as falas dele que estão à vista."""
        out: dict[Path, Speech] = {}
        for i in self.tree.selectedItems():
            for row in ([i] if i.parent() else [i.child(j) for j in range(i.childCount())]):
                if not row.isHidden():
                    s = row.data(0, Qt.UserRole)
                    out[s.path] = s
        return list(out.values())

    def refresh(self) -> None:
        n = len(self.selected())
        self.btn_play.setEnabled(n == 1)
        for b in (self.btn_copy, self.btn_save, self.btn_delete):
            b.setEnabled(n > 0)
        if not self.tree.topLevelItemCount():
            self.status.setText("Nada gerado ainda.")
        else:
            self.status.setText(f"{n} selecionada{'s' if n > 1 else ''}." if n else
                                "Selecione uma ou mais falas (Ctrl ou Shift). O título de um lote seleciona o lote inteiro.")

    def _release_player(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())

    def play(self) -> None:
        sel = self.selected()
        if len(sel) == 1:
            self._release_player()
            self.player.setSource(QUrl.fromLocalFile(str(sel[0].path)))
            self.player.play()

    def copy(self) -> None:
        sel = self.selected()
        data = QMimeData()
        if not _copied:
            QApplication.instance().aboutToQuit.connect(_drop_clipboard)
        _copied[:] = [QUrl.fromLocalFile(str(s.path)) for s in sel]
        data.setUrls(_copied)
        QApplication.clipboard().setMimeData(data)
        self.status.setText(f"{len(sel)} arquivo{'s copiados' if len(sel) > 1 else ' copiado'}. Cole com Ctrl+V onde quiser.")

    def save(self) -> None:
        import shutil
        sel, base = self.selected(), Path.home() / "Downloads"
        try:
            if len(sel) == 1:
                s = sel[0]
                name, _ = QFileDialog.getSaveFileName(self, "Baixar fala", str(base / s.nice_name), f"Áudio (*{s.path.suffix})")
                if name:
                    shutil.copyfile(s.path, name)
                    self.status.setText(f"Salva em {name}")
            else:
                folder = QFileDialog.getExistingDirectory(self, f"Baixar {len(sel)} falas para a pasta", str(base))
                if folder:
                    historico.copy_to(sel, Path(folder))
                    self.status.setText(f"{len(sel)} falas salvas em {folder}")
        except OSError as e:
            QMessageBox.warning(self, "Voz Avatar", f"Não consegui salvar: {e}")

    def open_folder(self) -> None:
        sel = self.selected()
        folder = sel[0].path.parent if sel else self.speeches.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def delete(self) -> None:
        sel = self.selected()
        what = f"“{sel[0].text[:80]}”" if len(sel) == 1 else f"{len(sel)} falas"
        if QMessageBox.question(self, "Excluir", f"Mandar {what} para a Lixeira?") != QMessageBox.Yes:
            return
        self._release_player()  # o Windows não move um arquivo que está tocando
        try:
            historico.delete(sel)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Voz Avatar", f"Não consegui excluir: {e}")
        self.reload()

    def done(self, r: int) -> None:
        self._release_player()
        super().done(r)
