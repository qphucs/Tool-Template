"""Tab Đăng: hồ sơ các mẫu đã tạo, sửa tiêu đề/hashtag và đăng tự động lên CapCut."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

import cv2
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QRadioButton, QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..caption.writer import TemplateInfo, write_caption
from ..generate.build import OUTPUTS_DIR
from ..publish.auto import NAME_LIMIT, Publisher, PublishJob, short_name
from .common import DATA_DIR, Settings, error, open_capcut, run_in_background

PENDING, POSTED = "chờ đăng", "đã đăng"
SHOTS_DIR = DATA_DIR / "publish_logs"


def _pixmap(image, width: int) -> QPixmap:
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    q = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(q).scaledToWidth(width, Qt.SmoothTransformation)


class ConfirmPostDialog(QDialog):
    """Hỏi lần cuối trước khi bấm Post: cho xem hộp điền tên và các đoạn đã khóa."""

    def __init__(self, parent, draft: str, name: str, form, timeline):
        super().__init__(parent)
        self.setWindowTitle("Xác nhận đăng mẫu")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Tool đã điền xong màn hình đăng của <b>{draft}</b>.<br>"
                             f"Tên mẫu: <b>{name}</b>. Kiểm tra trên CapCut nếu cần, rồi chọn:"))
        row = QHBoxLayout()
        form_label = QLabel()
        form_label.setPixmap(_pixmap(form, 300))
        row.addWidget(form_label)
        if timeline is not None:
            h, w = timeline.shape[:2]
            tl = QLabel()
            tl.setPixmap(_pixmap(timeline[int(h * 0.64): int(h * 0.77), : int(w * 0.78)], 640))
            box = QVBoxLayout()
            box.addWidget(QLabel("Đoạn cho thay (ổ mở) / đã khóa (mờ, ổ đóng):"))
            box.addWidget(tl)
            box.addStretch()
            row.addLayout(box)
        lay.addLayout(row)
        buttons = QDialogButtonBox()
        post = buttons.addButton("Đăng ngay (bấm Post)", QDialogButtonBox.AcceptRole)
        post.setObjectName("primary")
        buttons.addButton("Chưa, để mình xem/sửa trên CapCut", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)


class _Bridge(QObject):
    """Cầu nối luồng nền (điều khiển CapCut) với giao diện."""
    log = Signal(str)
    ask = Signal(object, object, str)


class PublishTab(QWidget):
    def __init__(self):
        super().__init__()
        self.records: list[tuple[Path, dict]] = []
        self.current: tuple[Path, dict] | None = None

        self.show_posted = QCheckBox("Hiện cả mẫu đã đăng")
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Project", "Tạo lúc", "Trạng thái"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)

        left = QVBoxLayout()
        row = QHBoxLayout()
        row.addWidget(QLabel("<b>Mẫu đã tạo</b>"))
        row.addStretch()
        row.addWidget(self.show_posted)
        left.addLayout(row)
        left.addWidget(self.table, 1)

        self.info = QLabel(wordWrap=True)
        self.title = QLineEdit()
        self.description = QPlainTextEdit()
        self.description.setMaximumHeight(90)
        self.hashtags = QLineEdit()
        self.source = QLabel()
        self.source.setObjectName("muted")
        copy_title = QPushButton("Sao chép tiêu đề")
        copy_desc = QPushButton("Sao chép mô tả + hashtag")
        self.rewrite_btn = QPushButton("Nhờ AI viết lại")
        save_btn = QPushButton("Lưu")
        open_btn = QPushButton("Mở CapCut")
        self.posted_btn = QPushButton("Đánh dấu đã đăng")


        form = QFormLayout()
        form.addRow("Tiêu đề:", self.title)
        form.addRow("Mô tả:", self.description)
        form.addRow("Hashtag:", self.hashtags)
        form.addRow("", self.source)

        copy_row = QHBoxLayout()
        for b in (copy_title, copy_desc, self.rewrite_btn, save_btn):
            copy_row.addWidget(b)
        copy_row.addStretch()
        action_row = QHBoxLayout()
        action_row.addStretch()
        action_row.addWidget(open_btn)
        action_row.addWidget(self.posted_btn)

        self.settings = Settings()
        setup = QGroupBox("Cài đặt đăng tự động")
        self.lock_main_only = QRadioButton("Chỉ cho thay 2 ảnh chính (track chính), khóa hết lớp phủ")
        self.lock_keep = QRadioButton("Giữ nguyên lựa chọn đoạn thay của CapCut")
        group = QButtonGroup(self)
        group.addButton(self.lock_main_only)
        group.addButton(self.lock_keep)
        (self.lock_keep if self.settings.get("publish_lock", "main") == "keep" else self.lock_main_only).setChecked(True)
        self.lock_main_only.toggled.connect(
            lambda on: self.settings.set("publish_lock", "main" if on else "keep"))
        self.post_name = QLineEdit()
        self.post_name.setMaxLength(NAME_LIMIT)
        self.post_name.setPlaceholderText(f"tối đa {NAME_LIMIT} ký tự, lấy từ tiêu đề")
        setup_form = QFormLayout(setup)
        setup_form.addRow(self.lock_main_only)
        setup_form.addRow(self.lock_keep)
        setup_form.addRow("Tên mẫu trên CapCut:", self.post_name)
        steps = QLabel("Cách dùng: mở project này trong CapCut (màn hình chỉnh sửa), rồi bấm \"Đăng tự động\". "
                       "Tool bấm Post, khóa lớp phủ, điền tên + mô tả + hashtag, rồi <b>hỏi bạn trước khi bấm Post</b>. "
                       "Trong lúc chạy đừng động vào chuột.")
        steps.setWordWrap(True)
        steps.setObjectName("muted")
        setup_form.addRow(steps)

        self.auto_btn = QPushButton("Đăng tự động")
        self.auto_btn.setObjectName("primary")
        self.stop_btn = QPushButton("Dừng")
        self.stop_btn.setEnabled(False)
        self.log_box = QPlainTextEdit(readOnly=True)
        self.log_box.setMaximumHeight(140)
        self._stop = threading.Event()
        self._answer = threading.Event()
        self._approved = False
        self.bridge = _Bridge()
        self.bridge.log.connect(self._log)
        self.bridge.ask.connect(self._ask)

        right = QVBoxLayout()
        right.addWidget(self.info)
        right.addLayout(form)
        right.addLayout(copy_row)
        right.addWidget(setup)
        right.addWidget(self.log_box, 1)
        action_row.addWidget(self.stop_btn)
        action_row.addWidget(self.auto_btn)
        right.addLayout(action_row)

        splitter = QSplitter()
        for layout in (left, right):
            w = QWidget()
            w.setLayout(layout)
            splitter.addWidget(w)
        splitter.setSizes([480, 620])
        QVBoxLayout(self).addWidget(splitter)

        self.show_posted.toggled.connect(self.reload)
        self.table.currentCellChanged.connect(lambda r, *_: self._show(r))
        copy_title.clicked.connect(lambda: self._copy(self.title.text()))
        copy_desc.clicked.connect(lambda: self._copy(f"{self.description.toPlainText().strip()}\n{self.hashtags.text().strip()}"))
        save_btn.clicked.connect(self._save)
        self.rewrite_btn.clicked.connect(self._rewrite)
        open_btn.clicked.connect(lambda: open_capcut(self))
        self.posted_btn.clicked.connect(self._toggle_posted)
        self.auto_btn.clicked.connect(self._auto_post)
        self.stop_btn.clicked.connect(self._stop.set)
        self.title.textEdited.connect(lambda t: self.post_name.setText(short_name(t)))
        self.reload()

    def reload(self) -> None:
        records = []
        if OUTPUTS_DIR.exists():
            for p in OUTPUTS_DIR.glob("*.json"):
                try:
                    records.append((p, json.loads(p.read_text(encoding="utf-8"))))
                except (OSError, ValueError):
                    continue
        if not self.show_posted.isChecked():
            records = [r for r in records if r[1].get("status") != POSTED]
        self.records = sorted(records, key=lambda r: r[1].get("created", ""), reverse=True)
        self.table.setRowCount(len(self.records))
        for i, (_, rec) in enumerate(self.records):
            self.table.setItem(i, 0, QTableWidgetItem(rec["draft_name"]))
            created = rec.get("created", "")
            self.table.setItem(i, 1, QTableWidgetItem(f"{created[8:10]}/{created[5:7]} {created[11:16]}" if created else ""))
            status = QTableWidgetItem(rec.get("status", PENDING))
            status.setForeground(Qt.darkGreen if rec.get("status") == POSTED else Qt.darkYellow)
            self.table.setItem(i, 2, status)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        if self.records:
            self.table.selectRow(0)
            self._show(0)
        else:
            self.current = None
            self.info.setText("Chưa có mẫu nào. Hãy tạo mẫu ở tab Tạo mẫu.")
            for w in (self.title, self.hashtags):
                w.clear()
            self.description.clear()

    def _show(self, row: int) -> None:
        if row < 0 or row >= len(self.records):
            return
        self.current = self.records[row]
        rec = self.current[1]
        materials = ", ".join(Path(m).name for m in rec.get("materials", []))
        self.info.setText(
            f"<b>{rec['draft_name']}</b><br>Công thức {rec['formula']} · nhạc {Path(rec['music']).name} · "
            f"dài {rec['duration_s']:.1f}s<br>Ô thay: {materials or 'giữ nguyên'}")
        c = rec["caption"]
        self.title.setText(c["title"])
        self.description.setPlainText(c["description"])
        self.hashtags.setText(" ".join(c["hashtags"]))
        self.post_name.setText(rec.get("post_name") or short_name(c["title"]))
        self.source.setText(f"Nguồn: {c['source']}" + (f" ({c['note']})" if c.get("note") else ""))
        self.posted_btn.setText("Đánh dấu chờ đăng" if rec.get("status") == POSTED else "Đánh dấu đã đăng")

    def _copy(self, text: str) -> None:
        QGuiApplication.clipboard().setText(text)

    def _write_record(self) -> None:
        path, rec = self.current
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")

    def _save(self) -> None:
        if self.current is None:
            return
        c = self.current[1]["caption"]
        c["title"] = self.title.text().strip()
        c["description"] = self.description.toPlainText().strip()
        c["hashtags"] = [t if t.startswith("#") else f"#{t}" for t in self.hashtags.text().split()]
        c["source"], c["note"] = "bạn sửa tay", ""
        self.current[1]["post_name"] = self.post_name.text().strip()
        self._write_record()
        self._show(self.table.currentRow())

    def _toggle_posted(self) -> None:
        if self.current is None:
            return
        rec = self.current[1]
        rec["status"] = PENDING if rec.get("status") == POSTED else POSTED
        self._write_record()
        self.reload()

    def _rewrite(self) -> None:
        if self.current is None:
            return
        rec = self.current[1]
        if "template_info" not in rec:
            error(self, "Mẫu này được tạo trước khi app có tính năng viết lại, hãy sửa tay.")
            return
        info = TemplateInfo(**rec["template_info"])
        self.rewrite_btn.setEnabled(False)
        self.rewrite_btn.setText("Đang viết…")
        target = self.current

        def done(caption):
            self.rewrite_btn.setEnabled(True)
            self.rewrite_btn.setText("Nhờ AI viết lại")
            target[1]["caption"] = caption.to_dict()
            self.current = target
            self._write_record()
            self._show(self.table.currentRow())

        def failed(message):
            self.rewrite_btn.setEnabled(True)
            self.rewrite_btn.setText("Nhờ AI viết lại")
            error(self, message)

        run_in_background(lambda: write_caption(info), done, failed)

    # ------------------------------------------------------------ đăng tự động
    def _log(self, text: str) -> None:
        self.log_box.appendPlainText(text)

    def _ask(self, form, timeline, name: str) -> None:
        dialog = ConfirmPostDialog(self, self.current[1]["draft_name"] if self.current else "", name, form, timeline)
        self._approved = dialog.exec() == QDialog.Accepted
        self._answer.set()

    def _confirm(self, form, timeline, name: str) -> bool:
        """Gọi từ luồng nền: hiện hộp xác nhận ở giao diện và chờ bạn chọn."""
        self._answer.clear()
        self.bridge.ask.emit(form, timeline, name)
        while not self._answer.wait(0.3):
            if self._stop.is_set():
                return False
        return self._approved

    def _auto_post(self) -> None:
        if self.current is None:
            return
        self._save()
        path, rec = self.current
        folder = Path(rec.get("draft_folder", ""))
        if not (folder / "draft_content.json").exists():
            error(self, f"Không thấy project {rec['draft_name']} trong CapCut.")
            return
        c = rec["caption"]
        name = self.post_name.text().strip() or short_name(c["title"])
        tags = " ".join(c["hashtags"])
        description = f"{c['description'].strip()} {tags}".strip()
        self._stop.clear()
        self.log_box.clear()
        self._log(f"Bắt đầu đăng {rec['draft_name']}")
        job = PublishJob(
            draft_folder=folder, name=name, description=description,
            lock_overlays=self.lock_main_only.isChecked(),
            log=self.bridge.log.emit, confirm=self._confirm, stop_requested=self._stop.is_set,
            shots_dir=SHOTS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{folder.name}"[:120],
        )
        self.auto_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        window = self.window()
        window.showMinimized()   # để tool không che CapCut

        def finish():
            self.auto_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            window.showNormal()
            window.activateWindow()

        def done(posted: bool):
            finish()
            if posted:
                rec["status"] = POSTED
                rec["posted"] = datetime.now().isoformat(timespec="seconds")
                path.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
                self._log("✓ Đã đăng xong, đánh dấu \"đã đăng\".")
                self.reload()

        def failed(message: str):
            finish()
            self._log(f"✗ {message}")
            if job.shots_dir and job.shots:
                self._log(f"Ảnh chụp từng bước: {job.shots_dir}")
            error(self, message)

        run_in_background(lambda: Publisher(job).run(), done, failed)
