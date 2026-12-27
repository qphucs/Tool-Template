"""Đẩy project lên Space (kho đám mây) của CapCut bằng chuột thật — CapCut không có API.

Quy trình (ghi lại từ thao tác thật, CapCut 9.9.8, màn hình chính):
  1. Thanh bên trái: bấm "Spaces" → trang Space của tài khoản.
  2. Bấm nút "Upload" → menu nhỏ → "Upload project".
  3. Hộp "0 project selected": danh sách project trên máy, xếp theo "Last edited" (mới sửa trước),
     mỗi dòng có ô tick. Tick đúng project rồi bấm "Upload" (nút xanh ngọc khi đã tick).
  4. CapCut tải lên vài giây; xong thì ghi tm_draft_cloud_completed (ms) vào draft_meta_info.json
     của project — tool đọc file này để biết đã tải xong, không cần đoán trên màn hình.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .auto import (PublishError, Stopped, _bring_front, _capcut_windows, _find_template, _mouse, _send,
                   _visible_part, click, move)
from .window import Rect, grab, window_rect

ROW_PITCH = 46
# vị trí trong hộp chọn project, tính từ góc trên trái chữ "project selected"
CHECK_X = 10                 # cột ô tick
NAME_X = (80, 290)           # cột tên project
UPLOAD_BTN = (380, 563)
CANCEL_BTN = (460, 563)
MENU_OFFSET = (10, 30)       # "Upload project" nằm ngay dưới nút Upload


def cloud_info(folder: Path) -> dict:
    """Thông tin Space CapCut ghi trong draft_meta_info.json (rỗng nếu chưa từng tải lên)."""
    try:
        meta = json.loads((Path(folder) / "draft_meta_info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    done = int(meta.get("tm_draft_cloud_completed") or 0)
    if not done or not meta.get("tm_draft_cloud_entry_id"):
        return {}
    return {"completed": datetime.fromtimestamp(done / 1000), "entry_id": str(meta["tm_draft_cloud_entry_id"])}


def _normalize(text: str) -> str:
    text = text.replace("\u2215", "/").replace("\ua789", ":").lower()
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    text = re.sub(r"[^a-z0-9]", "", text.replace("đ", "d"))
    return text.translate(str.maketrans("oil", "011"))   # chữ hay đọc nhầm với số


def name_score(ocr: str, name: str) -> float:
    """Độ khớp giữa chữ đọc được trên màn hình và tên project (0..1).

    CapCut cắt bớt giữa tên dài ("sẽ lu…ật gần"), nên tính cả tỉ lệ ký tự đọc được có trong tên;
    đuôi tên (giờ, số) khác nhau thì trừ điểm để không nhầm 27/12 - 01:07 với 01:08, 1210 với 1219.
    """
    a, b = _normalize(ocr), _normalize(name)
    if not a or not b:
        return 0.0
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ratio = m.ratio()
    precision = sum(x.size for x in m.get_matching_blocks()) / len(a)
    score = max(ratio, precision * 0.95 if len(a) >= 0.6 * len(b) else 0)
    if a[-4:] != b[-4:]:
        score *= 0.85
    return score


def expected_index(folder: Path) -> int | None:
    """Vị trí dự kiến của project trong hộp chọn (xếp theo lần sửa gần nhất)."""
    root = Path(folder).parent
    try:
        meta = json.loads((root / "root_meta_info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries = []
    for e in meta.get("all_draft_store", []):
        if e.get("tm_draft_removed") or e.get("draft_is_invisible"):
            continue
        path = Path(e.get("draft_fold_path", ""))
        modified = e.get("tm_draft_modified", 0)
        try:  # root_meta có thể cũ khi CapCut đang mở; draft_meta_info của từng project mới hơn
            modified = json.loads((path / "draft_meta_info.json").read_text(encoding="utf-8")).get(
                "tm_draft_modified", modified)
        except (OSError, ValueError):
            pass
        entries.append((modified, os.path.normcase(str(path))))
    entries.sort(reverse=True)
    target = os.path.normcase(str(Path(folder)))
    for i, (_, path) in enumerate(entries):
        if path == target:
            return i
    return None


_reader = None


def _ocr(image: np.ndarray) -> str:
    global _reader
    if _reader is None:
        import easyocr  # nặng, chỉ nạp khi cần
        _reader = easyocr.Reader(["vi", "en"], gpu=False, verbose=False)
    big = cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    return " ".join(t for _, t, _ in _reader.readtext(big))


def _wheel(x: int, y: int, notches: int) -> None:
    move(x, y)
    time.sleep(0.05)
    inp = _mouse(0x0800)                                  # MOUSEEVENTF_WHEEL
    inp.u.mi.mouseData = (-120 * notches) & 0xFFFFFFFF    # âm = cuộn xuống
    _send(inp)


@dataclass
class SpaceJob:
    draft_folder: Path
    draft_name: str
    log: Callable[[str], None] = print
    step: Callable[[str], None] = print
    stop_requested: Callable[[], bool] = lambda: False
    shots_dir: Path | None = None
    timeout: float = 600


class SpaceUploader:
    def __init__(self, job: SpaceJob):
        self.job = job
        self.shots: list[Path] = []

    # ---- tiện ích
    def _check_stop(self) -> None:
        if self.job.stop_requested():
            raise Stopped("Đã dừng theo yêu cầu.")

    def _shot(self, image: np.ndarray, label: str) -> None:
        if self.job.shots_dir is None:
            return
        self.job.shots_dir.mkdir(parents=True, exist_ok=True)
        path = self.job.shots_dir / f"{len(self.shots) + 1:02d}_{label}.png"
        cv2.imwrite(str(path), image)
        self.shots.append(path)

    def _wait(self, predicate, timeout: float, what: str):
        end = time.time() + timeout
        while time.time() < end:
            self._check_stop()
            value = predicate()
            if value:
                return value
            time.sleep(0.4)
        raise PublishError(f"Quá {timeout:.0f} giây vẫn chưa thấy {what}.")

    def _main_window(self):
        wins = [w for w in _capcut_windows() if w[2].width > 800 and w[1] != "Post as template"]
        return max(wins, key=lambda w: w[2].width * w[2].height) if wins else None

    def _area(self, hwnd: int) -> Rect:
        return _visible_part(window_rect(hwnd))

    # ---- 1. mở CapCut, về màn hình chính
    def open_home(self) -> int:
        win = self._main_window()
        if win is None:
            from ..generate.writer import capcut_running
            exe = Path(os.environ["LOCALAPPDATA"]) / "CapCut" / "Apps" / "CapCut.exe"
            if not capcut_running():
                if not exe.exists():
                    raise PublishError(f"Không tìm thấy CapCut ở {exe}")
                self.job.step("CapCut chưa mở — đang mở CapCut…")
                os.startfile(exe)
            win = self._wait(self._main_window, 90, "cửa sổ CapCut")
            time.sleep(4)  # chờ trang chủ tải xong
        hwnd = win[0]
        _bring_front(hwnd)
        asked = False
        end = time.time() + 180
        while True:
            self._check_stop()
            image = grab(self._area(hwnd))
            if _find_template(image, "spaces_nav") or _find_template(image, "space_upload"):
                return hwnd
            if time.time() > end:
                self._shot(image, "khong_thay_man_hinh_chinh")
                raise PublishError("Không thấy màn hình chính CapCut (mục Spaces ở thanh bên trái).")
            if not asked:
                editing = _find_template(image[: max(80, image.shape[0] // 12)], "post_button")
                self.job.log("⚠ CapCut đang mở project (màn hình chỉnh sửa). Bạn thoát project về màn hình "
                             "chính giúp mình — tool chờ tối đa 3 phút." if editing else
                             "⚠ Chưa thấy màn hình chính CapCut, tool chờ thêm…")
                asked = True
            time.sleep(1.5)
            win = self._main_window()
            if win:
                hwnd = win[0]

    # ---- 2. trang Space → Upload project
    def open_picker(self, hwnd: int) -> tuple[int, int]:
        area = self._area(hwnd)
        image = grab(area)
        if not _find_template(image, "space_upload"):
            pos = _find_template(image, "spaces_nav")
            self.job.step("Mở trang Space…")
            click(area.left + pos[0], area.top + pos[1])
            self._wait(lambda: _find_template(grab(area), "space_upload"), 20, "trang Space (nút Upload)")
            time.sleep(1.0)
        pos = _find_template(grab(area), "space_upload")
        self.job.step("Bấm Upload → Upload project…")
        click(area.left + pos[0], area.top + pos[1])
        time.sleep(0.8)
        click(area.left + pos[0] + MENU_OFFSET[0], area.top + pos[1] + MENU_OFFSET[1])

        def header():
            p = _find_template(grab(area), "pick_header", 0.85)
            return p
        p = self._wait(header, 20, "hộp chọn project để tải lên")
        tpl = cv2.imread(str(Path(__file__).with_name("ui") / "pick_header.png"))
        time.sleep(0.8)  # ảnh thu nhỏ tải dần
        return area.left + p[0] - tpl.shape[1] // 2, area.top + p[1] - tpl.shape[0] // 2

    # ---- 3. tick đúng project
    def _checkbox_rows(self, image: np.ndarray, hx: int, hy: int) -> list[int]:
        """Tâm y các ô tick đầy đủ (không tính ô "All" ở tiêu đề), toạ độ màn hình."""
        col = image[hy + 60: hy + UPLOAD_BTN[1] - 25, hx + CHECK_X].astype(int).sum(axis=1)
        rows, start = [], None
        for y, v in enumerate(col):
            on = v > 180
            if on and start is None:
                start = y
            elif not on and start is not None:
                if 9 <= y - start <= 16:
                    rows.append(hy + 60 + (start + y) // 2)
                start = None
        return rows

    def _read_rows(self, hx: int, hy: int) -> tuple[np.ndarray, list[tuple[int, str]]]:
        screen = Rect(0, 0, hx + UPLOAD_BTN[0] + 200, hy + UPLOAD_BTN[1] + 40)
        image = grab(screen)
        rows = []
        for y in self._checkbox_rows(image, hx, hy):
            crop = image[y - 13: y + 13, hx + NAME_X[0]: hx + NAME_X[1]]
            rows.append((y, _ocr(crop)))
        return image, rows

    def pick_project(self, hx: int, hy: int) -> None:
        name = self.job.draft_name
        hint = expected_index(self.job.draft_folder)
        self.job.step(f"Tìm project \"{name}\" trong danh sách (đọc chữ trên màn hình)…")
        seen_first = None
        for page in range(12):
            self._check_stop()
            image, rows = self._read_rows(hx, hy)
            if not rows:
                self._shot(image, "khong_thay_danh_sach")
                raise PublishError("Hộp chọn project không có dòng nào.")
            scored = []
            for i, (y, text) in enumerate(rows):
                score = name_score(text, name)
                # đúng vị trí dự kiến theo lần sửa gần nhất thì dễ dãi hơn với lỗi đọc chữ
                need = 0.8 if (page == 0 and hint is not None and i == hint) else 0.9
                scored.append((score - need, score, y, text))
            scored.sort(reverse=True)
            margin, score, y, text = scored[0]
            second = scored[1][1] if len(scored) > 1 else 0
            if margin >= 0 and score - second >= 0.05:
                self.job.log(f"Thấy project ở dòng đọc được \"{text}\" (khớp {score:.0%}).")
                click(hx + CHECK_X, y)
                time.sleep(0.5)
                after = grab(Rect(0, 0, hx + UPLOAD_BTN[0] + 200, hy + UPLOAD_BTN[1] + 40))
                box = after[y - 3: y + 3, hx + CHECK_X - 3: hx + CHECK_X + 3].reshape(-1, 3).mean(axis=0)
                if not (box[0] - box[2] > 30):   # ô tick chuyển xanh ngọc (xám = chưa tick)
                    self._shot(after, "tick_khong_an")
                    raise PublishError("Bấm ô tick nhưng chưa thấy được tick.")
                btn = after[hy + UPLOAD_BTN[1], hx + UPLOAD_BTN[0]].astype(int)
                if not (btn[0] > 140 and btn[1] > 140):
                    self._shot(after, "nut_upload_chua_sang")
                    raise PublishError("Nút Upload chưa sáng sau khi tick.")
                self._shot(after, "da_tick")
                return
            first = rows[0][1]
            if page and first == seen_first:
                break                   # cuộn không đổi nữa = hết danh sách
            seen_first = first
            mid = rows[len(rows) // 2][0]
            _wheel(hx + NAME_X[0] + 60, mid, 3)
            time.sleep(0.8)
        self._shot(image, "khong_tim_thay_project")
        raise PublishError(f"Không tìm thấy project \"{name}\" trong hộp chọn của CapCut.")

    def cancel(self, hx: int, hy: int) -> None:
        click(hx + CANCEL_BTN[0], hy + CANCEL_BTN[1])

    # ---- 4. tải lên và chờ xong
    def upload(self, hx: int, hy: int) -> datetime:
        before = cloud_info(self.job.draft_folder).get("completed")
        started = time.time()
        click(hx + UPLOAD_BTN[0], hy + UPLOAD_BTN[1])
        move(hx + UPLOAD_BTN[0] + 300, hy + 80)
        self.job.step("Đang tải lên Space…")
        last_note = started
        while time.time() - started < self.job.timeout:
            self._check_stop()
            info = cloud_info(self.job.draft_folder)
            done = info.get("completed")
            if done and done != before and done.timestamp() >= started - 5:
                return done
            if time.time() - last_note > 15:
                self.job.step(f"Đang tải lên Space… {time.time() - started:.0f}s")
                last_note = time.time()
            time.sleep(1)
        raise PublishError(f"Quá {self.job.timeout / 60:.0f} phút CapCut vẫn chưa báo tải xong. "
                           "Xem lại trên CapCut (Spaces).")

    def run(self) -> datetime:
        if not (Path(self.job.draft_folder) / "draft_content.json").exists():
            raise PublishError(f"Không thấy project {self.job.draft_name} trong thư mục CapCut.")
        self.job.step("Mở CapCut, về màn hình chính…")
        hwnd = self.open_home()
        # project đã đóng (đang ở màn hình chính): sửa ảnh bìa nếu bị ảnh cũ của khung mẫu đè
        from ..generate.cover import repair_cover
        if repair_cover(self.job.draft_folder):
            self.job.log("✓ Đã sửa ảnh bìa của project (bị ảnh bìa cũ của khung mẫu đè) trước khi tải lên.")
        hx, hy = self.open_picker(hwnd)
        try:
            self.pick_project(hx, hy)
        except Stopped:
            self.cancel(hx, hy)
            raise
        except PublishError:
            self.cancel(hx, hy)
            raise
        return self.upload(hx, hy)
