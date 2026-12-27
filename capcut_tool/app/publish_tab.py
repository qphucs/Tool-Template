"""Tab Đăng: danh sách mẫu đã tạo, trạng thái từng mẫu, đẩy lên Space và đăng tự động lên CapCut."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

import cv2
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..caption.writer import TemplateInfo, write_caption
from ..generate.build import OUTPUTS_DIR
from ..generate.cover_design import COVERS_DIR
from ..publish.auto import NAME_LIMIT, Publisher, PublishJob, short_name, timeline_segments
from ..publish.space import SpaceJob, SpaceUploader, cloud_info
from .activity_log import LogPanel
from .common import DATA_DIR, Settings, error, run_in_background

PENDING, POSTED, FAILED = "chờ đăng", "đã đăng", "lỗi"
SHOTS_DIR = DATA_DIR / "publish_logs"
GREEN, YELLOW, RED, BLUE, GRAY = "#4cc38a", "#e5b842", "#ef6b6b", "#4fb8e8", "#8a8d93"


def _pixmap(image, width: int) -> QPixmap:
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    q = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(q).scaledToWidth(width, Qt.SmoothTransformation)


def _when(value: str | datetime | None) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    return f"{value:%d/%m %H:%M}"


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
    """Cầu nối luồng nền (điều khiển CapCut) với hộp xác nhận trên giao diện."""
    ask = Signal(object, object, str)


class PublishTab(QWidget):
    def __init__(self):
        super().__init__()
        self.records: list[tuple[Path, dict]] = []
        self.current: tuple[Path, dict] | None = None
        self.busy: str | None = None          # tên project đang chạy (đẩy Space / đăng)
        self.busy_kind = ""
        self.settings = Settings()

        # ---------- bên trái: danh sách mẫu ----------
        self.show_posted = QCheckBox("Hiện cả mẫu đã đăng")
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Project", "Tạo lúc", "Space", "Đăng"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.summary = QLabel()
        self.summary.setObjectName("muted")

        left = QVBoxLayout()
        row = QHBoxLayout()
        row.addWidget(QLabel("<b>Mẫu đã tạo</b>"))
        row.addStretch()
        row.addWidget(self.show_posted)
        left.addLayout(row)
        left.addWidget(self.table, 1)
        left.addWidget(self.summary)

        # ---------- bên phải: thông tin mẫu ----------
        self.cover = QLabel()
        self.cover.setFixedSize(96, 128)
        self.cover.setAlignment(Qt.AlignCenter)
        self.cover.setStyleSheet("border: 1px solid #3a3b3f; border-radius: 4px;")
        self.info = QLabel(wordWrap=True)
        self.info.setTextFormat(Qt.RichText)
        self.info.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        info_box = QGroupBox("Mẫu đang chọn")
        info_row = QHBoxLayout(info_box)
        info_row.addWidget(self.cover, 0, Qt.AlignTop)
        info_row.addWidget(self.info, 1)

        self.title = QLineEdit()
        self.description = QPlainTextEdit()
        self.description.setMaximumHeight(80)
        self.hashtags = QLineEdit()
        self.source = QLabel()
        self.source.setObjectName("muted")
        self.rewrite_btn = QPushButton("Nhờ AI viết lại")
        self.saved_note = QLabel()
        self.saved_note.setObjectName("muted")
        desc_row = QHBoxLayout()
        desc_row.addWidget(self.description, 1)
        desc_col = QVBoxLayout()
        desc_col.addWidget(self.rewrite_btn)
        desc_col.addStretch()
        desc_row.addLayout(desc_col)
        form = QFormLayout()
        form.addRow("Tiêu đề:", self.title)
        form.addRow("Mô tả:", desc_row)
        form.addRow("Hashtag:", self.hashtags)
        self.post_name = QLineEdit()
        self.post_name.setMaxLength(NAME_LIMIT)
        self.post_name.setPlaceholderText(f"tối đa {NAME_LIMIT} ký tự, lấy từ tiêu đề")
        form.addRow("Tên trên CapCut:", self.post_name)
        note_row = QHBoxLayout()
        note_row.addWidget(self.source, 1)
        note_row.addWidget(self.saved_note)
        form.addRow("", note_row)

        setup = QGroupBox("Cài đặt đăng tự động")
        self.lock_main_only = QRadioButton("Chỉ cho thay 2 ảnh chính (track chính), khóa hết lớp phủ")
        self.lock_keep = QRadioButton("Giữ nguyên lựa chọn đoạn thay của CapCut")
        group = QButtonGroup(self)
        group.addButton(self.lock_main_only)
        group.addButton(self.lock_keep)
        (self.lock_keep if self.settings.get("publish_lock", "main") == "keep" else self.lock_main_only).setChecked(True)
        self.lock_main_only.toggled.connect(self._lock_changed)
        steps = QLabel("<b>Đẩy lên Space</b>: tool tự về màn hình chính CapCut, chọn đúng project và tải lên Space.<br>"
                       "<b>Đăng Mẫu</b>: mở project trong CapCut (tool tự mở CapCut và chờ bạn mở project), tool khóa "
                       "lớp phủ, điền tên + mô tả + hashtag rồi <b>hỏi bạn trước khi bấm Post</b>.<br>"
                       "Khi tool đang điều khiển CapCut, đừng động vào chuột; muốn dừng bấm <b>Dừng</b>.")
        steps.setWordWrap(True)
        steps.setObjectName("muted")
        setup_lay = QVBoxLayout(setup)
        setup_lay.addWidget(self.lock_main_only)
        setup_lay.addWidget(self.lock_keep)
        setup_lay.addWidget(steps)

        self.log = LogPanel("Đăng")
        self.space_btn = QPushButton("Đẩy lên Space")
        self.stop_btn = QPushButton("Dừng")
        self.stop_btn.setEnabled(False)
        self.post_btn = QPushButton("Đăng Mẫu")
        self.post_btn.setObjectName("primary")
        for b in (self.space_btn, self.stop_btn, self.post_btn):
            b.setMinimumHeight(34)
        action_row = QHBoxLayout()
        action_row.addStretch()
        action_row.addWidget(self.space_btn)
        action_row.addWidget(self.stop_btn)
        action_row.addWidget(self.post_btn)

        right = QVBoxLayout()
        right.addWidget(info_box)
        right.addLayout(form)
        right.addWidget(setup)
        right.addWidget(self.log, 1)
        right.addLayout(action_row)

        splitter = QSplitter()
        for layout in (left, right):
            w = QWidget()
            w.setLayout(layout)
            splitter.addWidget(w)
        splitter.setSizes([460, 680])
        QVBoxLayout(self).addWidget(splitter)

        # ---------- trạng thái chạy nền ----------
        self._stop = threading.Event()
        self._answer = threading.Event()
        self._approved = False
        self.bridge = _Bridge()
        self.bridge.ask.connect(self._ask)
        self._save_timer = QTimer(self, singleShot=True, interval=700)
        self._save_timer.timeout.connect(self._save)
        self._loading = False

        self.show_posted.toggled.connect(lambda _on: self.reload())
        self.table.currentCellChanged.connect(lambda r, *_: self._show(r))
        self.rewrite_btn.clicked.connect(self._rewrite)
        self.space_btn.clicked.connect(self._push_space)
        self.post_btn.clicked.connect(self._auto_post)
        self.stop_btn.clicked.connect(self._request_stop)
        self.title.textEdited.connect(self._title_edited)
        for signal in (self.title.textEdited, self.hashtags.textEdited, self.post_name.textEdited,
                       self.description.textChanged):
            signal.connect(self._schedule_save)
        self.reload()

    # ------------------------------------------------------------ danh sách + trạng thái
    def reload(self, keep: str | None = None) -> None:
        keep = keep or (self.current[1].get("draft_name") if self.current else None)
        records = []
        if OUTPUTS_DIR.exists():
            for p in OUTPUTS_DIR.glob("*.json"):
                try:
                    records.append((p, json.loads(p.read_text(encoding="utf-8"))))
                except (OSError, ValueError):
                    continue
        total = len(records)
        posted = sum(r[1].get("status") == POSTED for r in records)
        on_space = sum(bool(self._space(r[1])) for r in records)
        if not self.show_posted.isChecked():
            records = [r for r in records if r[1].get("status") != POSTED]
        self.records = sorted(records, key=lambda r: r[1].get("created", ""), reverse=True)
        self.summary.setText(f"{total} mẫu · {on_space} đã lên Space · {posted} đã đăng · "
                             f"{total - posted} chờ đăng")
        self.table.setRowCount(len(self.records))
        select = 0
        for i, (_, rec) in enumerate(self.records):
            self._fill_row(i, rec)
            if rec.get("draft_name") == keep:
                select = i
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        if self.records:
            self.table.selectRow(select)
            self._show(select)
        else:
            self.current = None
            self._loading = True
            self.info.setText("Chưa có mẫu nào. Hãy tạo mẫu ở tab Tạo mẫu.")
            self.cover.clear()
            for w in (self.title, self.hashtags, self.post_name):
                w.clear()
            self.description.clear()
            self._loading = False
        self._update_buttons()

    def _space(self, rec: dict) -> dict:
        folder = rec.get("draft_folder")
        info = cloud_info(Path(folder)) if folder else {}
        if not info and rec.get("space_at"):
            info = {"completed": datetime.fromisoformat(rec["space_at"])}
        return info

    def _space_state(self, rec: dict) -> tuple[str, str]:
        if self.busy == rec.get("draft_name") and self.busy_kind == "space":
            return "⏳ đang tải lên", BLUE
        if rec.get("space_error") and not self._space(rec):
            return "✗ lỗi", RED
        info = self._space(rec)
        if info:
            return f"✓ {_when(info['completed'])}", GREEN
        return "— chưa", GRAY

    def _post_state(self, rec: dict) -> tuple[str, str]:
        if self.busy == rec.get("draft_name") and self.busy_kind == "post":
            return "⏳ đang đăng", BLUE
        status = rec.get("status", PENDING)
        if status == POSTED:
            return f"✓ đã đăng {_when(rec.get('posted'))}".strip(), GREEN
        if status == FAILED:
            return "✗ lỗi", RED
        return "○ chờ đăng", YELLOW

    def _fill_row(self, i: int, rec: dict) -> None:
        self.table.setItem(i, 0, QTableWidgetItem(rec["draft_name"]))
        self.table.setItem(i, 1, QTableWidgetItem(_when(rec.get("created"))))
        for col, (text, color) in ((2, self._space_state(rec)), (3, self._post_state(rec))):
            item = QTableWidgetItem(text)
            item.setForeground(QColor(color))
            self.table.setItem(i, col, item)

    def _refresh_row(self, name: str) -> None:
        for i, (_, rec) in enumerate(self.records):
            if rec.get("draft_name") == name:
                self._fill_row(i, rec)
        if self.current and self.current[1].get("draft_name") == name:
            self._show_info(self.current[1])

    def _show(self, row: int) -> None:
        if row < 0 or row >= len(self.records):
            return
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save()
        self.current = self.records[row]
        rec = self.current[1]
        c = rec["caption"]
        self._loading = True
        self.title.setText(c["title"])
        self.description.setPlainText(c["description"])
        self.hashtags.setText(" ".join(c["hashtags"]))
        self.post_name.setText(rec.get("post_name") or short_name(c["title"]))
        self._loading = False
        self.source.setText(f"Nguồn tiêu đề: {c['source']}" + (f" ({c['note']})" if c.get("note") else ""))
        self.saved_note.setText("")
        self._show_info(rec)
        self._update_buttons()

    def _show_info(self, rec: dict) -> None:
        folder = Path(rec.get("draft_folder", ""))
        exists = (folder / "draft_content.json").exists()
        png = COVERS_DIR / f"{folder.name}.png"
        cover = png if png.exists() else folder / "draft_cover.jpg"
        pix = QPixmap(str(cover)) if cover.exists() else QPixmap()
        if pix.isNull():
            self.cover.setText("chưa có\nảnh bìa")
        else:
            self.cover.setPixmap(pix.scaled(self.cover.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        overlays = "?"
        if exists:
            try:
                segments, _, _ = timeline_segments(folder)
                main = sum(s.main for s in segments)
                overlays = f"{len(segments) - main} lớp phủ sẽ khóa, {main} ảnh chính cho thay"
            except Exception:
                overlays = "không đọc được timeline"
        space_text, space_color = self._space_state(rec)
        post_text, post_color = self._post_state(rec)
        music = Path(rec["music"]).name if rec.get("music") else "nhạc của khung"
        lines = [
            f"<b style='font-size:14px'>{rec['draft_name']}</b>",
            f"Tạo lúc {_when(rec.get('created'))} · khung {rec.get('formula', '?')} · {music} · "
            f"dài {rec.get('duration_s', 0):.1f}s",
            f"Tên đăng trên CapCut: <b>{rec.get('post_name') or short_name(rec['caption']['title'])}</b>"
            f" (≤{NAME_LIMIT} ký tự)",
            f"Đoạn thay: {overlays}",
            f"Space: <span style='color:{space_color}'>{space_text}</span> &nbsp;·&nbsp; "
            f"Đăng: <span style='color:{post_color}'>{post_text}</span>",
        ]
        if not exists:
            lines.append(f"<span style='color:{RED}'>⚠ Không còn project này trong CapCut.</span>")
        err = rec.get("last_error")
        if err:
            lines.append(f"<span style='color:{RED}'>Lỗi lần trước: {err}</span>")
        self.info.setText("<br>".join(lines))

    def _update_buttons(self) -> None:
        idle = self.busy is None
        has = self.current is not None
        self.space_btn.setEnabled(idle and has)
        self.post_btn.setEnabled(idle and has)
        self.rewrite_btn.setEnabled(idle and has)
        self.stop_btn.setEnabled(not idle)
        self.space_btn.setText("Đang đẩy lên Space…" if self.busy_kind == "space" and not idle else "Đẩy lên Space")
        self.post_btn.setText("Đang đăng…" if self.busy_kind == "post" and not idle else "Đăng Mẫu")

    # ------------------------------------------------------------ tự lưu
    def _title_edited(self, text: str) -> None:
        self.post_name.setText(short_name(text))

    def _schedule_save(self, *_args) -> None:
        if not self._loading and self.current is not None:
            self.saved_note.setText("đang sửa…")
            self._save_timer.start()

    def _write_record(self, target: tuple[Path, dict] | None = None) -> None:
        path, rec = target or self.current
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")

    def _save(self) -> None:
        if self.current is None:
            return
        rec = self.current[1]
        c = rec["caption"]
        new = {
            "title": self.title.text().strip(),
            "description": self.description.toPlainText().strip(),
            "hashtags": [t if t.startswith("#") else f"#{t}" for t in self.hashtags.text().split()],
        }
        changed = any(c.get(k) != v for k, v in new.items())
        post_name = self.post_name.text().strip()
        if not changed and rec.get("post_name", "") == post_name:
            self.saved_note.setText("")
            return
        if changed:
            c.update(new)
            c["source"], c["note"] = "bạn sửa tay", ""
        rec["post_name"] = post_name
        self._write_record()
        self.saved_note.setText(f"✓ đã tự lưu {datetime.now():%H:%M:%S}")
        self._show_info(rec)

    def _lock_changed(self, on: bool) -> None:
        self.settings.set("publish_lock", "main" if on else "keep")
        self.log.info("Cài đặt: " + ("chỉ cho thay ảnh chính, khóa hết lớp phủ" if on
                                    else "giữ nguyên lựa chọn đoạn thay của CapCut"))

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
        self.log.start(f"Nhờ AI viết lại tiêu đề/mô tả cho {rec['draft_name']}")
        target = self.current

        def done(caption):
            self.rewrite_btn.setText("Nhờ AI viết lại")
            target[1]["caption"] = caption.to_dict()
            self._write_record(target)
            self.log.ok(f"AI đã viết lại: {caption.title}")
            if self.current is target:
                self._show(self.table.currentRow())
            self._update_buttons()

        def failed(message):
            self.rewrite_btn.setText("Nhờ AI viết lại")
            self._update_buttons()
            self.log.fail(f"AI viết lại lỗi: {message}")
            error(self, message)

        run_in_background(lambda: write_caption(info), done, failed)

    # ------------------------------------------------------------ chạy nền chung
    def _request_stop(self) -> None:
        self._stop.set()
        self.log.warn("Đã bấm Dừng — tool dừng ở bước kế tiếp.")

    def _begin(self, kind: str, target: tuple[Path, dict]) -> None:
        self.busy, self.busy_kind = target[1]["draft_name"], kind
        self._stop.clear()
        self._update_buttons()
        self._refresh_row(self.busy)
        self.window().showMinimized()    # để tool không che CapCut

    def _end(self) -> None:
        name = self.busy
        self.busy = None
        self._update_buttons()
        window = self.window()
        window.showNormal()
        window.activateWindow()
        if name:
            self._refresh_row(name)

    def _shots_dir(self, kind: str, folder: Path) -> Path:
        return SHOTS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{kind}_{folder.name}"[:120]

    def _target(self) -> tuple[Path, dict] | None:
        if self.current is None:
            return None
        if self._save_timer.isActive():
            self._save_timer.stop()
        self._save()
        folder = Path(self.current[1].get("draft_folder", ""))
        if not (folder / "draft_content.json").exists():
            error(self, f"Không thấy project {self.current[1]['draft_name']} trong CapCut.")
            return None
        return self.current

    # ------------------------------------------------------------ đẩy lên Space
    def _push_space(self) -> None:
        target = self._target()
        if target is None:
            return
        path, rec = target
        folder = Path(rec["draft_folder"])
        before = cloud_info(folder)
        if before and QMessageBox.question(
                self, "Đã có trên Space",
                f"{rec['draft_name']} đã tải lên Space lúc {_when(before['completed'])}.\n"
                "Tải lại sẽ tạo thêm một bản nữa trên Space. Vẫn tải?",
                QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return
        self.log.start(f"Đẩy {rec['draft_name']} lên Space")
        job = SpaceJob(draft_folder=folder, draft_name=rec["draft_name"], log=self.log.auto,
                       step=self.log.step, stop_requested=self._stop.is_set,
                       shots_dir=self._shots_dir("space", folder))
        uploader = SpaceUploader(job)
        self._begin("space", target)

        def done(when: datetime):
            rec["space_at"] = when.isoformat(timespec="seconds")
            rec.pop("space_error", None)
            rec.pop("last_error", None)
            self._write_record(target)
            self._end()
            self.log.ok(f"{rec['draft_name']} đã lên Space lúc {when:%H:%M:%S}.")
            self.reload(keep=rec["draft_name"])

        def failed(message: str):
            rec["space_error"] = message
            rec["last_error"] = f"Space: {message}"
            self._write_record(target)
            self._end()
            self.log.fail(f"Đẩy lên Space chưa xong: {message}")
            if uploader.shots:
                self.log.info(f"Ảnh chụp từng bước: {job.shots_dir}")
            if "dừng" not in message.lower():
                error(self, message)

        run_in_background(uploader.run, done, failed)

    # ------------------------------------------------------------ đăng tự động
    def _ask(self, form, timeline, name: str) -> None:
        window = self.window()
        window.showNormal()
        window.activateWindow()
        dialog = ConfirmPostDialog(self, self.busy or "", name, form, timeline)
        self._approved = dialog.exec() == QDialog.Accepted
        self.log.info("Bạn chọn: " + ("đăng ngay" if self._approved else "chưa đăng"))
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
        target = self._target()
        if target is None:
            return
        path, rec = target
        folder = Path(rec["draft_folder"])
        c = rec["caption"]
        name = self.post_name.text().strip() or short_name(c["title"])
        tags = " ".join(c["hashtags"])
        description = f"{c['description'].strip()} {tags}".strip()
        lock = self.lock_main_only.isChecked()
        self.log.start(f"Đăng mẫu {rec['draft_name']} · tên \"{name}\" · "
                       + ("khóa lớp phủ" if lock else "giữ lựa chọn đoạn thay"))
        job = PublishJob(
            draft_folder=folder, name=name, description=description, lock_overlays=lock,
            log=self.log.auto, confirm=self._confirm, stop_requested=self._stop.is_set,
            shots_dir=self._shots_dir("dang", folder), step=self.log.step, draft_name=rec["draft_name"],
        )
        self._begin("post", target)

        def done(posted: bool):
            if posted:
                rec["status"] = POSTED
                rec["posted"] = datetime.now().isoformat(timespec="seconds")
                rec.pop("last_error", None)
                self._write_record(target)
            self._end()
            if posted:
                self.log.ok(f"{rec['draft_name']} đã đăng xong, đánh dấu \"đã đăng\".")
                self.reload(keep=rec["draft_name"])
            else:
                self.log.warn("Chưa đăng: màn hình đăng trên CapCut để nguyên cho bạn xem/sửa.")
                self.log.set_status("Chưa đăng — bạn chưa xác nhận.")

        def failed(message: str):
            stopped = "dừng" in message.lower()
            if not stopped:
                rec["status"] = FAILED
                rec["last_error"] = f"Đăng: {message}"
                self._write_record(target)
            self._end()
            self.log.fail(f"Đăng mẫu chưa xong: {message}")
            if job.shots:
                self.log.info(f"Ảnh chụp từng bước: {job.shots_dir}")
            if not stopped:
                error(self, message)

        run_in_background(lambda: Publisher(job).run(), done, failed)
