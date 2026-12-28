"""Bảng và thanh màu Đầu – Giữa – Kết của từng ảnh trong công thức (beat của nhạc gốc).

Xanh lá = ĐẦU (giữ nguyên), đỏ = GIỮA (các vòng lặp đều), xanh dương = KẾT (giữ nguyên)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDoubleSpinBox, QHeaderView, QTableWidget, QTableWidgetItem, QWidget

from ..generate.compose import Part, Structure, clamp_structure

HEAD_COLOR = QColor(70, 190, 110)
MID_COLOR = QColor(220, 70, 70)
TAIL_COLOR = QColor(70, 120, 230)


class StructureBar(QWidget):
    """Thanh ngang: mỗi ảnh một khúc, tô màu ĐẦU / GIỮA / KẾT, vạch mỏng chia các vòng."""

    def __init__(self):
        super().__init__()
        self.structure: Structure | None = None
        self.setFixedHeight(46)

    def set_structure(self, st: Structure | None) -> None:
        self.structure = st
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(30, 31, 34))
        st = self.structure
        if not st or not st.parts:
            p.end()
            return
        a0, b0 = st.parts[0].a, st.parts[-1].b
        span = max(b0 - a0, 1e-6)
        w = self.width() - 12
        top, h = 6, self.height() - 22

        def x(beat: float) -> float:
            return 6 + (beat - a0) / span * w

        for i, part in enumerate(st.parts, 1):
            for lo, hi, color in ((part.a, part.head_end, HEAD_COLOR), (part.head_end, part.tail_start, MID_COLOR),
                                  (part.tail_start, part.b, TAIL_COLOR)):
                if hi - lo > 1e-6:
                    p.fillRect(QRectF(x(lo), top, x(hi) - x(lo), h), color.darker(140))
            if part.cycle and part.unit > 0:
                p.setPen(QPen(QColor(255, 255, 255, 120), 1))
                k = part.head_end + part.unit
                while k < part.tail_start - 1e-6:
                    p.drawLine(QPointF(x(k), top + 3), QPointF(x(k), top + h - 3))
                    k += part.unit
            p.setPen(QPen(QColor(255, 255, 255), 2))
            p.drawLine(QPointF(x(part.a), top - 3), QPointF(x(part.a), top + h + 3))
            p.setPen(QColor(230, 230, 230))
            p.drawText(QPointF(x(part.a) + 4, top + h - 6), f"Ảnh {i}")
            p.setPen(QColor(160, 160, 160))
            p.drawText(QPointF(x(part.a) + 2, self.height() - 3), f"{part.a:g}")
        p.drawText(QPointF(x(b0) - 24, self.height() - 3), f"{b0:g}")
        p.end()


class StructureTable(QTableWidget):
    """Mỗi ảnh một dòng; sửa được chỗ hết ĐẦU, chỗ bắt đầu KẾT và độ dài một vòng."""
    changed = Signal()

    HEADERS = ["Ảnh", "Từ beat", "Hết đầu", "Kết từ", "Tới beat", "1 vòng (beat)", "Đoạn giữa"]

    def __init__(self):
        super().__init__(0, len(self.HEADERS))
        self.setHorizontalHeaderLabels(self.HEADERS)
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self._parts: list[Part] = []
        self._loading = False

    def _spin(self, value: float, lo: float, hi: float) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(2)
        s.setSingleStep(1.0)
        s.setValue(value)
        s.valueChanged.connect(self._edited)
        return s

    def set_structure(self, st: Structure) -> None:
        self._loading = True
        for r in range(self.rowCount()):           # ô cũ: ẩn ngay, không chờ Qt xóa sau
            for c in range(self.columnCount()):
                w = self.cellWidget(r, c)
                if w is not None:
                    self.removeCellWidget(r, c)
                    w.hide()
                    w.deleteLater()
        self._parts = [Part(**vars(p)) for p in st.parts]
        self.setRowCount(len(self._parts))
        for r, p in enumerate(self._parts):
            for c, text in ((0, f"Ảnh {r + 1}"), (1, f"{p.a:g}"), (4, f"{p.b:g}")):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                self.setItem(r, c, item)
            self.setCellWidget(r, 2, self._spin(p.head_end, p.a, p.b))
            self.setCellWidget(r, 3, self._spin(p.tail_start, p.a, p.b))
            unit = self._spin(p.unit, 0.25, 64)
            self.setCellWidget(r, 5, unit)
        self._loading = False
        self._update_notes()
        self.resizeColumnsToContents()

    def structure(self) -> Structure:
        return Structure([Part(**vars(p)) for p in self._parts])

    def _edited(self, *_args) -> None:
        if self._loading:
            return
        for r, p in enumerate(self._parts):
            h = self.cellWidget(r, 2).value()
            t = self.cellWidget(r, 3).value()
            u = self.cellWidget(r, 5).value()
            if (h, t, u) != (p.head_end, p.tail_start, p.unit):
                p.head_end, p.tail_start, p.unit = h, max(t, h), u
                p.auto = False
                p.cycle = True
        self._parts = clamp_structure(Structure(self._parts), {}).parts
        self._update_notes()
        self.changed.emit()

    def _update_notes(self) -> None:
        for r, p in enumerate(self._parts):
            if p.mid <= 1e-6:
                text = "không có đoạn giữa (lặp nhịp ngay trước kết)"
            elif not p.cycle:
                text = f"{p.mid:g} beat, không có nhịp lặp: nhạc dài lặp cả đoạn, ngắn thì cắt cuối"
            else:
                n = p.mid / p.unit
                text = f"{p.mid:g} beat = {n:g} vòng × {p.unit:g} beat"
                if abs(n - round(n)) > 0.01:
                    text = "⚠ " + text + " (chưa tròn vòng)"
            if not p.auto:
                text += " · đã chỉnh tay"
            self.setItem(r, 6, QTableWidgetItem(text))
