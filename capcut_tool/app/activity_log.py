"""Khung nhật ký hoạt động dùng chung cho các tab: hiện giờ + biểu tượng + việc đang làm, ghi ra file.

Gọi được từ luồng nền (dò beat, điều khiển CapCut…): dòng nhật ký đi qua tín hiệu Qt về giao diện.
File nhật ký: data/logs/<ngày>.log — mỗi dòng có tên tab để xem lại sau.
"""
from __future__ import annotations

import threading
from datetime import datetime

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from .common import DATA_DIR

LOG_DIR = DATA_DIR / "logs"
ICONS = {"start": "▶", "ok": "✓", "warn": "⚠", "fail": "✗", "info": "·", "step": "…"}
_file_lock = threading.Lock()


def write_log_file(source: str, line: str) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with _file_lock, open(LOG_DIR / f"{datetime.now():%Y-%m-%d}.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%H:%M:%S} [{source}] {line}\n")
    except OSError:
        pass  # không ghi được file thì vẫn hiện trên giao diện


class _Bridge(QObject):
    line = Signal(str, str)     # kind, text
    status = Signal(str)


class LogPanel(QGroupBox):
    """Nhật ký của một tab. Dùng: log.start(...), log.step(...), log.ok(...), log.warn(...), log.fail(...)."""

    def __init__(self, source: str, title: str = "Nhật ký hoạt động"):
        super().__init__(title)
        self.source = source
        self.view = QPlainTextEdit(readOnly=True)
        self.view.setMaximumBlockCount(3000)
        self.status_label = QLabel("Sẵn sàng.")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        clear = QPushButton("Xóa nhật ký")
        clear.setFlat(True)
        clear.setToolTip(f"Chỉ xóa trên màn hình; file vẫn lưu ở {LOG_DIR}")
        clear.clicked.connect(self.view.clear)
        top = QHBoxLayout()
        top.addWidget(self.status_label, 1)
        top.addWidget(clear)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.view, 1)
        self._bridge = _Bridge()
        self._bridge.line.connect(self._append)
        self._bridge.status.connect(self.status_label.setText)

    # ---- gọi được từ mọi luồng
    def write(self, text: str, kind: str = "info") -> None:
        for i, part in enumerate(str(text).splitlines() or [""]):
            write_log_file(self.source, f"{ICONS.get(kind, '·') if i == 0 else ' '} {part}")
            self._bridge.line.emit(kind if i == 0 else "cont", part)

    def start(self, text: str) -> None:
        self.write(text, "start")
        self.set_status(f"Đang làm: {text}")

    def step(self, text: str) -> None:
        self.write(text, "step")
        self.set_status(f"Đang làm: {text}")

    def ok(self, text: str) -> None:
        self.write(text, "ok")
        self.set_status(f"✓ {text}")

    def warn(self, text: str) -> None:
        self.write(text, "warn")

    def fail(self, text: str) -> None:
        self.write(text, "fail")
        self.set_status(f"✗ {text}")

    def info(self, text: str) -> None:
        self.write(text, "info")

    def set_status(self, text: str) -> None:
        self._bridge.status.emit(text.splitlines()[0] if text else "")

    def auto(self, text: str) -> None:
        """Dòng nhật ký có sẵn biểu tượng (✓/⚠/✗ ở đầu) thì giữ nguyên, không thêm."""
        stripped = str(text).lstrip()
        for kind, icon in ICONS.items():
            if stripped.startswith(icon):
                self.write(stripped[len(icon):].lstrip(), kind)
                if kind in ("ok", "fail"):
                    self.set_status(stripped.splitlines()[0])
                return
        self.write(text, "info")

    # ---- giao diện
    def _append(self, kind: str, text: str) -> None:
        if kind == "cont":
            self.view.appendPlainText(f"                {text}")
            return
        self.view.appendPlainText(f"{datetime.now():%H:%M:%S}  {ICONS.get(kind, '·')} {text}")
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())
