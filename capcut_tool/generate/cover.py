"""Ảnh bìa cho mẫu: vẽ từ một ảnh/clip, tùy chọn chèn chữ, ghi thành draft_cover.jpg của project CapCut."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter

from ..media import VIDEO_EXT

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


def _wrap(text: str, metrics: QFontMetrics, max_width: int, max_lines: int = 3) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        candidate = f"{line} {word}".strip()
        if line and metrics.horizontalAdvance(candidate) > max_width:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines[:max_lines]


def render_cover(source: str | Path, size: tuple[int, int], title: str = "") -> QImage:
    """Cắt ảnh nguồn vừa khung (lấp đầy, căn giữa) và chèn chữ tiêu đề ở phần dưới nếu có."""
    width, height = size
    src = _load(Path(source))
    scaled = src.scaled(width, height, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation)
    image = scaled.copy((scaled.width() - width) // 2, (scaled.height() - height) // 2, width, height)
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    title = " ".join(title.split())[:120]
    if not title:
        return image

    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    shade = QLinearGradient(0, height * 0.45, 0, height)
    shade.setColorAt(0, QColor(0, 0, 0, 0))
    shade.setColorAt(1, QColor(0, 0, 0, 200))
    painter.fillRect(0, 0, width, height, shade)

    margin = round(width * 0.07)
    font = QFont("Segoe UI", 10, QFont.Weight.Bold)
    font.setPixelSize(max(18, round(min(width, height) * 0.085)))
    metrics = QFontMetrics(font)
    lines = _wrap(title, metrics, width - 2 * margin)
    line_h = metrics.height()
    top = height - margin - line_h * len(lines)
    painter.setFont(font)
    for i, line in enumerate(lines):
        rect = QRectF(margin, top + i * line_h, width - 2 * margin, line_h)
        painter.setPen(QColor(0, 0, 0, 160))
        painter.drawText(rect.translated(2, 3), int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), line)
        painter.setPen(QColor("white"))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), line)
    painter.end()
    return image


def write_cover(folder: Path, source: str | Path, content: dict | None, title: str = "") -> Path:
    """Ghi ảnh bìa vào project (đè ảnh bìa của project mẫu đã được sao chép sang)."""
    image = render_cover(source, canvas_size(content), title)
    target = Path(folder) / "draft_cover.jpg"
    if not image.save(str(target), "JPG", 90):
        raise OSError(f"Không ghi được {target}")
    return target
