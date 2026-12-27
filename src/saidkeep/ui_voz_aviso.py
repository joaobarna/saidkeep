"""Faixa de aviso das telas de voz: mostra, sem deixar dúvida, se está trabalhando (com relógio), se terminou ou se falhou."""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QMessageBox, QProgressBar, QPushButton

ICONS = {"info": "", "work": "⏳", "ok": "✅", "error": "❌"}


def clock(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m // 60}:{m % 60:02}:{s:02}" if m >= 60 else f"{m}:{s:02}"


class Banner(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent, objectName="aviso")
        g = QGridLayout(self)
        g.setContentsMargins(14, 10, 14, 10)
        g.setColumnStretch(1, 1)
        self.icon, self.title, self.detail = QLabel(), QLabel(objectName="avisoTitulo"), QLabel(objectName="note")
        for w in (self.title, self.detail):
            w.setWordWrap(True)
            w.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.time = QLabel(objectName="avisoTitulo")
        self.more = QPushButton("Ver detalhes", objectName="ghost")
        self.more.setAutoDefault(False)
        self.more.clicked.connect(self._show_more)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        g.addWidget(self.icon, 0, 0)
        g.addWidget(self.title, 0, 1)
        g.addWidget(self.time, 0, 2)
        g.addWidget(self.more, 0, 3)
        g.addWidget(self.detail, 1, 1, 1, 3)
        g.addWidget(self.bar, 2, 0, 1, 4)
        self.kind, self._since, self._log = "", 0.0, ""
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._show_time)
        self.show_state("info", "")

    def text(self) -> str:
        return " ".join(t for t in (self.title.text(), self.detail.text()) if t)

    def show_state(self, kind: str, title: str, detail: str = "", log: str = "", done: int = 0, total: int = 0) -> None:
        """`kind`: info | work | ok | error. Com `total`, a barra mostra o quanto já foi; sem ele, só se mexe."""
        if kind == "work" and self.kind != "work":
            self._since = time.monotonic()
            self._tick.start(1000)
        elif kind != "work":
            self._tick.stop()
        if kind != self.kind:
            self.kind = kind
            self.setProperty("tipo", kind)
            for w in (self, self.title):  # o tema decide a cor pelo tipo
                w.style().unpolish(w)
                w.style().polish(w)
        self._log = log
        self.icon.setText(ICONS[kind])
        self.icon.setVisible(bool(ICONS[kind]))
        self.title.setText(title)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.more.setVisible(bool(log))
        self.bar.setVisible(kind == "work")
        self.bar.setRange(0, total)
        self.bar.setValue(done)
        self.time.setVisible(kind == "work")
        self._show_time()
        self.setVisible(bool(title))

    def _show_time(self) -> None:
        self.time.setText(clock(time.monotonic() - self._since))

    def _show_more(self) -> None:
        box = QMessageBox(QMessageBox.Critical, "Detalhes do erro", self.title.text(), QMessageBox.Close, self)
        copy = box.addButton("Copiar", QMessageBox.ActionRole)
        box.setInformativeText(self.detail.text())
        box.setDetailedText(self._log)
        box.exec()
        if box.clickedButton() is copy:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(f"{self.text()}\n\n{self._log}")
