"""Mẫu ảnh bìa: các lớp chữ (font, cỡ, màu, viền, bóng, vị trí) lấy từ project CapCut hoặc mẫu mặc định.

Kích thước, độ dày viền, khoảng cách bóng… lưu theo tỷ lệ so với chiều rộng khung (``*_rel``), vị trí
lưu theo tỷ lệ khung (0..1), nên vẽ được ở mọi độ phân giải.

Đổi đơn vị CapCut → pixel: cỡ chữ hiển thị = size × scale × PX_PER_UNIT × (rộng khung / 1080).
PX_PER_UNIT đo từ ảnh bìa do chính CapCut vẽ cho project "BÌA" (font Montserrat còn trong máy):
chữ hoa cao 54,6 px theo tool so với 53 px của CapCut. "Hiệu ứng chữ" có sẵn của CapCut (text_effect)
không vẽ lại được, tool thay bằng bóng đổ / viền gần giống (EFFECT_LOOKS).
"""
from __future__ import annotations

import json
import math
import re
import shutil
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QTransform,
)

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
TEMPLATE_PATH = DATA_DIR / "cover_template.json"
FONTS_DIR = DATA_DIR / "fonts"
COVERS_DIR = DATA_DIR / "covers"

PX_PER_UNIT = 5.15          # pixel cho mỗi đơn vị cỡ chữ CapCut, trên khung rộng 1080
MAX_WIDTH = 0.94            # chữ dài quá thì tự thu nhỏ cho vừa khung
ROLES = {"title1": "Tiêu đề dòng 1", "title2": "Tiêu đề dòng 2", "fixed": "Giữ nguyên chữ", "skip": "Bỏ"}
DEFAULT_HASHTAGS = "#vqpteam"

WIN_FONTS = Path("C:/Windows/Fonts")

# Hiệu ứng chữ của CapCut → kiểu vẽ gần giống (đo từ ảnh bìa CapCut vẽ). Hiệu ứng lạ: thêm bóng đổ nhẹ.
SHADOW_LOOK = dict(shadow_color=(0.0, 0.0, 0.0), shadow_alpha=0.8, shadow_dx_rel=0.005,
                   shadow_dy_rel=0.006, shadow_blur_rel=0.03)
OUTLINE_LOOK = dict(stroke_color=(0.0, 0.0, 0.0), stroke_rel=0.04)
EFFECT_LOOKS = {
    "7535370902406434109": SHADOW_LOOK,    # US LABOR DAY MINIMALIST STYLE: chữ trắng, bóng đen lệch xuống phải
    "7528350137333189941": OUTLINE_LOOK,   # ART EN CHALK M7 - Chalk With Background: viền đen mảnh
}


@dataclass
class Layer:
    role: str                      # title1 | title2 | fixed
    text: str
    font_file: str = ""            # đường dẫn file font; trống = font hệ thống theo font_family
    font_family: str = "Segoe UI"
    size_rel: float = 0.1          # cỡ chữ (pixel) / chiều rộng khung
    color: tuple = (1.0, 1.0, 1.0)
    bold: bool = False
    italic: bool = False
    stroke_color: tuple | None = None
    stroke_rel: float = 0.0        # độ dày viền / cỡ chữ
    shadow_color: tuple | None = None
    shadow_alpha: float = 0.0
    shadow_dx_rel: float = 0.0     # độ lệch bóng / chiều rộng khung
    shadow_dy_rel: float = 0.0
    shadow_blur_rel: float = 0.0   # độ nhòe bóng / cỡ chữ
    letter_spacing: float = 0.0    # theo cỡ chữ
    line_spacing: float = 0.0      # thêm vào chiều cao dòng, theo cỡ chữ
    align: int = 1                 # 0 trái, 1 giữa, 2 phải
    cx: float = 0.5                # tâm lớp chữ, theo tỷ lệ khung
    cy: float = 0.5
    rotation: float = 0.0          # độ, chiều kim đồng hồ

    @classmethod
    def from_dict(cls, d: dict) -> "Layer":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        for k in ("color", "stroke_color", "shadow_color"):
            if known.get(k) is not None:
                known[k] = tuple(known[k])
        return cls(**known)


