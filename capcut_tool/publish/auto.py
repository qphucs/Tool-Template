"""Tự động đăng mẫu lên CapCut bằng chuột/bàn phím (CapCut không có API đăng).

Quy trình (ghi lại từ thao tác thật, CapCut 9.9):
  1. Trong trình chỉnh sửa project, bấm nút "Post" góc trên bên phải.
  2. Cửa sổ "Post as template": chọn đoạn có thể thay. Bấm vào một đoạn là đổi qua lại giữa
     cho thay (ổ khóa mở) và không cho thay (ổ khóa đóng, đoạn mờ đi). Mặc định mọi đoạn đều cho thay.
     Hàng dưới cùng là track chính; các hàng trên là track phủ, xếp ngược thứ tự trong draft.
  3. Bấm "Next" → hộp 420×450: ô Name (tối đa 10 ký tự), ô Describe, nút Post / Cancel.
  4. Tool điền xong thì DỪNG, hỏi người dùng; chỉ bấm Post khi người dùng đồng ý.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .window import Rect, grab, is_capcut, user32, window_rect, window_title

UI_DIR = Path(__file__).with_name("ui")
NAME_LIMIT = 10                      # CapCut: "Can't enter more than 10 characters"
DIALOG_SIZE = (420, 450)             # hộp điền tên khi mục Advanced đang đóng
# vị trí trong hộp điền tên (tính từ góc trên trái của hộp)
NAME_FIELD = (210, 152)
DESCRIBE_FIELD = (210, 225)
POST_BUTTON = (108, 385)
CANCEL_BUTTON = (318, 385)
POST_SAMPLE, CANCEL_SAMPLE = (36, 385), (236, 385)  # điểm lấy màu nút (tránh chữ)
POST_CYAN = np.array([210, 200, 0])  # BGR của nút Post (xanh ngọc)
CANCEL_GRAY = np.array([99, 99, 99])  # BGR của nút Cancel


class PublishError(RuntimeError):
    pass


class Stopped(PublishError):
    pass


# ---------------------------------------------------------------- chuột, bàn phím, clipboard
class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


def _send(*inputs: _INPUT) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


def _mouse(flags: int, x: int = 0, y: int = 0) -> _INPUT:
    inp = _INPUT(type=0)
    inp.u.mi = _MOUSEINPUT(x, y, 0, flags, 0, None)
    return inp


def move(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))


def click(x: int, y: int) -> None:
    move(x, y)
    time.sleep(0.08)
    _send(_mouse(0x0002), _mouse(0x0004))  # LEFTDOWN, LEFTUP


def _key(vk: int, up: bool = False) -> _INPUT:
    inp = _INPUT(type=1)
    inp.u.ki = _KEYBDINPUT(vk, 0, 0x0002 if up else 0, 0, None)
    return inp


def hotkey(*vks: int) -> None:
    _send(*[_key(v) for v in vks], *[_key(v, True) for v in reversed(vks)])
    time.sleep(0.1)


VK_CONTROL, VK_A, VK_V, VK_MENU, VK_SPACE, VK_END = 0x11, 0x41, 0x56, 0x12, 0x20, 0x23

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE


def set_clipboard(text: str) -> None:
    data = text.encode("utf-16-le") + b"\0\0"
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise PublishError("Không mở được clipboard của Windows.")
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        ptr = kernel32.GlobalLock(handle)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        user32.SetClipboardData(13, handle)  # CF_UNICODETEXT
    finally:
        user32.CloseClipboard()


def paste_into(x: int, y: int, text: str) -> None:
    """Bấm vào ô, xóa chữ cũ rồi dán (dán giữ đúng dấu tiếng Việt, không phụ thuộc bộ gõ)."""
    click(x, y)
    time.sleep(0.25)
    hotkey(VK_CONTROL, VK_A)
    set_clipboard(text)
    hotkey(VK_CONTROL, VK_V)
    time.sleep(0.3)


# ---------------------------------------------------------------- cửa sổ
def _capcut_windows() -> list[tuple[int, str, Rect]]:
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _):
        if user32.IsWindowVisible(hwnd) and is_capcut(hwnd):
            found.append((hwnd, window_title(hwnd), window_rect(hwnd)))
        return True

    user32.EnumWindows(callback, 0)
    return found


def _bring_front(hwnd: int) -> None:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows chỉ cho đổi cửa sổ trước khi vừa có phím bấm; nhấn nhả Alt cho chắc
    _send(_key(VK_MENU), _key(VK_MENU, True))
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.6)


def _visible_part(rect: Rect) -> Rect:
    """Cửa sổ phóng to có viền âm (-8); chỉ chụp phần nằm trên màn hình."""
    sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return Rect(max(rect.left, 0), max(rect.top, 0), min(rect.right, sw), min(rect.bottom, sh))


def _find_template(image: np.ndarray, name: str, threshold: float = 0.8) -> tuple[int, int] | None:
    tpl = cv2.imread(str(UI_DIR / f"{name}.png"))
    result = cv2.matchTemplate(image, tpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(result)
    if score < threshold:
        return None
    return loc[0] + tpl.shape[1] // 2, loc[1] + tpl.shape[0] // 2


# ---------------------------------------------------------------- dữ liệu project
@dataclass
class Segment:
    row: int          # 0 = hàng trên cùng trong màn hình chọn đoạn thay
    start: float      # giây
    duration: float
    main: bool


def timeline_segments(draft_folder: Path) -> tuple[list[Segment], float, int]:
    """Các đoạn ảnh/video theo hàng của màn hình "Select materials that can be replaced"."""
    content = json.loads((Path(draft_folder) / "draft_content.json").read_text(encoding="utf-8"))
    tracks = [t for t in content["tracks"] if t["type"] == "video" and t["segments"]]
    if not tracks:
        raise PublishError("Project không có track ảnh/video.")
    rows = len(tracks)
    segments = []
    for index, track in enumerate(tracks):
        row = rows - 1 - index  # track đầu (track chính) nằm dưới cùng
        for s in track["segments"]:
            tr = s["target_timerange"]
            segments.append(Segment(row, tr["start"] / 1e6, tr["duration"] / 1e6, index == 0))
    main_end = max(s.start + s.duration for s in segments if s.main)
    return segments, main_end, rows


def short_name(title: str, limit: int = NAME_LIMIT) -> str:
    """Tên mẫu ≤ 10 ký tự: bỏ emoji, cắt theo từ."""
    clean = re.sub(r"[^\w\s'&!?.,-]", "", title, flags=re.UNICODE)
    clean = " ".join(clean.split())
    if len(clean) <= limit:
        return clean
    words, out = clean.split(), ""
    for w in words:
        candidate = f"{out} {w}".strip()
        if len(candidate) > limit:
            break
        out = candidate
    return out or clean[:limit]


# ---------------------------------------------------------------- các bước
@dataclass
class PublishJob:
    draft_folder: Path
    name: str
    description: str
    lock_overlays: bool = True
    log: Callable[[str], None] = print
    # nhận (ảnh chụp hộp điền tên, ảnh chụp timeline) → True thì bấm Post
    confirm: Callable[[np.ndarray, np.ndarray | None, str], bool] = lambda *_: False
    stop_requested: Callable[[], bool] = lambda: False
    shots_dir: Path | None = None
    shots: list[Path] = field(default_factory=list)
    step: Callable[[str], None] = print          # dòng "Đang làm: …" trên giao diện
    draft_name: str = ""


class Publisher:
    def __init__(self, job: PublishJob):
        self.job = job

    # tiện ích
    def _check_stop(self) -> None:
        if self.job.stop_requested():
            raise Stopped("Đã dừng theo yêu cầu.")

    def _shot(self, image: np.ndarray, label: str) -> None:
        if self.job.shots_dir is None:
            return
        self.job.shots_dir.mkdir(parents=True, exist_ok=True)
        path = self.job.shots_dir / f"{len(self.job.shots) + 1:02d}_{label}.png"
        cv2.imwrite(str(path), image)
        self.job.shots.append(path)

    def _wait(self, predicate, timeout: float, what: str):
        end = time.time() + timeout
        while time.time() < end:
            self._check_stop()
            value = predicate()
            if value:
                return value
            time.sleep(0.4)
        raise PublishError(f"Quá {timeout:.0f} giây vẫn chưa thấy {what}.")

    def _post_window(self):
        for hwnd, title, rect in _capcut_windows():
            if title == "Post as template" and rect.width > 800:
                return hwnd, rect
        return None

    def _name_dialog(self):
        for hwnd, title, rect in _capcut_windows():
            if abs(rect.width - DIALOG_SIZE[0]) <= 4 and abs(rect.height - DIALOG_SIZE[1]) <= 4:
                return hwnd, rect
        return None

    def _buttons_visible(self, dialog: Rect) -> bool:
        """Nút Post (xanh) và Cancel (xám) đúng chỗ = không có danh sách gợi ý nào che."""
        image = grab(dialog)
        post = image[POST_SAMPLE[1], POST_SAMPLE[0]].astype(int)
        cancel = image[CANCEL_SAMPLE[1], CANCEL_SAMPLE[0]].astype(int)
        return np.abs(post - POST_CYAN).sum() < 120 and np.abs(cancel - CANCEL_GRAY).sum() < 90

    def _clear_popups(self, dialog: Rect) -> None:
        for _ in range(3):
            if self._buttons_visible(dialog):
                return
            # danh sách gợi ý hashtag mở từ ô Describe (ô đó vẫn đang nhận phím): gõ dấu cách là đóng.
            # không bấm chuột vào hộp lúc này vì dễ trúng một dòng gợi ý
            hotkey(VK_END)
            hotkey(VK_SPACE)
            time.sleep(0.5)
        self._shot(grab(dialog), "nut_bi_che")
        raise PublishError("Nút Post/Cancel đang bị che hoặc không đúng chỗ, tool không bấm. Bạn làm tay giúp.")

    # 1. mở màn hình đăng
    def open_post_screen(self) -> tuple[int, Rect]:
        dialog = self._name_dialog()
        if dialog:
            self.job.log("Đóng hộp điền tên đang mở để chọn lại đoạn thay…")
            _bring_front(dialog[0])
            self._clear_popups(dialog[1])
            click(dialog[1].left + CANCEL_BUTTON[0], dialog[1].top + CANCEL_BUTTON[1])
            self._wait(lambda: self._name_dialog() is None, 10, "hộp điền tên đóng lại")
        existing = self._post_window()
        if existing:
            self.job.log("Màn hình \"Post as template\" đang mở sẵn, dùng luôn.")
            _bring_front(existing[0])
            return existing
        hwnd, area, pos = self._wait_editor()
        self.job.log("Bấm nút Post trên CapCut…")
        click(area.left + pos[0], area.top + pos[1])
        found = self._wait(self._post_window, 40, "màn hình \"Post as template\"")
        _bring_front(found[0])
        return found

    def _editor(self):
        editors = [w for w in _capcut_windows() if w[2].width > 800 and w[1] != "Post as template"]
        if not editors:
            return None
        hwnd = max(editors, key=lambda w: w[2].width * w[2].height)[0]
        area = _visible_part(window_rect(hwnd))
        image = grab(area)
        pos = _find_template(image[: max(80, image.shape[0] // 12)], "post_button")
        return (hwnd, area, pos, image)

    def _wait_editor(self):
        """Tìm màn hình chỉnh sửa project; CapCut chưa mở thì mở, chưa mở project thì chờ bạn mở."""
        import os
        found = self._editor()
        if found is None:
            from ..generate.writer import capcut_running
            exe = Path(os.environ["LOCALAPPDATA"]) / "CapCut" / "Apps" / "CapCut.exe"
            if not capcut_running() and exe.exists():
                self.job.step("CapCut chưa mở — đang mở CapCut…")
                os.startfile(exe)
            found = self._wait(self._editor, 90, "cửa sổ CapCut")
        _bring_front(found[0])
        found = self._editor() or found
        if found[2] is None:
            name = self.job.draft_name or Path(self.job.draft_folder).name
            self.job.log(f"⚠ Chưa thấy màn hình chỉnh sửa. Bạn mở project \"{name}\" trong CapCut giúp mình "
                         "— tool chờ tối đa 3 phút rồi tự làm tiếp.")
            self.job.step(f"Chờ bạn mở project \"{name}\" trong CapCut…")
            try:
                found = self._wait(lambda: (f := self._editor()) and f[2] is not None and f, 180,
                                   "màn hình chỉnh sửa project")
            except Stopped:
                raise
            except PublishError:
                last = self._editor()
                if last:
                    self._shot(last[3], "khong_thay_nut_post")
                raise PublishError("Không thấy nút \"Post\" trên CapCut. Hãy mở project (màn hình chỉnh sửa) rồi thử lại.")
            time.sleep(2)        # chờ project tải xong
            found = self._editor() or found
            _bring_front(found[0])
        return found[0], found[1], found[2]

    # 2. khóa lớp phủ
    def _rows(self, image: np.ndarray, rows: int) -> tuple[list[int], int, int]:
        """Dò các hàng của timeline chọn đoạn thay: tâm y từng hàng, x bắt đầu và x kết thúc track chính."""
        h, w = image.shape[:2]
        region = image[int(h * 0.5): h - 50, 4: w - 60].astype(np.int16)
        bg = np.median(region[:, -40:].reshape(-1, 3), axis=0)
        busy = (np.abs(region - bg).sum(axis=2) > 45)
        fraction = busy.mean(axis=1)
        bands, start = [], None
        for y, f in enumerate(fraction):
            if f > 0.06 and start is None:
                start = y
            elif f <= 0.06 and start is not None:
                if y - start >= 14:
                    bands.append((start, y))
                start = None
        bands = [band for band in bands if band[1] - band[0] <= 60]
        if not bands:
            raise PublishError("Chưa thấy timeline chọn đoạn thay.")
        top, bottom = bands[-1]                 # hàng dưới cùng = track chính
        pitch = (bottom - top) + 3              # các hàng cao bằng nhau, cách nhau 3–4 px
        offset = int(h * 0.5)
        centers = [(top + bottom) // 2 - pitch * (rows - 1 - i) for i in range(rows)]
        for c in centers:                       # mỗi hàng phải có đoạn nào đó
            if c < 0 or fraction[c] < 0.03:
                raise PublishError(f"Timeline không khớp {rows} track ảnh/video của project — có thể đang mở nhầm project.")
        main = busy[top:bottom].any(axis=0)
        xs = np.flatnonzero(main)
        return [offset + c for c in centers], 4 + int(xs[0]), 4 + int(xs[-1])

    def lock_overlays(self, hwnd: int, rect: Rect, segments: list[Segment], main_end: float, rows: int) -> np.ndarray:
        area = _visible_part(window_rect(hwnd))
        # đợi timeline hiện đủ (ảnh thu nhỏ tải dần)
        def ready():
            try:
                return self._rows(grab(area), rows)
            except PublishError:
                return None
        try:
            self._wait(ready, 20, "timeline chọn đoạn thay")
        except PublishError:
            pass
        time.sleep(1.0)
        image = grab(area)
        self._shot(image, "chon_doan_thay_truoc")
        row_y, x0, x_end = self._rows(image, rows)
        pps = (x_end - x0) / main_end
        if pps <= 1:
            raise PublishError("Không đo được tỉ lệ timeline.")
        self.job.log(f"Timeline: {rows} hàng, {pps:.0f} px/giây.")
        rest = (area.left + x0, area.top + row_y[-1] + 120)  # chỗ trống để chuột không che
        locked, unsure = 0, []
        overlays = [s for s in segments if not s.main]
        for n, seg in enumerate(overlays, 1):
            self._check_stop()
            self.job.step(f"Bước 2/5: khóa lớp phủ {n}/{len(overlays)}")
            left = x0 + seg.start * pps
            width = seg.duration * pps
            # bấm vào ổ khóa ở đầu đoạn (đoạn dài bấm giữa không ăn)
            cx = int(left + min(16, width / 2))
            y = row_y[seg.row]
            box = (slice(y - 6, y + 6), slice(int(left + 3), max(int(left + 4), int(left + width - 3))))
            state = None
            for _ in range(3):
                before = image[box].astype(np.int16).mean()
                click(area.left + cx, area.top + y)
                move(*rest)
                time.sleep(0.35)
                image = grab(area)
                delta = image[box].astype(np.int16).mean() - before
                if delta < -3:          # mờ đi = đã khóa
                    state = "locked"
                    break
                if delta > 3:           # sáng lên = vừa mở khóa đoạn đang khóa sẵn → bấm lại
                    continue
                state = None            # không đổi gì, thử lại
            if state == "locked":
                locked += 1
            else:
                unsure.append(seg)
                self.job.log(f"  ⚠ đoạn {seg.start:.2f}s ở hàng {seg.row + 1} chưa chắc đã khóa, bạn xem lại giúp")
        self.job.log(f"Đã khóa {locked} đoạn lớp phủ; chỉ để {sum(s.main for s in segments)} đoạn track chính cho thay.")
        self._shot(image, "chon_doan_thay_sau")
        return image

    # 3. sang hộp điền tên
    def go_next(self, hwnd: int) -> tuple[int, Rect]:
        area = _visible_part(window_rect(hwnd))
        image = grab(area)
        pos = _find_template(image[image.shape[0] * 3 // 4:], "next_button")
        if pos is None:
            self._shot(image, "khong_thay_next")
            raise PublishError("Không thấy nút \"Next\".")
        click(area.left + pos[0], area.top + image.shape[0] * 3 // 4 + pos[1])
        return self._wait(self._name_dialog, 20, "hộp điền tên mẫu")

    def fill(self, dialog: Rect) -> np.ndarray:
        time.sleep(0.8)
        self.job.log(f"Điền tên: {self.job.name}")
        paste_into(dialog.left + NAME_FIELD[0], dialog.top + NAME_FIELD[1], self.job.name)
        self.job.log("Điền mô tả và hashtag…")
        paste_into(dialog.left + DESCRIBE_FIELD[0], dialog.top + DESCRIBE_FIELD[1], self.job.description)
        # dán hashtag làm CapCut bật danh sách gợi ý che nút Post; gõ thêm dấu cách là đóng
        time.sleep(0.4)
        hotkey(VK_SPACE)
        time.sleep(0.5)
        self._clear_popups(dialog)
        image = grab(dialog)
        self._shot(image, "hop_dien_ten")
        return image

    def press_post(self, hwnd: int, dialog: Rect) -> None:
        current = self._name_dialog()
        if current is None:
            raise PublishError("Hộp điền tên đã đóng, không bấm Post.")
        dialog = current[1]
        _bring_front(current[0])
        self._clear_popups(dialog)
        click(dialog.left + POST_BUTTON[0], dialog.top + POST_BUTTON[1])
        self.job.log("Đã bấm Post, chờ CapCut tải lên…")
        self._wait(lambda: self._name_dialog() is None, 180, "CapCut đăng xong")

    def run(self) -> bool:
        """True nếu đã bấm Post; False nếu người dùng không đồng ý (màn hình đăng để nguyên)."""
        segments, main_end, rows = timeline_segments(self.job.draft_folder)
        self.job.step("Bước 1/5: mở màn hình đăng mẫu trên CapCut…")
        hwnd, rect = self.open_post_screen()
        timeline = None
        if self.job.lock_overlays:
            self.job.step("Bước 2/5: khóa lớp phủ…")
            timeline = self.lock_overlays(hwnd, rect, segments, main_end, rows)
        else:
            self.job.log("Giữ nguyên lựa chọn đoạn thay của CapCut.")
        self.job.step("Bước 3/5: sang hộp điền tên…")
        dialog_hwnd, dialog = self.go_next(hwnd)
        self.job.step("Bước 4/5: điền tên, mô tả, hashtag…")
        form = self.fill(dialog)
        self.job.step("Bước 5/5: chờ bạn xác nhận đăng…")
        if not self.job.confirm(form, timeline, self.job.name):
            self.job.log("Bạn chưa đồng ý đăng: màn hình đăng để nguyên để bạn xem/sửa.")
            return False
        self.job.step("Bước 5/5: bấm Post, chờ CapCut đăng xong…")
        self.press_post(dialog_hwnd, dialog)
        return True
