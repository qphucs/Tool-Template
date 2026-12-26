"""Ảnh bìa cho mẫu: ảnh nền từ một ảnh/clip + các lớp chữ của mẫu ảnh bìa, ghi thành draft_cover.jpg."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

from ..media import VIDEO_EXT
from .cover_design import COVERS_DIR, CoverTemplate, draw_layers

LONG_SIDE = 1280  # CapCut chỉ dùng ảnh bìa làm hình thu nhỏ, không cần to hơn


def canvas_size(content: dict | None) -> tuple[int, int]:
    """Kích thước ảnh bìa theo tỷ lệ khung hình của mẫu (mặc định dọc 9:16)."""
    canvas = (content or {}).get("canvas_config") or {}
    w, h = int(canvas.get("width") or 0), int(canvas.get("height") or 0)
    if w <= 0 or h <= 0:
        w, h = 1080, 1920
    scale = LONG_SIDE / max(w, h)
    return max(1, round(w * scale)), max(1, round(h * scale))


def _load(source: Path) -> QImage:
    if source.suffix.lower() in VIDEO_EXT:
        import cv2

        cap = cv2.VideoCapture(str(source))
        cap.set(cv2.CAP_PROP_POS_MSEC, 500)
        ok, frame = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_MSEC, 0)
            ok, frame = cap.read()
        cap.release()
        if not ok:
            raise ValueError(f"Không đọc được khung hình từ {source.name}")
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return QImage(rgb.data, rgb.shape[1], rgb.shape[0], int(rgb.strides[0]),
                      QImage.Format.Format_RGB888).copy()
    image = QImage(str(source))
    if image.isNull():
        raise ValueError(f"Không mở được ảnh {source.name}")
    return image


def render_cover(source: str | Path, size: tuple[int, int], template: CoverTemplate | None = None,
                 texts: dict[str, str] | None = None) -> tuple[QImage, list]:
    """Cắt ảnh nguồn vừa khung (lấp đầy, căn giữa) rồi vẽ các lớp chữ của mẫu ảnh bìa.

    Trả về (ảnh, khung bao từng lớp chữ)."""
    width, height = size
    src = _load(Path(source))
    scaled = src.scaled(width, height, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation)
    image = scaled.copy((scaled.width() - width) // 2, (scaled.height() - height) // 2, width, height)
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    boxes: list = []
    if template is not None:
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        boxes = draw_layers(painter, template, width, height, texts or {})
        painter.end()
    return image, boxes


def write_cover(folder: Path, source: str | Path, content: dict | None,
                template: CoverTemplate | None = None, texts: dict[str, str] | None = None) -> Path:
    """Ghi ảnh bìa vào project (đè ảnh bìa của project mẫu) và lưu bản PNG ở data/covers để đăng."""
    image, _ = render_cover(source, canvas_size(content), template, texts)
    target = Path(folder) / "draft_cover.jpg"
    if not image.save(str(target), "JPG", 92):
        raise OSError(f"Không ghi được {target}")
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    png = COVERS_DIR / f"{Path(folder).name}.png"
    image.save(str(png), "PNG")
    return png
