"""Ảnh bìa cho mẫu: ảnh nền từ một ảnh/clip + các lớp chữ của mẫu ảnh bìa, ghi thành draft_cover.jpg."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

from ..media import VIDEO_EXT
from .cover_design import COVERS_DIR, CoverTemplate, draw_layers
from .writer import _write_contents

LONG_SIDE = 1920  # như ảnh bìa CapCut tự lưu khi bạn chọn ảnh bìa (1080×1920)


def canvas_size(content: dict | None) -> tuple[int, int]:
    """Kích thước ảnh bìa theo tỷ lệ khung hình của mẫu (mặc định dọc 9:16)."""
    canvas = (content or {}).get("canvas_config") or {}
    w, h = int(canvas.get("width") or 0), int(canvas.get("height") or 0)
    if w <= 0 or h <= 0:
        w, h = 1080, 1920
    scale = LONG_SIDE / max(w, h)
    return max(1, round(w * scale)), max(1, round(h * scale))


def _video_frame(source: Path):
    """Khung nét nhất trong ~4 giây đầu clip, đã khử bớt nhiễu nén (để làm nét không vỡ khối)."""
    import cv2

    cap = cv2.VideoCapture(str(source))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    dur = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / fps * 1000
    stop = min(dur - 100, 4000) if dur > 600 else 0
    best, best_score = None, -1.0
    for t in ([300 + (stop - 300) * k / 11 for k in range(12)] if stop > 300 else [0]):
        cap.set(cv2.CAP_PROP_POS_MSEC, t)
        ok, frame = cap.read()
        if not ok:
            continue
        score = float(cv2.Laplacian(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
        if score > best_score:
            best, best_score = frame, score
    if best is None:
        cap.set(cv2.CAP_PROP_POS_MSEC, 0)
        ok, best = cap.read()
        if not ok:
            best = None
    cap.release()
    if best is None:
        raise ValueError(f"Không đọc được khung hình từ {source.name}")
    best = cv2.fastNlMeansDenoisingColored(best, None, 3, 3, 7, 21)
    return cv2.cvtColor(best, cv2.COLOR_BGR2RGB)


def _load(source: Path) -> QImage:
    if source.suffix.lower() in VIDEO_EXT:
        rgb = np.ascontiguousarray(_video_frame(source))
        return QImage(rgb.data, rgb.shape[1], rgb.shape[0], int(rgb.strides[0]),
                      QImage.Format.Format_RGB888).copy()
    image = QImage(str(source))
    if image.isNull():
        raise ValueError(f"Không mở được ảnh {source.name}")
    return image


def source_size(source: str | Path) -> tuple[int, int] | None:
    """(rộng, cao) của ảnh hoặc clip, không giải mã cả ảnh."""
    source = Path(source)
    if source.suffix.lower() in VIDEO_EXT:
        import cv2

        cap = cv2.VideoCapture(str(source))
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap.release()
        return (w, h) if w and h else None
    from PySide6.QtGui import QImageReader

    size = QImageReader(str(source)).size()
    return (size.width(), size.height()) if size.isValid() else None


def cover_warning(source: str | Path, size: tuple[int, int]) -> str | None:
    """Báo khi ảnh nguồn quá nhỏ so với khung bìa: phải phóng nhiều thì bìa sẽ mờ dù làm nét."""
    dims = source_size(source)
    if not dims:
        return None
    sw, sh = dims
    width, height = size
    scale = max(width / sw, height / sh)
    if scale <= 1.4:
        return None
    crop_w, crop_h = round(width / scale), round(height / scale)
    kind = "clip" if Path(source).suffix.lower() in VIDEO_EXT else "ảnh"
    return (f"{kind} bìa chỉ {sw}×{sh} (phần dùng được {crop_w}×{crop_h}), phải phóng ×{scale:.1f} "
            f"lên {width}×{height} nên bìa sẽ mờ. Nên chọn ảnh gốc từ {width}×{height} trở lên.")


def _to_array(image: QImage) -> np.ndarray:
    """QImage -> mảng RGB (h, w, 3)."""
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    w, h, line = image.width(), image.height(), image.bytesPerLine()
    buf = np.frombuffer(image.constBits(), np.uint8, count=line * h).reshape(h, line)
    return buf[:, : w * 3].reshape(h, w, 3).copy()


def _to_qimage(rgb: np.ndarray) -> QImage:
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()


SHARP_TARGET = 900.0   # độ nét (phương sai Laplacian) của một ảnh bìa rõ, 1080×1920


def fit_sharp(src: QImage, width: int, height: int) -> QImage:
    """Cắt ảnh vừa khung (lấp đầy, căn giữa) rồi làm nét cho ảnh bìa.

    Ảnh bìa bị CapCut nén lại khi đăng, nên ảnh nguồn nhỏ (vd 810×1440 phải phóng lên) hoặc hơi
    mờ sẽ trông nhoè trên điện thoại. Ở đây phóng bằng Lanczos, làm nét theo mức mờ đo được và
    tăng nhẹ tương phản cục bộ; ảnh đã nét thì gần như giữ nguyên."""
    import cv2

    rgb = _to_array(src)
    sh, sw = rgb.shape[:2]
    scale = max(width / sw, height / sh)
    nw, nh = max(width, round(sw * scale)), max(height, round(sh * scale))
    interp = cv2.INTER_LANCZOS4 if scale > 1 else cv2.INTER_AREA
    big = cv2.resize(rgb, (nw, nh), interpolation=interp)
    x0, y0 = (nw - width) // 2, (nh - height) // 2
    out = big[y0:y0 + height, x0:x0 + width]

    gray = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    lack = min(max((SHARP_TARGET - sharp) / SHARP_TARGET, 0.0), 1.0)   # 0 = đã nét, 1 = rất mờ
    if scale > 1.05:
        lack = max(lack, 0.35)
    if lack > 0.02:
        # tương phản cục bộ trên kênh sáng (giữ màu), rồi làm nét hai lớp: chi tiết mịn + đường viền
        lab = cv2.cvtColor(out, cv2.COLOR_RGB2LAB)
        clahe = cv2.createCLAHE(clipLimit=1.2 + 1.0 * lack, tileGridSize=(8, 8))
        lab[:, :, 0] = clahe.apply(lab[:, :, 0])
        out = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
        f = out.astype(np.float32)
        fine = f - cv2.GaussianBlur(f, (0, 0), 1.0)
        edge = f - cv2.GaussianBlur(f, (0, 0), 2.2 * max(scale, 1.0))
        f = f + fine * (0.6 + 0.9 * lack) + edge * (0.25 + 0.5 * lack)
        out = np.clip(f, 0, 255).astype(np.uint8)
    return _to_qimage(out)


def save_jpeg(image: QImage, path: Path, quality: int = 95) -> None:
    """Lưu JPG không giảm mẫu màu (4:4:4) để chữ và viền không bị nhoè màu."""
    from PIL import Image

    Image.fromarray(_to_array(image)).save(str(path), "JPEG", quality=quality, subsampling=0, optimize=True)


def render_cover(source: str | Path, size: tuple[int, int], template: CoverTemplate | None = None,
                 texts: dict[str, str] | None = None) -> tuple[QImage, list]:
    """Cắt ảnh nguồn vừa khung (lấp đầy, căn giữa) rồi vẽ các lớp chữ của mẫu ảnh bìa.

    Trả về (ảnh, khung bao từng lớp chữ)."""
    width, height = size
    src = _load(Path(source))
    image = fit_sharp(src, width, height).convertToFormat(QImage.Format.Format_RGB32)
    boxes: list = []
    if template is not None:
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        boxes = draw_layers(painter, template, width, height, texts or {})
        painter.end()
    return image, boxes


PLACEHOLDER = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##"  # CapCut hiểu là thư mục project


def _web_cover_json(md5: str, size: int, width: int, height: int) -> dict:
    """File thiết kế ảnh bìa của CapCut: một lớp ảnh phủ kín khung (như khi chọn ảnh bìa từ máy)."""
    package = uuid.uuid4().hex
    asset = {"source_path": "", "md5": md5, "size": size, "meta": json.dumps({"source": "graphic"})}
    layout = {"x": 0, "y": 0, "width": width, "height": height, "translate": [0, 0, 0],
              "scale": [1, 1, 1], "rotate": [0, 0, 0], "anchor": [0.5, 0.5]}
    draft = {
        "version": {"major": 1, "minor": 4, "patch": 4}, "flag": 799,
        "header": {"type": "Header", "content_type": "template", "platform": "browser"},
        "templates": [{
            "canvas": {"width_v2": width, "height_v2": height, "unit": "px"},
            "design_size": {"width_v2": width, "height_v2": height, "node_width_v2": width, "node_height_v2": height},
            "layer_group": {"type": "group", "key": "group", "id": 57, "name": "", "visibility": True, "blend_mode": 0,
                            "layout": {**layout, "type": "aspect_fit"}, "child": [
                {"type": "base", "key": "base", "id": 56, "name": "", "blend_mode": 0, "visibility": True,
                 "layout": {**layout, "type": "center", "clip_info": [0, 0, width, height]},
                 "elements": [{"key": "everphoto", "md5": md5, "resource_id": md5, "is_background": False,
                               "alpha": 1, "id": md5, "is_intelligent_cutout": False}],
                 "edit_params": [], "extra": {}, "alpha": 1}]}}],
        "draft_id": package, "draft_title": "Untitled image",
    }
    meta = {"draft": {"id": package, "name": "Untitled image", "type": 5, "duration": 0,
                      "updateTime": int(time.time() * 1000), "size": size, "segmentCount": 0, "version": "1.0.0",
                      "platformSupport": "browser",
                      "canvasInfo": {"width": width, "height": height, "sizeUnit": "px",
                                     "pageInfoList": [{"width": width, "height": height, "unit": "px",
                                                       "page": "cover.jpg", "sizeUnit": "px"}], "pageCount": 1},
                      "coverUrl": "cover.jpg", "cover": "cover.jpg"}}
    return {"packageId": package, "draftAllEverAsserts": [asset], "draftData": json.dumps(draft),
            "materials": {"effects": [], "vimo_effects": [], "brand_resources": [], "template_file_infos": []},
            "packageType": 5, "draftUsedEverAsserts": [asset], "draftMeta": json.dumps(meta)}


def _copy_draft_cover(folder: Path, image_file: Path) -> None:
    """Ghi draft_cover.jpg ở gốc project VÀ trong từng Timelines/<id>/.

    Mở project, CapCut chép các file của timeline đang dùng (Timelines/<id>/) ra gốc; nếu bản trong
    Timelines vẫn là ảnh bìa cũ của khung mẫu thì ảnh bìa mới bị đè, Space/điện thoại nhận ảnh cũ.
    """
    targets = [folder / "draft_cover.jpg"]
    timelines = folder / "Timelines"
    if timelines.is_dir():
        targets += [d / "draft_cover.jpg" for d in timelines.iterdir() if (d / "draft_content.json").exists()]
    for target in targets:
        shutil.copyfile(image_file, target)


def repair_cover(folder: Path) -> bool:
    """Sửa project đã có ảnh bìa (web_cover) nhưng draft_cover.jpg bị ảnh cũ đè. True nếu có sửa."""
    folder = Path(folder)
    try:
        cover = json.loads((folder / "draft_content.json").read_text(encoding="utf-8")).get("cover") or {}
    except (OSError, ValueError):
        return False
    materials = (cover.get("web_cover_info") or {}).get("materials") or [] if cover.get("type") == "web_cover" else []
    if not materials:
        return False
    asset = folder / "Resources" / "cover" / "Asset" / materials[0].get("file_name", "")
    if not asset.is_file():
        return False
    data = asset.read_bytes()
    targets = [folder / "draft_cover.jpg"]
    timelines = folder / "Timelines"
    if timelines.is_dir():
        targets += [d / "draft_cover.jpg" for d in timelines.iterdir() if (d / "draft_content.json").exists()]
    if all(t.is_file() and t.read_bytes() == data for t in targets):
        return False
    _copy_draft_cover(folder, asset)
    return True


def install_cover(folder: Path, image: QImage) -> None:
    """Cài ảnh bìa vào project như khi tự chọn ảnh bìa trong CapCut, để mở/thoát project vẫn giữ.

    Chỉ ghi draft_cover.jpg thì CapCut chụp lại khung hình đầu mỗi lần lưu project; còn khi mục
    "cover" trỏ tới ảnh trong Resources/cover (kiểu web_cover), CapCut dùng ảnh đó.
    """
    folder = Path(folder)
    cover_dir = folder / "Resources" / "cover"
    shutil.rmtree(cover_dir, ignore_errors=True)            # ảnh bìa cũ của khung mẫu (nếu có)
    (cover_dir / "Asset").mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4()}.jpg"
    asset = cover_dir / "Asset" / name
    save_jpeg(image, asset)
    shutil.copy2(asset, cover_dir / "web_cover_origin_img.jpg")
    _copy_draft_cover(folder, asset)
    data = asset.read_bytes()
    md5 = hashlib.md5(data).hexdigest()
    w, h = image.width(), image.height()
    (cover_dir / "web_cover.json").write_text(json.dumps(_web_cover_json(md5, len(data), w, h)), encoding="utf-8")
    cover = {
        "type": "web_cover", "cover_template": None, "cover_draft_id": "", "sub_type": "",
        "web_cover_info": {
            "materials": [{"id": str(uuid.uuid4()).upper(), "path": f"{PLACEHOLDER}/Resources/cover/Asset/{name}",
                           "file_name": name, "md5": md5, "thumbnail_width": w, "thumbnail_height": h,
                           "extra_info": ""}],
            "web_cover_json_path": f"{PLACEHOLDER}/Resources/cover/web_cover.json",
            "origin_image_path": f"{PLACEHOLDER}/Resources/cover/web_cover_origin_img.jpg",
        },
    }
    content = json.loads((folder / "draft_content.json").read_text(encoding="utf-8"))
    content["cover"] = cover
    content["static_cover_image_path"] = f"{PLACEHOLDER}/draft_cover.jpg"
    _write_contents(folder, content)


def write_cover(folder: Path, source: str | Path, content: dict | None,
                template: CoverTemplate | None = None, texts: dict[str, str] | None = None) -> Path:
    """Vẽ ảnh bìa, cài vào project CapCut và lưu bản PNG ở data/covers để đăng."""
    image, _ = render_cover(source, canvas_size(content), template, texts)
    install_cover(Path(folder), image)
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    png = COVERS_DIR / f"{Path(folder).name}.png"
    image.save(str(png), "PNG")
    return png