@dataclass
class CoverTemplate:
    name: str
    layers: list[Layer]
    original: list[Layer] = field(default_factory=list)   # để "Về như mẫu"
    source: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "source": self.source,
                "layers": [asdict(l) for l in self.layers],
                "original": [asdict(l) for l in (self.original or self.layers)]}

    @classmethod
    def from_dict(cls, d: dict) -> "CoverTemplate":
        layers = [Layer.from_dict(x) for x in d.get("layers", [])]
        original = [Layer.from_dict(x) for x in d.get("original", [])] or deepcopy(layers)
        return cls(d.get("name", "Mẫu ảnh bìa"), layers, original, d.get("source", ""))

    def reset(self) -> None:
        self.layers = deepcopy(self.original)


# ---------- mẫu mặc định (theo ảnh tham khảo: 2 dòng tiêu đề đậm + chữ ký "Creator: Quang Phuc") ----------
def default_template() -> CoverTemplate:
    black = str(WIN_FONTS / "seguibl.ttf")
    script = str(WIN_FONTS / "MontereyScript VH.otf")
    shadow = dict(shadow_color=(0.0, 0.0, 0.0), shadow_alpha=0.55, shadow_dx_rel=0.006,
                  shadow_dy_rel=0.008, shadow_blur_rel=0.04)
    layers = [
        Layer("title1", "TÌNH CỜ", black, "Segoe UI Black", 0.155, (1, 1, 1), align=0,
              cx=0.36, cy=0.465, **shadow),
        Layer("title2", "YÊU EM", black, "Segoe UI Black", 0.155, (1.0, 0.42, 0.80), align=2,
              cx=0.66, cy=0.565, **shadow),
        Layer("fixed", "Creator: Quang Phuc", script if Path(script).is_file() else "", "Segoe Script",
              0.10, (1, 1, 1), cx=0.60, cy=0.515, rotation=-6.0,
              shadow_color=(0.0, 0.0, 0.0), shadow_alpha=0.45, shadow_dx_rel=0.003, shadow_dy_rel=0.004,
              shadow_blur_rel=0.05),
    ]
    return CoverTemplate("Mẫu mặc định (Creator: Quang Phuc)", layers, deepcopy(layers), "mặc định")


