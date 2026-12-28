"""Tab Tạo mẫu: ảnh/clip · nhạc & bắt beat · ảnh bìa · nhật ký, rồi tạo project mới trong CapCut."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton,
    QVBoxLayout, QWidget,
)

from ..ai.client import AIConfig
from ..formula.learn import list_formulas
from ..caption.writer import Caption, write_caption
from ..generate.build import OUTPUTS_DIR, generate_with_caption
from ..generate.writer import time_name
from ..generate.compose import BeatPlan, default_plan, default_structure, music_grid, plan_transitions
from ..generate.cover import canvas_size, cover_warning, render_cover, write_cover
from ..generate.cover_design import DEFAULT_HASHTAGS, load_template
from ..generate.describe import parse_description
from ..generate.writer import capcut_running
from ..media import AUDIO_EXT, IMAGE_EXT, VIDEO_EXT, extract_audio
from .beat_editor import BeatEditorDialog
from .cover_dialog import CoverDesignDialog
from .activity_log import LogPanel
from .common import Settings, error, run_in_background

AUDIO_FILTER = ("Nhạc hoặc video (" + " ".join(f"*{e}" for e in sorted(AUDIO_EXT | VIDEO_EXT)) + ");;"
                "Nhạc (" + " ".join(f"*{e}" for e in sorted(AUDIO_EXT)) + ");;"
                "Video (" + " ".join(f"*{e}" for e in sorted(VIDEO_EXT)) + ")")
MEDIA_FILTER = "Ảnh/clip (" + " ".join(f"*{e}" for e in sorted(IMAGE_EXT | VIDEO_EXT)) + ")"
THUMB = 44
PREVIEW_H = 230


class _LiveLines(list):
    """Danh sách dòng kết quả; mỗi dòng thêm vào được ghi luôn ra nhật ký (gọi được từ luồng nền)."""

    def __init__(self, log):
        super().__init__()
        self._log = log

    def append(self, line: str) -> None:
        super().append(line)
        self._log.auto(line)


def _thumb(path: str) -> QIcon:
    if Path(path).suffix.lower() in IMAGE_EXT:
        pix = QPixmap(path)
        if not pix.isNull():
            return QIcon(pix.scaled(THUMB, THUMB, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
    return QIcon()


def _add_files(widget: QListWidget, files: list[str], icons: bool = False) -> None:
    """Hiện tên file cho gọn; đường dẫn đầy đủ nằm trong dữ liệu và tooltip."""
    for f in files:
        item = QListWidgetItem(f"{widget.count() + 1}. {Path(f).name}")
        item.setData(Qt.UserRole, f)
        item.setToolTip(f)
        if icons:
            item.setIcon(_thumb(f))
        widget.addItem(item)


def _paths(widget: QListWidget) -> list[str]:
    return [widget.item(i).data(Qt.UserRole) for i in range(widget.count())]


def _renumber(widget: QListWidget) -> None:
    for i in range(widget.count()):
        item = widget.item(i)
        item.setText(f"{i + 1}. {Path(item.data(Qt.UserRole)).name}")


def _buttons(*buttons: QPushButton) -> QVBoxLayout:
    col = QVBoxLayout()
    for b in buttons:
        col.addWidget(b)
    col.addStretch()
    return col


def _attach_cover(folder: Path, png: Path) -> None:
    """Ghi đường dẫn ảnh bìa PNG vào hồ sơ đăng của project (data/outputs)."""
    import json
    record = OUTPUTS_DIR / f"{folder.name}.json"
    if record.is_file():
        data = json.loads(record.read_text(encoding="utf-8"))
        data["cover_png"] = str(png)
        record.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


class GenerateTab(QWidget):
    drafts_created = Signal()

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.formulas: list[dict] = []
        self.beat_plans: dict[str, BeatPlan] = {}

        # ---------- khung mẫu ----------
        self.formula_box = QComboBox()
        self.formula_info = QLabel()
        self.formula_info.setObjectName("muted")
        self.formula_info.setWordWrap(True)

        # ---------- 1. ảnh / clip ----------
        self.photo_list = QListWidget()
        self.photo_list.setIconSize(QSize(THUMB, THUMB))
        self.photo_list.setTextElideMode(Qt.ElideMiddle)
        self.photo_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.add_photos = QPushButton("Thêm…")
        self.up_btn = QPushButton("Lên")
        self.down_btn = QPushButton("Xuống")
        self.remove_photo = QPushButton("Bỏ")
        self.slot_hint = QLabel()
        self.slot_hint.setWordWrap(True)
        photo_box = QGroupBox("1. Ảnh / clip")
        pv = QVBoxLayout(photo_box)
        pv.addWidget(self.slot_hint)
        row = QHBoxLayout()
        row.addWidget(self.photo_list, 1)
        row.addLayout(_buttons(self.add_photos, self.up_btn, self.down_btn, self.remove_photo))
        pv.addLayout(row, 1)

        # ---------- 2. nhạc & bắt beat ----------
        self.music_list = QListWidget()
        self.music_list.setTextElideMode(Qt.ElideMiddle)
        self.music_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.add_music = QPushButton("Thêm…")
        self.remove_music = QPushButton("Bỏ")
        self.music_hint = QLabel("Mỗi bài nhạc tạo một mẫu. Nhận cả video (tự tách tiếng ra mp3). "
                                 "Không thêm nhạc thì dùng nhạc của khung mẫu.")
        self.music_hint.setObjectName("muted")
        self.music_hint.setWordWrap(True)
        self.beat_btn = QPushButton("Chia beat && chọn chuyển cảnh…")
        self.edit_desc = QLineEdit(settings.get("edit_description"),
                                   placeholderText="Miêu tả cách edit, vd: chuyển cảnh ở beat 8, bỏ pixelate")
        self.beat_label = QLabel()
        self.beat_label.setObjectName("muted")
        self.beat_label.setWordWrap(True)
        music_box = QGroupBox("2. Nhạc && bắt beat")
        mv = QVBoxLayout(music_box)
        mv.addWidget(self.music_hint)
        row = QHBoxLayout()
        row.addWidget(self.music_list, 1)
        row.addLayout(_buttons(self.add_music, self.remove_music))
        mv.addLayout(row, 1)
        mv.addWidget(self.beat_btn)
        mv.addWidget(self.edit_desc)
        mv.addWidget(self.beat_label)

        # ---------- 3. ảnh bìa ----------
        self.cover_first = QRadioButton("Ảnh đầu tiên trong danh sách (ưu tiên ảnh, không lấy clip)")
        self.cover_custom = QRadioButton("Ảnh khác:")
        cover_group = QButtonGroup(self)
        cover_group.addButton(self.cover_first)
        cover_group.addButton(self.cover_custom)
        self.cover_path = QLineEdit(settings.get("cover_path"), readOnly=True,
                                    placeholderText="Chưa chọn ảnh")
        self.pick_cover = QPushButton("Chọn…")
        self.cover_template = load_template()
        self.title1 = QLineEdit(settings.get("cover_title1"), placeholderText="Tiêu đề dòng 1, vd: TÌNH CỜ")
        self.title2 = QLineEdit(settings.get("cover_title2"), placeholderText="Tiêu đề dòng 2, vd: YÊU EM")
        self.hashtags = QLineEdit(settings.get("post_hashtags", DEFAULT_HASHTAGS) or DEFAULT_HASHTAGS,
                                  placeholderText="Hashtag khi đăng")
        self.design_btn = QPushButton("Thiết kế ảnh bìa (vị trí, cỡ chữ, mẫu CapCut)…")
        self.cover_preview = QLabel("Xem trước ảnh bìa")
        self.cover_preview.setAlignment(Qt.AlignCenter)
        self.cover_preview.setFixedHeight(PREVIEW_H)
        self.cover_preview.setStyleSheet("background:#18191c;border:1px dashed #45474d;border-radius:6px;color:#808080;")
        (self.cover_custom if settings.get("cover_mode") == "custom" else self.cover_first).setChecked(True)
        cover_box = QGroupBox("3. Ảnh bìa cho mẫu")
        cv = QVBoxLayout(cover_box)
        cv.addWidget(self.cover_first)
        row = QHBoxLayout()
        row.addWidget(self.cover_custom)
        row.addWidget(self.cover_path, 1)
        row.addWidget(self.pick_cover)
        cv.addLayout(row)
        cv.addWidget(self.title1)
        cv.addWidget(self.title2)
        cv.addWidget(self.hashtags)
        cv.addWidget(self.design_btn)
        cv.addWidget(self.cover_preview, 1)
        self.cover_warn = QLabel()
        self.cover_warn.setWordWrap(True)
        self.cover_warn.setStyleSheet("color:#e0a040;")
        self.cover_warn.hide()
        cv.addWidget(self.cover_warn)

        # ---------- tạo + 4. nhật ký ----------
        self.create_btn = QPushButton("Tạo mẫu trong CapCut")
        self.create_btn.setObjectName("primary")
        self.create_btn.setMinimumHeight(36)
        self.log = LogPanel("Tạo mẫu", "4. Nhật ký hoạt động")
        log_box = self.log

        top = QHBoxLayout()
        top.addWidget(QLabel("Khung mẫu:"))
        top.addWidget(self.formula_box, 1)
        grid = QGridLayout()
        grid.addWidget(photo_box, 0, 0)
        grid.addWidget(music_box, 0, 1)
        grid.addWidget(cover_box, 0, 2)
        for col in range(3):
            grid.setColumnStretch(col, 1)
        action = QHBoxLayout()
        action.addStretch()
        action.addWidget(self.create_btn)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.formula_info)
        layout.addLayout(grid, 3)
        layout.addLayout(action)
        layout.addWidget(log_box, 2)

        # ---------- tín hiệu ----------
        self.formula_box.currentIndexChanged.connect(self._formula_changed)
        self.add_music.clicked.connect(self._add_music)
        self.remove_music.clicked.connect(lambda: self._remove_selected(self.music_list))
        self.add_photos.clicked.connect(self._add_photos)
        self.remove_photo.clicked.connect(lambda: self._remove_selected(self.photo_list))
        self.up_btn.clicked.connect(lambda: self._move(-1))
        self.down_btn.clicked.connect(lambda: self._move(1))
        self.create_btn.clicked.connect(self._run)
        self.beat_btn.clicked.connect(self._open_beat_editor)
        self.edit_desc.textChanged.connect(lambda _t: self._update_beat_label())
        self.music_list.currentRowChanged.connect(lambda _r: self._update_beat_label())
        self.pick_cover.clicked.connect(self._pick_cover)
        self.cover_first.toggled.connect(lambda _on: self._update_cover())
        self.title1.textChanged.connect(lambda _t: self._update_cover())
        self.title2.textChanged.connect(lambda _t: self._update_cover())
        self.design_btn.clicked.connect(self._design_cover)
        self._sync_title_inputs()
        self.reload_formulas()

    # ---------- trạng thái ----------
    def reload_formulas(self) -> None:
        current = self.formula_box.currentText()
        self.formulas = list_formulas()
        self.formula_box.blockSignals(True)
        self.formula_box.clear()
        for f in self.formulas:
            self.formula_box.addItem(f["name"])
        if current:
            self.formula_box.setCurrentText(current)
        self.formula_box.blockSignals(False)
        self._formula_changed()

    def _formula(self) -> dict | None:
        i = self.formula_box.currentIndex()
        return self.formulas[i] if 0 <= i < len(self.formulas) else None

    def _formula_changed(self) -> None:
        f = self._formula()
        if f is None:
            self.formula_info.setText("Chưa có khung mẫu nào. Hãy edit một project trong CapCut rồi học nó ở tab Học mẫu.")
            self.slot_hint.setText("")
            self._update_cover()
            return
        music = Path(f["music"]["path"])
        self.formula_info.setText(f"Học từ project {f['source']['draft_name']} · nhạc gốc {music.name} · "
                                  f"{f['music']['tempo']:.0f} BPM · {len(f['slots'])} ô thay")
        self._update_slot_hint()
        self._update_beat_label()
        self._update_cover()

    def _update_slot_hint(self) -> None:
        f = self._formula()
        if f is None:
            return
        need, have = len(f["slots"]), self.photo_list.count()
        mark = "✓" if need == have else "⚠"
        self.slot_hint.setText(f"{mark} Cần {need} ảnh/clip theo thứ tự ô thay, đã chọn {have}.")

    # ---------- nhịp & chuyển cảnh ----------
    def _beat_key(self, formula: dict, music: str | None) -> str:
        return f"{formula['name']}|{music or '__nhac_khung__'}"

    def _current_music(self) -> str | None:
        """Bài đang chọn trong danh sách, hoặc None = nhạc của khung mẫu."""
        item = self.music_list.currentItem() or (self.music_list.item(0) if self.music_list.count() else None)
        return item.data(Qt.UserRole) if item else None

    def _update_beat_label(self) -> None:
        f = self._formula()
        if f is None:
            self.beat_label.setText("")
            return
        music = self._current_music()
        name = Path(music).name if music else "nhạc của khung mẫu"
        plan = self.beat_plans.get(self._beat_key(f, music))
        if plan is None:
            self.beat_label.setText(f"{name}: chưa chia beat — tool tự đặt chuyển cảnh như công thức"
                                    + (" và áp miêu tả." if self.edit_desc.text().strip() else "."))
            return
        end = "hết nhạc" if plan.end_index is None else f"beat {plan.end_index - plan.start_index + 1:g}"
        removed = f", bỏ {', '.join(plan.remove_effects)}" if plan.remove_effects else ""
        trans = plan_transitions(plan, default_structure(f))
        moves = ", ".join(f"sang ảnh {i + 2} ở beat {t - plan.start_index + 1}" for i, t in enumerate(trans))
        self.beat_label.setText(f"{name}: bắt đầu beat {plan.start_index + 1}"
                                + (f", chuyển {moves}" if moves else "") + f", kết thúc {end}{removed}.")

    def _open_beat_editor(self) -> None:
        f = self._formula()
        if f is None:
            error(self, "Chưa có khung mẫu nào.")
            return
        music = self._current_music()
        if music is None and not Path(f["music"]["path"]).is_file():
            error(self, f"Không còn file nhạc gốc của khung mẫu: {f['music']['path']}\nHãy thêm nhạc khác.")
            return
        key = self._beat_key(f, music)
        self.settings.set("edit_description", self.edit_desc.text())
        dlg = BeatEditorDialog(f, music, self.beat_plans.get(key), self.settings, self,
                               description=self.edit_desc.text())
        if dlg.exec():
            self.beat_plans[key] = dlg.result_plan()
            self._update_beat_label()

    def _plan_for(self, formula: dict, description: str, config: AIConfig, log: list[str]):
        """Hàm chọn kế hoạch beat cho từng bài (gọi ở luồng nền)."""
        chosen = dict(self.beat_plans)
        cache: dict[str, BeatPlan | None] = {}

        def plan_for(music):
            key = self._beat_key(formula, music)
            if key in chosen:
                return chosen[key]
            if not description:
                return None
            if key not in cache:
                path = music or formula["music"]["path"]
                grid = music_grid(path)
                base = default_plan(formula, grid, music is None)
                plan, notes, source = parse_description(description, formula, grid, base, config=config)
                log.append(f"   miêu tả [{source}] cho {Path(path).name}: " + ("; ".join(notes) or "không áp được ý nào"))
                cache[key] = plan
            return cache[key]
        return plan_for

    # ---------- ảnh bìa ----------
    def _cover_source(self) -> str | None:
        if self.cover_custom.isChecked():
            path = self.cover_path.text().strip()
            return path if path and Path(path).is_file() else None
        photos = _paths(self.photo_list)
        stills = [p for p in photos if Path(p).suffix.lower() not in VIDEO_EXT]
        # khung cắt từ clip tải về thường nhỏ và vỡ nén → bìa mờ; có ảnh thì lấy ảnh
        return (stills or photos or [None])[0]

    def _pick_cover(self) -> None:
        start = self.cover_path.text() or self.settings.get("photo_dir")
        path, _ = QFileDialog.getOpenFileName(self, "Chọn ảnh bìa", start, MEDIA_FILTER)
        if path:
            self.cover_path.setText(path)
            self.cover_custom.setChecked(True)
            self._update_cover()

    def _cover_texts(self) -> dict[str, str]:
        texts = {"title1": self.title1.text().strip()}
        if self.title2.isVisibleTo(self):
            texts["title2"] = self.title2.text().strip()
        return texts

    def _post_title(self) -> str:
        """Tiêu đề khi đăng = hai dòng chữ trên ảnh bìa."""
        return " ".join(t for t in self._cover_texts().values() if t)

    def _post_hashtags(self) -> list[str]:
        tags = []
        for word in self.hashtags.text().replace(",", " ").split():
            tag = word if word.startswith("#") else f"#{word}"
            if tag.lower() not in {t.lower() for t in tags}:
                tags.append(tag)
        if DEFAULT_HASHTAGS.lower() not in {t.lower() for t in tags}:
            tags.insert(0, DEFAULT_HASHTAGS)
        return tags

    def _design_cover(self) -> None:
        texts = {k: v for k, v in self._cover_texts().items() if v}   # ô trống: xem bằng chữ mẫu
        dlg = CoverDesignDialog(self.cover_template, self._cover_source(), texts, self)
        if dlg.exec():
            self.cover_template = dlg.result_template()
            self._sync_title_inputs()
            self._update_cover()

    def _sync_title_inputs(self) -> None:
        """Chỉ hiện ô tiêu đề mà mẫu ảnh bìa có (mẫu "BÌA" chỉ có một dòng)."""
        roles = {l.role for l in self.cover_template.layers}
        self.title1.setVisible("title1" in roles or "title2" not in roles)
        self.title2.setVisible("title2" in roles)
        two = "title2" in roles
        self.title1.setPlaceholderText("Tiêu đề dòng 1, vd: TÌNH CỜ" if two else "Tiêu đề trên ảnh bìa, vd: NHẠC CHÁY 🔥")

    def _update_cover(self) -> None:
        source = self._cover_source()
        warn = cover_warning(source, canvas_size(None)) if source else None
        self.cover_warn.setText(f"⚠ {warn}" if warn else "")
        self.cover_warn.setVisible(bool(warn))
        if source is None:
            self.cover_preview.setPixmap(QPixmap())
            self.cover_preview.setText("Chưa có ảnh bìa — thêm ảnh/clip hoặc chọn ảnh khác.\n"
                                       "Nếu để trống, mẫu dùng ảnh bìa của khung gốc.")
            return
        formula = self._formula()
        w, h = canvas_size({"canvas_config": formula.get("canvas")} if formula and formula.get("canvas") else None)
        size = (max(1, w // 3), max(1, h // 3))  # xem trước nhỏ cho nhanh
        try:
            image, _ = render_cover(source, size, self.cover_template, self._cover_texts())
        except Exception as e:  # ảnh hỏng, clip không đọc được…
            self.cover_preview.setPixmap(QPixmap())
            self.cover_preview.setText(f"Không tạo được ảnh bìa: {e}")
            return
        pix = QPixmap.fromImage(image).scaledToHeight(PREVIEW_H - 8, Qt.SmoothTransformation)
        self.cover_preview.setPixmap(pix)

    # ---------- danh sách file ----------
    def _add_music(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Chọn nhạc hoặc video đã cắt sẵn",
                                                self.settings.get("music_dir"), AUDIO_FILTER)
        if not files:
            return
        self.settings.set("music_dir", str(Path(files[0]).parent))
        audios = [f for f in files if Path(f).suffix.lower() not in VIDEO_EXT]
        videos = [f for f in files if Path(f).suffix.lower() in VIDEO_EXT]
        if audios:
            _add_files(self.music_list, audios)
            self._update_beat_label()
        if not videos:
            return
        self.add_music.setEnabled(False)
        self.add_music.setText("Đang chuyển…")
        self.log.start(f"Tách tiếng {len(videos)} video sang mp3…")

        def work():
            done, lines = [], []
            for v in videos:
                try:
                    mp3 = extract_audio(v)
                    done.append(str(mp3))
                    lines.append(f"✓ {Path(v).name} → {mp3}")
                except Exception as e:
                    lines.append(f"✗ {Path(v).name}: {e}")
            return done, lines

        def finished(result) -> None:
            done, lines = result
            for line in lines:
                self._write(line)
            _add_files(self.music_list, done)
            self._update_beat_label()
            self.add_music.setEnabled(True)
            self.add_music.setText("Thêm…")

        def failed(message: str) -> None:
            self._write(f"✗ Không chuyển được video: {message}")
            self.add_music.setEnabled(True)
            self.add_music.setText("Thêm…")

        run_in_background(work, finished, failed)

    def _add_photos(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Chọn ảnh/clip theo thứ tự ô", self.settings.get("photo_dir"), MEDIA_FILTER)
        if files:
            self.settings.set("photo_dir", str(Path(files[0]).parent))
            _add_files(self.photo_list, files, icons=True)
            self._photos_changed()

    def _remove_selected(self, widget: QListWidget) -> None:
        for item in widget.selectedItems():
            widget.takeItem(widget.row(item))
        _renumber(widget)
        if widget is self.photo_list:
            self._photos_changed()
        else:
            self._update_beat_label()

    def _move(self, step: int) -> None:
        row = self.photo_list.currentRow()
        target = row + step
        if row < 0 or not 0 <= target < self.photo_list.count():
            return
        item = self.photo_list.takeItem(row)
        self.photo_list.insertItem(target, item)
        _renumber(self.photo_list)
        self.photo_list.setCurrentRow(target)
        self._photos_changed()

    def _photos_changed(self) -> None:
        self._update_slot_hint()
        if self.cover_first.isChecked():
            self._update_cover()

    def _write(self, text: str) -> None:
        self.log.auto(text)

    # ---------- chạy ----------
    def _ask_close_capcut(self) -> bool:
        while capcut_running():
            answer = QMessageBox.question(
                self, "CapCut đang mở",
                "Hãy tắt CapCut trước khi tạo mẫu, để CapCut không ghi đè danh sách project.\n\n"
                "Tắt xong bấm Thử lại.",
                QMessageBox.Retry | QMessageBox.Cancel)
            if answer != QMessageBox.Retry:
                return False
        return True

    def _run(self) -> None:
        formula = self._formula()
        if formula is None:
            error(self, "Chưa có khung mẫu nào. Hãy học khung mẫu ở tab Học mẫu trước.")
            return
        materials = _paths(self.photo_list)
        if len(materials) != len(formula["slots"]):
            error(self, f"Khung mẫu có {len(formula['slots'])} ô thay nên cần đúng {len(formula['slots'])} ảnh/clip, "
                        f"bạn đang chọn {len(materials)}.")
            return
        musics = _paths(self.music_list) or [None]
        if musics == [None] and not Path(formula["music"]["path"]).is_file():
            error(self, f"Không còn file nhạc gốc của khung mẫu: {formula['music']['path']}\nHãy thêm nhạc khác.")
            return
        if self.cover_custom.isChecked() and self._cover_source() is None:
            error(self, "Bạn chọn ảnh bìa khác nhưng chưa chọn ảnh (hoặc file không còn).")
            return
        if not self._ask_close_capcut():
            return

        description = self.edit_desc.text().strip()
        cover_source = self._cover_source()
        cover_texts = self._cover_texts()
        cover_template = self.cover_template
        post_title = self._post_title()
        hashtags = self._post_hashtags()
        self.settings.set("edit_description", self.edit_desc.text())
        self.settings.set("cover_mode", "custom" if self.cover_custom.isChecked() else "first")
        self.settings.set("cover_path", self.cover_path.text())
        self.settings.set("cover_title1", self.title1.text())
        self.settings.set("cover_title2", self.title2.text())
        self.settings.set("post_hashtags", " ".join(hashtags))
        config = AIConfig.load(self.settings)
        self._set_busy(True)
        self.log.start(f"Tạo {len(musics)} mẫu từ khung {formula['name']} ({len(materials)} ảnh/clip)")
        lines = _LiveLines(self.log)  # mỗi dòng thêm vào là hiện ngay trên nhật ký
        plan_for = self._plan_for(formula, description, config, lines)

        def make_caption(info) -> Caption:
            """Tiêu đề lấy từ chữ trên ảnh bìa; luôn có hashtag #vqpteam."""
            if post_title:
                return Caption(post_title, post_title, list(hashtags), "tiêu đề ảnh bìa")
            caption = write_caption(info)
            extra = [t for t in caption.hashtags if t.lower() not in {h.lower() for h in hashtags}]
            return Caption(caption.title, caption.description, list(hashtags) + extra, caption.source, caption.note)

        def work():
            for i, music in enumerate(musics, 1):
                label = Path(music).name if music else "nhạc của khung mẫu"
                name = time_name()  # tên theo ngày giờ tạo, vd 27/12 - 12:55
                self.log.step(f"Mẫu {i}/{len(musics)} · {label}: bắt beat, thay ảnh/nhạc, ghi project…")
                try:
                    folder, result, caption = generate_with_caption(formula, music, materials, name,
                                                                    caption_factory=make_caption,
                                                                    beat_plan=plan_for(music), dynamic=True)
                except Exception as e:
                    lines.append(f"✗ {label}: {e}")
                    continue
                cover = ""
                if cover_source:
                    self.log.step(f"Mẫu {i}/{len(musics)}: làm ảnh bìa…")
                    try:
                        png = write_cover(folder, cover_source, result.content, cover_template, cover_texts)
                        _attach_cover(folder, png)
                        cover = f"\n   ảnh bìa: {Path(cover_source).name} → {png.name}"
                        warn = cover_warning(cover_source, canvas_size(result.content))
                        if warn:
                            cover += f"\n   ⚠ {warn}"
                    except Exception as e:
                        cover = f"\n   ⚠ không ghi được ảnh bìa: {e}"
                extra = ""
                if result.truncated_s > 0.05:
                    extra += f"\n   nhạc ngắn hơn công thức nên đã cắt bớt {result.truncated_s:.1f}s cuối mẫu"
                if result.summary:
                    extra += f"\n   ghép: {result.summary}"
                if result.checks:
                    extra += "\n   kiểm tra so với khung gốc:" + "".join(f"\n     {c}" for c in result.checks)
                source = caption.source + (f" ({caption.note})" if caption.note else "")
                lines.append(
                    f"✓ {label}: {result.tempo:.0f} BPM, dài {result.duration_s:.1f}s, đã tạo project {folder.name}"
                    f"{extra}{cover}\n"
                    f"   ô thay: {', '.join(p.name for p in result.materials)}\n"
                    f"   tiêu đề [{source}]: {caption.title}\n"
                    f"   hashtag: {' '.join(caption.hashtags)}")
            return lines

        run_in_background(work, self._done, self._failed)

    def _done(self, lines: list[str]) -> None:
        self._set_busy(False)
        created = sum(line.startswith("✓") for line in lines)
        if created:
            total = sum(line.startswith(("✓", "✗")) for line in lines)
            self.log.ok(f"Đã tạo {created}/{total} mẫu. Mở CapCut để xem; hồ sơ đăng nằm ở tab Đăng.")
            self.drafts_created.emit()
        else:
            self.log.fail("Không tạo được mẫu nào, xem lỗi ở trên.")

    def _failed(self, message: str) -> None:
        self.log.fail(f"Lỗi: {message}")
        self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        self.create_btn.setEnabled(not busy)
        self.create_btn.setText("Đang xử lý…" if busy else "Tạo mẫu trong CapCut")
