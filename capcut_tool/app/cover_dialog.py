"""Trình thiết kế ảnh bìa: xem trước to, kéo chữ để đổi vị trí, chỉnh cỡ chữ, nhập mẫu từ project CapCut."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QPainter, QPen, QPixmap, QColor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
    QListWidget, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..capcut.drafts import list_drafts
from ..generate.cover import render_cover
from ..generate.cover_design import (
    ROLES, CoverTemplate, guess_roles, layer_text, read_draft_layers, save_template,
)
from .common import error

PREVIEW_W, PREVIEW_H = 405, 720


class CoverCanvas(QLabel):
    """Ảnh xem trước; bấm vào chữ để chọn, kéo để di chuyển."""
    picked = Signal(int)
    moved = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedSize(PREVIEW_W, PREVIEW_H)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background:#18191c;border:1px solid #3a3b3f;")
        self.template: CoverTemplate | None = None
        self.boxes: list = []
        self.selected = -1
        self._drag: QPointF | None = None
        self._size = (PREVIEW_W, PREVIEW_H)
        self._origin = QPointF(0, 0)

    def show_image(self, pix: QPixmap, boxes: list, size: tuple[int, int]) -> None:
        self.boxes, self._size = boxes, size
        self._origin = QPointF((PREVIEW_W - pix.width()) / 2, (PREVIEW_H - pix.height()) / 2)
        if 0 <= self.selected < len(boxes) and not boxes[self.selected].isNull():
            painter = QPainter(pix)
            painter.setPen(QPen(QColor(90, 160, 255), 2, Qt.DashLine))
            painter.drawRect(boxes[self.selected].adjusted(-4, -4, 4, 4))
            painter.end()
        self.setPixmap(pix)

    def _to_image(self, pos) -> QPointF:
        return QPointF(pos.x() - self._origin.x(), pos.y() - self._origin.y())

    def mousePressEvent(self, event) -> None:
        p = self._to_image(event.position())
        hit = -1
        for i in reversed(range(len(self.boxes))):     # lớp vẽ sau nằm trên
            if self.boxes[i].adjusted(-6, -6, 6, 6).contains(p):
                hit = i
                break
        self.selected = hit
        self._drag = p if hit >= 0 else None
        self.picked.emit(hit)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is None or self.template is None or self.selected < 0:
            return
        p = self._to_image(event.position())
        d = p - self._drag
        self._drag = p
        layer = self.template.layers[self.selected]
        w, h = self._size
        layer.cx = min(1.1, max(-0.1, layer.cx + d.x() / w))
        layer.cy = min(1.1, max(-0.1, layer.cy + d.y() / h))
        self.moved.emit()

    def mouseReleaseEvent(self, event) -> None:
        self._drag = None


class RolesDialog(QDialog):
    """Chọn lớp chữ nào là tiêu đề dòng 1/2, lớp nào giữ nguyên, lớp nào bỏ."""

    def __init__(self, layers, notes: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Chọn vai trò cho từng lớp chữ")
        self.resize(640, 380)
        self.layers = layers
        table = QTableWidget(len(layers), 3)
        table.setHorizontalHeaderLabels(["Chữ trong CapCut", "Cỡ (px ở khung 1080)", "Dùng làm"])
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 300)
        self.combos = []
        for i, l in enumerate(layers):
            table.setItem(i, 0, QTableWidgetItem(l.text.replace("\n", " / ")))
            table.setItem(i, 1, QTableWidgetItem(f"{l.size_rel * 1080:.0f}"))
            combo = QComboBox()
            for key, label in ROLES.items():
                combo.addItem(label, key)
            combo.setCurrentIndex(combo.findData(l.role))
            table.setCellWidget(i, 2, combo)
            self.combos.append(combo)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Tool đọc được các lớp chữ sau. Chọn 2 lớp làm tiêu đề (bạn sẽ thay chữ), "
                                "các lớp khác giữ nguyên như \"Creator: Quang Phuc\" hoặc bỏ."))
        layout.addWidget(table, 1)
        for n in notes:
            note = QLabel("⚠ " + n)
            note.setWordWrap(True)
            layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_layers(self):
        out = []
        for l, combo in zip(self.layers, self.combos):
            role = combo.currentData()
            if role != "skip":
                l.role = role
                out.append(l)
        return out


class CoverDesignDialog(QDialog):
    def __init__(self, template: CoverTemplate, background: str | None, texts: dict[str, str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Thiết kế ảnh bìa")
        self.template = deepcopy(template)
        self.background = background
        self.texts = texts

        self.canvas = CoverCanvas()
        self.canvas.template = self.template
        self.layer_list = QListWidget()
        self.size = QDoubleSpinBox()
        self.size.setRange(4, 600)
        self.size.setDecimals(0)
        self.size.setSuffix(" px")
        self.size.setToolTip("Cỡ chữ tính trên khung rộng 1080 px")
        self.rotation = QDoubleSpinBox()
        self.rotation.setRange(-180, 180)
        self.rotation.setDecimals(1)
        self.rotation.setSuffix("°")
        self.import_btn = QPushButton("Nhập mẫu từ project CapCut…")
        self.reset_btn = QPushButton("Về như mẫu")
        self.source = QLabel()
        self.source.setObjectName("muted")
        self.source.setWordWrap(True)

        side = QVBoxLayout()
        side.addWidget(self.source)
        side.addWidget(self.import_btn)
        side.addWidget(QLabel("Lớp chữ (bấm vào chữ trên ảnh hoặc chọn ở đây, kéo để di chuyển):"))
        side.addWidget(self.layer_list, 1)
        form = QFormLayout()
        form.addRow("Cỡ chữ:", self.size)
        form.addRow("Xoay:", self.rotation)
        side.addLayout(form)
        side.addWidget(self.reset_btn)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Lưu mẫu ảnh bìa")
        buttons.button(QDialogButtonBox.Cancel).setText("Huỷ")
        side.addWidget(buttons)

        layout = QHBoxLayout(self)
        layout.addWidget(self.canvas)
        holder = QWidget()
        holder.setLayout(side)
        holder.setMinimumWidth(320)
        layout.addWidget(holder, 1)

        self.canvas.picked.connect(self._pick)
        self.canvas.moved.connect(self._refresh)
        self.layer_list.currentRowChanged.connect(self._pick_from_list)
        self.size.valueChanged.connect(self._size_changed)
        self.rotation.valueChanged.connect(self._rotation_changed)
        self.import_btn.clicked.connect(self._import)
        self.reset_btn.clicked.connect(self._reset)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        self._fill_list()
        self._refresh()

    # ---------- danh sách lớp ----------
    def _fill_list(self) -> None:
        self.layer_list.blockSignals(True)
        self.layer_list.clear()
        for l in self.template.layers:
            label = ROLES.get(l.role, l.role)
            self.layer_list.addItem(f"{label}: {layer_text(l, self.texts)[:30]}")
        self.layer_list.blockSignals(False)
        self.source.setText(f"Mẫu: {self.template.name}")
        self._pick(-1)

    def _pick(self, index: int) -> None:
        self.canvas.selected = index
        self.layer_list.blockSignals(True)
        self.layer_list.setCurrentRow(index)
        self.layer_list.blockSignals(False)
        on = 0 <= index < len(self.template.layers)
        for w in (self.size, self.rotation):
            w.setEnabled(on)
            w.blockSignals(True)
        if on:
            layer = self.template.layers[index]
            self.size.setValue(layer.size_rel * 1080)
            self.rotation.setValue(layer.rotation)
        for w in (self.size, self.rotation):
            w.blockSignals(False)
        self._refresh()

    def _pick_from_list(self, row: int) -> None:
        self._pick(row)

    def _size_changed(self, value: float) -> None:
        i = self.canvas.selected
        if 0 <= i < len(self.template.layers):
            self.template.layers[i].size_rel = value / 1080
            self._refresh()

    def _rotation_changed(self, value: float) -> None:
        i = self.canvas.selected
        if 0 <= i < len(self.template.layers):
            self.template.layers[i].rotation = value
            self._refresh()

    # ---------- vẽ ----------
    def _refresh(self) -> None:
        size = (PREVIEW_W, PREVIEW_H)
        if not self.background:
            self.canvas.setText("Thêm ảnh/clip hoặc chọn ảnh bìa trước để xem trước")
            return
        try:
            image, boxes = render_cover(self.background, size, self.template, self.texts)
        except Exception as e:
            self.canvas.setText(f"Không vẽ được ảnh bìa: {e}")
            return
        self.canvas.show_image(QPixmap.fromImage(image), boxes, size)

    # ---------- nhập / lưu ----------
    def _import(self) -> None:
        try:
            drafts = list_drafts()
        except Exception as e:
            error(self, f"Không đọc được danh sách project CapCut: {e}")
            return
        names = [d.name for d in drafts]
        if not names:
            error(self, "Không có project CapCut nào.")
            return
        name, ok = QInputDialog.getItem(self, "Nhập mẫu ảnh bìa",
                                        "Chọn project CapCut bạn đã dựng mẫu ảnh bìa (các lớp chữ):", names, 0, False)
        if not ok:
            return
        draft = drafts[names.index(name)]
        try:
            layers, notes = read_draft_layers(draft.folder)
        except Exception as e:
            error(self, f"Không đọc được project {name}: {e}")
            return
        if not layers:
            error(self, f"Project {name} không có lớp chữ nào.")
            return
        guess_roles(layers)
        dlg = RolesDialog(layers, notes, self)
        if not dlg.exec():
            return
        chosen = dlg.result_layers()
        if not chosen:
            return
        self.template = CoverTemplate(f"Từ project {name}", chosen, deepcopy(chosen), str(draft.folder))
        self.canvas.template = self.template
        self._fill_list()
        self._refresh()

    def _reset(self) -> None:
        self.template.reset()
        self.canvas.template = self.template
        self._fill_list()

    def _save(self) -> None:
        try:
            save_template(self.template)
        except OSError as e:
            QMessageBox.warning(self, "Không lưu được", str(e))
            return
        self.accept()

    def result_template(self) -> CoverTemplate:
        return self.template