def load_template() -> CoverTemplate:
    try:
        return CoverTemplate.from_dict(json.loads(TEMPLATE_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, KeyError):
        return default_template()


def save_template(t: CoverTemplate) -> None:
    TEMPLATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    TEMPLATE_PATH.write_text(json.dumps(t.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- nhập từ project CapCut ----------
def _rgb(content: dict | None) -> tuple | None:
    try:
        c = content["content"]["solid"]["color"]
        return tuple(float(x) for x in c[:3])
    except (KeyError, TypeError, IndexError):
        return None


def _keep_font(path: str) -> str:
    """Font trong bộ nhớ đệm của CapCut có thể bị xóa: sao chép sang data/fonts."""
    src = Path(path)
    if not src.is_file():
        return ""
    if "capcut" not in str(src).lower():
        return str(src)
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    folder = re.sub(r"[^\w.-]+", "_", src.parent.name)[:40] or "font"
    target = FONTS_DIR / f"{folder}_{src.name}"
    if not target.is_file():
        shutil.copy2(src, target)
    return str(target)


def read_draft_layers(draft_folder: Path) -> tuple[list[Layer], list[str]]:
    """Các lớp chữ trong project (mỗi chữ một lần), đã đổi sang đơn vị của mẫu ảnh bìa, kèm ghi chú."""
    data = json.loads((Path(draft_folder) / "draft_content.json").read_text(encoding="utf-8"))
    canvas = data.get("canvas_config") or {}
    width = float(canvas.get("width") or 1080)
    texts = {t["id"]: t for t in data.get("materials", {}).get("texts", [])}
    effects = {e["id"]: e for e in data.get("materials", {}).get("effects", []) if isinstance(e, dict) and "id" in e}
    layers, notes, seen = [], [], set()
    for track in data.get("tracks", []):
        for seg in track.get("segments", []):
            mat = texts.get(seg.get("material_id"))
            if not mat:
                continue
            try:
                content = json.loads(mat.get("content") or "{}")
            except ValueError:
                continue
            text = (content.get("text") or "").strip()
            if not text or text in seen:
                continue
            seen.add(text)
            styles = content.get("styles") or [{}]
            st = styles[0]
            clip = seg.get("clip") or {}
            scale = float((clip.get("scale") or {}).get("x") or 1.0)
            size_px = float(st.get("size") or mat.get("font_size") or 10) * scale * PX_PER_UNIT * (width / 1080)
            size_rel = size_px / width
            font_path = (st.get("font") or {}).get("path") or mat.get("font_path") or ""
            kept = _keep_font(font_path)
            if font_path and not kept:
                notes.append(f"không còn file font của \"{text[:20]}\" ({Path(font_path).name}) — dùng font thay thế")
            if len({json.dumps(s.get('fill'), sort_keys=True) for s in styles}) > 1:
                notes.append(f"\"{text[:20]}\" có nhiều màu, tool chỉ lấy màu đầu tiên")
            stroke = (st.get("strokes") or [None])[0]
            shadow = (st.get("shadows") or [None])[0]
            transform = clip.get("transform") or {}
            layer = Layer(
                role="fixed", text=text, font_file=kept, font_family="Segoe UI",
                size_rel=size_rel, color=_rgb(st.get("fill")) or (1.0, 1.0, 1.0),
                bold=bool(st.get("bold")), italic=bool(st.get("italic")),
                letter_spacing=float(mat.get("letter_spacing") or 0.0),
                line_spacing=float(mat.get("line_spacing") or 0.0),
                align=int(mat.get("alignment", 1) if mat.get("alignment") is not None else 1),
                cx=(1 + float(transform.get("x") or 0)) / 2, cy=(1 - float(transform.get("y") or 0)) / 2,
                rotation=float(clip.get("rotation") or 0.0),
            )
            if stroke:
                layer.stroke_color = _rgb(stroke) or (0.0, 0.0, 0.0)
                layer.stroke_rel = float(stroke.get("width") or 0.0) * 0.5
            if shadow:
                dist = float(shadow.get("distance") or 0.0) / 1080
                ang = math.radians(float(shadow.get("angle") or 0.0))
                layer.shadow_color = _rgb(shadow) or (0.0, 0.0, 0.0)
                layer.shadow_alpha = float(shadow.get("alpha") or 0.0)
                layer.shadow_dx_rel = dist * math.cos(ang)
                layer.shadow_dy_rel = -dist * math.sin(ang)
                layer.shadow_blur_rel = float(shadow.get("diffuse") or 0.0)
            text_fx = [effects[r] for r in seg.get("extra_material_refs", [])
                       if r in effects and effects[r].get("type") == "text_effect"]
            if text_fx and not stroke and not shadow:
                fx = text_fx[0]
                look = EFFECT_LOOKS.get(str(fx.get("effect_id") or fx.get("resource_id")))
                if look is None:
                    look = SHADOW_LOOK
                    notes.append(f"\"{text[:20]}\" dùng hiệu ứng chữ \"{fx.get('name')}\" của CapCut — "
                                 "tool không vẽ lại được, thay bằng bóng đổ")
                for k, v in look.items():
                    setattr(layer, k, v)
            layers.append(layer)
    return layers, notes


def guess_roles(layers: list[Layer]) -> None:
    """Chữ có "creator" giữ nguyên; hai chữ to nhất còn lại là tiêu đề dòng 1 (trên) và dòng 2 (dưới)."""
    for l in layers:
        l.role = "fixed"
    candidates = [l for l in layers if "creator" not in l.text.lower()]
    big = sorted(candidates, key=lambda l: l.size_rel, reverse=True)[:2]
    for role, l in zip(("title1", "title2"), sorted(big, key=lambda l: l.cy)):
        l.role = role


# ---------- vẽ ----------
_font_cache: dict[str, str] = {}


def _family(layer: Layer) -> str:
    path = layer.font_file
    if path and Path(path).is_file():
        if path not in _font_cache:
            fid = QFontDatabase.addApplicationFont(path)
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            _font_cache[path] = fams[0] if fams else ""
        if _font_cache[path]:
            return _font_cache[path]
    return layer.font_family or "Segoe UI"


def _qcolor(rgb, alpha: float = 1.0) -> QColor:
    r, g, b = (max(0, min(255, round(float(c) * 255))) for c in rgb)
    return QColor(r, g, b, max(0, min(255, round(alpha * 255))))


def _layer_font(layer: Layer, px: float) -> QFont:
    font = QFont(_family(layer))
    font.setPixelSize(max(1, round(px)))
    font.setBold(layer.bold)
    font.setItalic(layer.italic)
    if layer.letter_spacing:
        font.setLetterSpacing(QFont.AbsoluteSpacing, layer.letter_spacing * px)
    return font


def _layer_path(layer: Layer, text: str, px: float) -> tuple[QPainterPath, QFont, list]:
    """Đường viền chữ (đặt tâm ở gốc tọa độ), font và vị trí từng dòng [(x, y_baseline, dòng)]."""
    font = _layer_font(layer, px)
    metrics = QFontMetricsF(font)
    lines = text.split("\n")
    line_h = metrics.height() * (1 + layer.line_spacing)
    widths = [metrics.horizontalAdvance(ln) for ln in lines]
    block_w = max(widths) if widths else 0
    path = QPainterPath()
    placed = []
    for i, (ln, w) in enumerate(zip(lines, widths)):
        x = {0: 0.0, 2: block_w - w}.get(layer.align, (block_w - w) / 2)
        y = i * line_h + metrics.ascent()
        path.addText(x, y, font, ln)
        placed.append((x, y, ln))
    c = path.boundingRect().center()
    return path.translated(-c), font, [(x - c.x(), y - c.y(), ln) for x, y, ln in placed]


def layer_text(layer: Layer, texts: dict[str, str]) -> str:
    """Tiêu đề lấy chữ bạn nhập (nhập trống = không vẽ); thiếu hẳn khóa thì dùng chữ mẫu."""
    if layer.role in ("title1", "title2"):
        text = texts.get(layer.role)
        return layer.text if text is None else text
    return layer.text


def draw_layers(painter: QPainter, template: CoverTemplate, width: int, height: int,
                texts: dict[str, str]) -> list[QRectF]:
    """Vẽ các lớp chữ lên painter; trả về khung bao (đã xoay) của từng lớp để kéo thả."""
    boxes = []
    for layer in template.layers:
        text = layer_text(layer, texts).strip()
        if not text:
            boxes.append(QRectF())
            continue
        px = layer.size_rel * width
        path, font, lines = _layer_path(layer, text, px)
        if path.boundingRect().width() > MAX_WIDTH * width:      # chữ dài: thu nhỏ cho vừa khung
            px *= MAX_WIDTH * width / path.boundingRect().width()
            path, font, lines = _layer_path(layer, text, px)
        transform = QTransform().translate(layer.cx * width, layer.cy * height).rotate(layer.rotation)
        placed = transform.map(path)
        if layer.shadow_color is not None and layer.shadow_alpha > 0:
            offset = QPointF(layer.shadow_dx_rel * width, layer.shadow_dy_rel * width)
            blur = max(0.0, layer.shadow_blur_rel * px)
            steps = 4 if blur > 1 else 1
            for k in range(steps):        # bóng nhòe giả bằng vài lớp mờ dần
                spread = blur * (k + 1) / steps if steps > 1 else 0
                painter.setPen(QPen(_qcolor(layer.shadow_color, layer.shadow_alpha / steps), spread * 2,
                                    Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin) if spread else Qt.NoPen)
                painter.setBrush(_qcolor(layer.shadow_color, layer.shadow_alpha / steps))
                painter.drawPath(placed.translated(offset))
        if layer.stroke_color is not None and layer.stroke_rel > 0:
            painter.setPen(QPen(_qcolor(layer.stroke_color), layer.stroke_rel * px * 2,
                                Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(placed)
        # chữ chính vẽ bằng drawText để emoji (🔥…) hiện đúng màu
        painter.save()
        painter.setTransform(transform, True)
        painter.setFont(font)
        painter.setPen(_qcolor(layer.color))
        for x, y, ln in lines:
            painter.drawText(QPointF(x, y), ln)
        painter.restore()
        boxes.append(placed.boundingRect())
    return boxes
