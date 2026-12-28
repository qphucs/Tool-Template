"""Tự kiểm tra project đầu ra so với khung mẫu gốc.

Hai mức kiểm tra:

- ``check_structure``: chạy ngay sau khi ghép, so timeline đầu ra với project gốc (không cần
  CapCut): phần ĐẦU/KẾT từng ảnh có đúng vị trí, độ dài và animation như công thức không; có thêm
  track/lớp phủ lạ không; ảnh có bị tách đoạn không; video phủ có bị chậm/nhanh quá không.
- ``compare_videos``: khi đã xuất video từ CapCut, so video đầu ra với video khung gốc theo
  beat (độ sáng và độ chuyển động ở đoạn mở đầu và đoạn kết), báo chỗ khác nhau.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from ..audio.beats import detect_beats
from ..media import find_tool

US = 1_000_000
SPEED_OK = (0.9, 1.15)


def _materials(content: dict) -> dict[str, tuple[str, dict]]:
    out = {}
    for category, items in content["materials"].items():
        if isinstance(items, list):
            for m in items:
                if isinstance(m, dict) and "id" in m:
                    out[m["id"]] = (category, m)
    return out


def _key(seg: dict, mats: dict) -> str:
    """Nhận diện "cùng một thứ" giữa bản gốc và bản ra: file của lớp phủ, tên của hiệu ứng."""
    category, m = mats.get(seg["material_id"], ("", {}))
    return f"{category}:{m.get('path') or m.get('name') or m.get('effect_id') or ''}"


def _anims(seg: dict, mats: dict) -> list[str]:
    names = []
    for ref in seg.get("extra_material_refs", []):
        category, m = mats.get(ref, ("", {}))
        if category == "material_animations":
            names += [f"{a.get('type')}:{a.get('id')}" for a in m.get("animations", []) if a.get("duration", 0) > 0]
    return sorted(names)


def check_structure(formula: dict, original: dict, content: dict, layout, clock) -> list[str]:
    """So timeline đầu ra với project gốc. Trả về các dòng báo cáo, dòng lỗi bắt đầu bằng ⚠."""
    lines: list[str] = []
    om, nm = _materials(original), _materials(content)
    slots = list(formula.get("slots") or [])
    fs = {f["id"]: f for f in formula["segments"]}
    tol = clock.frame_us + 1

    # 1. không thêm track, không thêm lớp phủ lạ
    if len(content["tracks"]) != len(original["tracks"]):
        lines.append(f"⚠ số track đổi từ {len(original['tracks'])} thành {len(content['tracks'])}")
    orig_keys = {_key(s, om) for t in original["tracks"] for s in t["segments"] if s["id"] not in slots}
    new_keys = {_key(s, nm) for t in content["tracks"] for s in t["segments"] if s["id"] not in slots}
    extra = {k for k in new_keys - orig_keys if not k.startswith("audios:")}
    lines.append("⚠ có lớp phủ/hiệu ứng không có trong khung gốc: " + ", ".join(sorted(extra))
                 if extra else "✓ không thêm track hay lớp phủ mới")

    # 2. ảnh: mỗi ô thay đúng một đoạn, nối liền, phủ tới hết video
    by_id = {s["id"]: s for t in content["tracks"] for s in t["segments"]}
    kept = [by_id[sid] for sid in slots if sid in by_id]
    ok = len(kept) == len(slots)
    for a, b in zip(kept, kept[1:]):
        if abs(a["target_timerange"]["start"] + a["target_timerange"]["duration"] - b["target_timerange"]["start"]) > tol:
            ok = False
    if kept and abs(kept[-1]["target_timerange"]["start"] + kept[-1]["target_timerange"]["duration"] - content["duration"]) > tol:
        ok = False
    lines.append("✓ mỗi ảnh là một đoạn liền, ảnh cuối chạy tới hết video" if ok
                 else "⚠ ảnh bị hở/thiếu đoạn hoặc không chạy tới hết video")

    # 3. phần giữ nguyên (đầu, kết) khớp vị trí, độ dài, animation với công thức
    orig_by_id = {s["id"]: (ti, s) for ti, t in enumerate(original["tracks"]) for s in t["segments"]}
    new_index: dict[tuple[int, str], list[dict]] = {}
    for ti, t in enumerate(content["tracks"]):
        for s in t["segments"]:
            new_index.setdefault((ti, _key(s, nm)), []).append(s)
    report: dict[str, list[int]] = {}
    misses: dict[str, list[str]] = {}
    for piece in layout.pieces:
        if not any(piece.part.startswith(w) for w in ("kết", "đầu")):
            continue
        total = report.setdefault(piece.part, [0, 0])
        for f in formula["segments"]:
            if f["id"] in slots or f["id"] not in orig_by_id or f.get("track_type") == "audio":
                continue
            a, b = f["start_beat"], f["end_beat"]
            if not (piece.src_a - 1e-6 <= a and b <= piece.src_b + 1e-6):
                continue
            ti, oseg = orig_by_id[f["id"]]
            exp_start = clock.at(piece.out_a + (a - piece.src_a))
            if exp_start >= clock.duration:
                continue
            point = b - a < 1e-6 or oseg["target_timerange"]["duration"] <= 2.5 * clock.frame_us
            exp_dur = (oseg["target_timerange"]["duration"] if point
                       else clock.at(piece.out_a + (b - piece.src_a)) - exp_start)
            exp_dur = min(exp_dur, clock.duration - exp_start)
            total[1] += 1
            want_anims = _anims(oseg, om)
            found = any(abs(s["target_timerange"]["start"] - exp_start) <= tol
                        and abs(s["target_timerange"]["duration"] - exp_dur) <= 2 * tol
                        and _anims(s, nm) == want_anims
                        for s in new_index.get((ti, _key(oseg, om)), []))
            if found:
                total[0] += 1
            else:
                name = f.get("name") or fs.get(f["id"], {}).get("material_type", "")
                misses.setdefault(piece.part, []).append(f"{name[:24]} (beat {a:g})")
    for part, (good, total) in report.items():
        if total == 0:
            continue
        mark = "✓" if good == total else "⚠"
        line = f"{mark} {part}: {good}/{total} lớp phủ/hiệu ứng đúng vị trí, độ dài, animation như công thức"
        if good != total:
            line += " — lệch: " + ", ".join(misses.get(part, [])[:5])
        lines.append(line)

    # 3b. GIỮA từng ảnh: các vòng đủ, liền nhau; phần dư chỉ ở cuối GIỮA
    for sec in getattr(layout, "sections", []):
        if sec.mid_out <= 1e-6 or not sec.part.cycle:
            continue
        n, rem = sec.rounds()
        u = sec.part.unit
        if rem:
            lines.append(f"⚠ giữa ảnh {sec.index}: {n} vòng × {u:g} beat, dư {rem:g} beat ngay trước đoạn kết — "
                         f"muốn đủ vòng thì cho ảnh {sec.index} ngắn đi {rem:g} beat hoặc dài thêm {u - rem:g} beat")
        else:
            lines.append(f"✓ giữa ảnh {sec.index}: {n} vòng × {u:g} beat, lặp đều")

    # 4. animation của ảnh cuối (mờ dần ở kết)
    if kept:
        last_orig = orig_by_id.get(slots[-1], (0, None))[1]
        if last_orig is not None:
            want, got = _anims(last_orig, om), _anims(kept[-1], nm)
            lines.append("✓ ảnh cuối giữ animation kết như công thức" if want == got
                         else "⚠ animation kết của ảnh cuối khác công thức")
        # hiệu ứng out kết thúc trước cuối đoạn → CapCut hiện lại ảnh ở khung cuối
        short = [s for t in content["tracks"] for s in t["segments"]
                 for ref in s.get("extra_material_refs", [])
                 if nm.get(ref, ("", {}))[0] == "material_animations"
                 for a in nm[ref][1].get("animations", [])
                 if a.get("type") == "out" and a.get("duration", 0) > 0
                 and a["start"] + a["duration"] < s["target_timerange"]["duration"]]
        lines.append(f"⚠ {len(short)} hiệu ứng out kết thúc trước cuối đoạn (ảnh sẽ hiện lại ở khung cuối)"
                     if short else "✓ hiệu ứng out chạy tới hết đoạn, không hiện lại ảnh")

    # 5. video phủ không bị chậm/nhanh quá
    speeds = [s.get("speed") or 1.0 for t in content["tracks"] for s in t["segments"]
              if s["id"] not in slots and nm.get(s["material_id"], ("", {}))[1].get("type") == "video"]
    if speeds:
        lo, hi = min(speeds), max(speeds)
        bad = lo < SPEED_OK[0] or hi > SPEED_OK[1]
        lines.append(f"{'⚠' if bad else '✓'} tốc độ video phủ {lo:.2f}–{hi:.2f}x")
    return lines


# ---------------------------------------------------------------- so video đã xuất
def _frames(path: Path, fps: float = 30.0, size: int = 32) -> np.ndarray:
    cmd = [find_tool("ffmpeg"), "-v", "error", "-i", str(path), "-vf", f"fps={fps},scale={size}:{size},format=gray",
           "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, size, size).astype(np.float32) / 255.0


def _curves(path: Path, fps: float = 30.0) -> tuple[np.ndarray, np.ndarray]:
    frames = _frames(path, fps)
    bright = frames.mean(axis=(1, 2))
    motion = np.concatenate([[0.0], np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))])
    return bright, motion


def _sample(curve: np.ndarray, fps: float, times: np.ndarray) -> np.ndarray:
    idx = np.clip(np.round(times * fps).astype(int), 0, len(curve) - 1)
    return curve[idx]


def _beat_times(grid, beats: np.ndarray) -> np.ndarray:
    return np.array([grid.to_time(float(b)) for b in beats])


def _similar(a: np.ndarray, b: np.ndarray) -> float:
    """Độ giống 0..100: vừa cùng mức (chênh lệch trung bình) vừa cùng hình dạng (tương quan)."""
    level = max(0.0, 1.0 - float(np.abs(a - b).mean()) / 0.15)
    shape = 1.0
    if a.std() >= 0.01 and b.std() >= 0.01:
        shape = max(0.0, float(np.corrcoef(a, b)[0, 1]))
    elif max(a.std(), b.std()) >= 0.03:      # một bên có biến đổi rõ, bên kia gần như đứng yên
        shape = 0.3
    return min(level, shape) * 100


def _trend(curve: np.ndarray) -> str:
    half = len(curve) // 2
    first, last = float(curve[:half].mean()), float(curve[-1])
    low = float(curve[half:].min())
    if low < first - 0.03 and last > low + 0.03:
        return "tối rồi sáng lại"
    if last < first - 0.03:
        return "tối/mờ dần"
    if last > first + 0.03:
        return "sáng lên"
    return "giữ độ sáng"


def compare_videos(original: str | Path, output: str | Path, head_beats: float = 4, tail_beats: float = 8,
                   step: float = 0.125, fps: float = 30.0) -> list[str]:
    """So video đầu ra với video khung gốc (cả hai xuất từ CapCut) theo beat của nhạc.

    Đoạn mở đầu so từ beat đầu; đoạn kết so ngược từ cuối video. Mỗi đoạn báo độ giống
    (độ sáng, chuyển động) và xu hướng sáng/tối ở cuối."""
    original, output = Path(original), Path(output)
    lines = [f"So {output.name} với {original.name}:"]
    curves, grids, lengths = [], [], []
    for p in (original, output):
        bright, motion = _curves(p, fps)
        curves.append((bright, motion))
        grids.append(detect_beats(p))
        lengths.append(len(bright) / fps)

    def region(name: str, from_end: bool, beats: float) -> None:
        offs = np.arange(0, beats, step)
        rows = []
        for (bright, motion), grid, length in zip(curves, grids, lengths):
            if from_end:
                end_beat = grid.to_beat(length - 1 / fps)
                times = _beat_times(grid, end_beat - beats + offs)
            else:
                start_beat = grid.to_beat(0.0)
                times = _beat_times(grid, start_beat + offs)
            times = np.clip(times, 0, length - 1 / fps)
            rows.append((_sample(bright, fps, times), _sample(motion, fps, times)))
        (b0, m0), (b1, m1) = rows
        sim_b, sim_m = _similar(b0, b1), _similar(m0, m1)
        mark = "✓" if min(sim_b, sim_m) >= 70 else "⚠"
        line = f"{mark} {name} ({beats:g} beat): giống {sim_b:.0f}% độ sáng, {sim_m:.0f}% chuyển động"
        if from_end:
            t0, t1 = _trend(b0), _trend(b1)
            line += f"; gốc {t0}, đầu ra {t1}"
            if t0 != t1:
                line = "⚠" + line[1:] + " — đoạn kết chưa giống công thức"
        lines.append(line)

    region("đoạn mở đầu", False, head_beats)
    region("đoạn kết", True, tail_beats)
    tempo0, tempo1 = grids[0].tempo, grids[1].tempo
    lines.append(f"  nhạc gốc {tempo0:.0f} BPM, nhạc đầu ra {tempo1:.0f} BPM; video gốc {lengths[0]:.1f}s, đầu ra {lengths[1]:.1f}s")
    return lines
