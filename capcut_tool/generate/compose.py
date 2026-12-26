"""Link động theo beat: dựng project mới từ công thức trên nhạc có độ dài bất kỳ.

Mỗi ảnh (đoạn ô thay) của công thức chia làm ba phần, tính bằng beat của nhạc gốc:

    ảnh 1: [giữa ............ | kết]        start_beat → transition
    ảnh 2: [bùng | giữa ...... | kết]       transition → end_beat
                 loop_start   loop_end

- ĐẦU/BÙNG và KẾT luôn giữ nguyên như công thức.
- GIỮA phát nguyên một lần; nhạc dài hơn thì lặp lại "nhịp cuối" (đơn vị nhịp ngay
  trước phần KẾT) cho tới khi vào KẾT. Nhạc ngắn hơn thì rút GIỮA trước, rồi tới ĐẦU.
- Ảnh, lớp phủ chạy suốt, hiệu ứng dài: chỉ một đoạn, được giãn theo thời gian
  (ĐẦU/KẾT giữ nguyên, GIỮA giãn hoặc co), không nhân bản lớp phủ.
- Nhịp ngắn (nháy, rung theo beat): lặp trên cùng track trong phần GIỮA kéo dài.

Mọi mốc được đổi beat -> giây theo beat thật của nhạc mới, nên hiệu ứng rơi đúng nhịp
kể cả khi nhạc nhanh/chậm khác công thức hoặc tempo không đều.
"""
from __future__ import annotations

import copy
import math
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from ..audio.beats import BeatGrid, detect_beats
from ..capcut.drafts import US
from .retime import _fix_overlaps

EPS = 1e-6
DEFAULT_PERIOD = 4.0        # chu kỳ lặp mặc định: 4 beat (một ô nhịp)
DENSITIES = (1.0,)  # chỉ dùng đúng beat dò được (không gộp đôi / chia đôi)


# ---------------------------------------------------------------- cấu trúc công thức
STRUCTURE_VERSION = 2
DEFAULT_TAIL = 8.0           # số beat KẾT của ảnh cuối giữ nguyên


@dataclass
class Structure:
    """Các mốc chia phần của công thức, tính bằng beat của nhạc gốc.

    transition: chuyển sang ảnh 2. loop_start: hết đoạn bùng (ĐẦU ảnh 2).
    loop_end: bắt đầu KẾT của ảnh 2. intro_unit: số beat KẾT của ảnh 1, cũng là nhịp
    lặp khi chuyển cảnh muộn. unit: nhịp lặp trong GIỮA ảnh 2."""
    transition: float
    loop_start: float
    loop_end: float
    intro_unit: float = DEFAULT_PERIOD
    unit: float = DEFAULT_PERIOD

    def to_dict(self) -> dict:
        data = {k: round(float(v), 4) for k, v in asdict(self).items()}
        data["v"] = STRUCTURE_VERSION
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Structure":
        if data.get("v") != STRUCTURE_VERSION:
            raise ValueError("cấu trúc kiểu cũ")
        return cls(**{k: float(data[k]) for k in ("transition", "loop_start", "loop_end", "intro_unit", "unit")
                      if k in data})


def _slot_segments(formula: dict) -> list[dict]:
    slots = set(formula.get("slots") or [])
    return sorted((s for s in formula["segments"] if s["id"] in slots), key=lambda s: s["start_beat"])


def default_structure(formula: dict) -> Structure:
    """Đoán cấu trúc: chuyển cảnh = chỗ đổi sang ô thay thứ hai; đoạn bùng kéo tới khi các
    hiệu ứng dài bắt đầu ngay tại chuyển cảnh kết thúc; KẾT ảnh 2 giữ 8 beat cuối."""
    start, end = float(formula["start_beat"]), float(formula["end_beat"])
    if "structure" in formula:
        try:
            return clamp_structure(Structure.from_dict(formula["structure"]), formula)
        except (KeyError, TypeError, ValueError):
            pass

    slots = _slot_segments(formula)
    if len(slots) >= 2:
        transition = float(slots[1]["start_beat"])
    else:
        transition = start + round((end - start) / 3)
    transition = min(max(transition, start + 1), end - 1)

    period = DEFAULT_PERIOD
    burst_end = transition
    for s in formula["segments"]:
        if s["track_type"] == "audio":
            continue
        length = s["end_beat"] - s["start_beat"]
        if abs(s["start_beat"] - transition) <= 0.5 and 2 <= length < (end - transition) * 0.8:
            burst_end = max(burst_end, s["end_beat"])
    loop_start = transition + max(1, math.ceil((burst_end - transition - 0.25) / period)) * period
    if loop_start >= end - period:
        loop_start = transition
    loop_end = max(end - DEFAULT_TAIL, loop_start)
    return clamp_structure(Structure(transition, loop_start, loop_end, period, period), formula)


def clamp_structure(st: Structure, formula: dict) -> Structure:
    start, end = float(formula["start_beat"]), float(formula["end_beat"])
    t = min(max(st.transition, start + 0.25), end - 0.25)
    ls = min(max(st.loop_start, t), end)
    le = min(max(st.loop_end, ls), end)
    tail1 = min(max(st.intro_unit, 0.25), t - start)
    unit = min(max(st.unit, 0.25), end - t)
    return Structure(t, ls, le, tail1, unit)


# ---------------------------------------------------------------- nhạc mới
_GRID_CACHE: dict[tuple[str, float], BeatGrid] = {}


def music_grid(path: str | Path) -> BeatGrid:
    """Dò beat (có cache theo đường dẫn + thời gian sửa file)."""
    p = Path(path)
    key = (str(p.resolve()), p.stat().st_mtime)
    if key not in _GRID_CACHE:
        _GRID_CACHE[key] = detect_beats(p)
    return _GRID_CACHE[key]


def grid_from_dict(data: dict) -> BeatGrid:
    return BeatGrid(float(data["tempo"]), np.asarray(data["times"], dtype=float),
                    np.asarray(data.get("strengths") or [1.0] * len(data["times"]), dtype=float))


def apply_density(grid: BeatGrid, density: float) -> BeatGrid:
    if density >= 1.5:
        return grid.scaled(2)
    if density <= 0.75:
        return grid.scaled(0.5)
    return grid


def auto_density(grid: BeatGrid, formula_tempo: float) -> float:
    """Luôn dùng đúng beat dò được (1×)."""
    return 1.0


@dataclass
class BeatPlan:
    """Lựa chọn của người dùng trên nhạc mới. Chỉ số beat theo lưới đã áp mật độ."""
    density: float = 1.0
    offset_ms: float = 0.0          # dời toàn bộ beat sớm/muộn để khớp tai nghe
    start_index: int = 0            # beat của nhạc mới ứng với beat đầu công thức
    transition_index: int = 13      # beat của nhạc mới đặt chuyển cảnh
    end_index: float | None = None  # None: tới hết nhạc
    remove_effects: list[str] = field(default_factory=list)
    intro_unit: float | None = None  # ghi đè độ dài đoạn nhịp lặp trước chuyển cảnh
    loop_period: float | None = None  # ghi đè nhịp lặp trong GIỮA ảnh 2 (beat), None = theo công thức
    tail_beats: float | None = None   # ghi đè số beat KẾT ảnh 2 giữ nguyên
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "BeatPlan":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


def default_plan(formula: dict, grid: BeatGrid, same_music: bool,
                 density: float | None = None, structure: Structure | None = None) -> BeatPlan:
    """Kế hoạch mặc định: chuyển cảnh sau đúng số beat như công thức."""
    st = structure or default_structure(formula)
    start = float(formula["start_beat"])
    if same_music:
        dens = 1.0 if density is None else density
        factor = dens
        return BeatPlan(density=dens, start_index=round(round(start) * factor),
                        transition_index=round(st.transition * factor),
                        end_index=float(formula["end_beat"]) * factor if dens == 1.0 else None)
    dens = auto_density(grid, formula["music"]["tempo"]) if density is None else density
    g = apply_density(grid, dens)
    pick = start - round(start)               # vd -0.25: video bắt đầu trước beat một chút
    first = 0
    while g.to_time(first + pick) < -0.06 and first < len(g.times) - 1:
        first += 1
    intro_beats = round(st.transition - round(start))
    return BeatPlan(density=dens, start_index=first, transition_index=first + intro_beats)


# ---------------------------------------------------------------- ghép các phần
@dataclass
class Piece:
    """Phát đoạn công thức [src_a, src_a + len) tại [out_a, out_b) trên nhạc mới (beat)."""
    out_a: float
    out_b: float
    src_a: float
    part: str

    @property
    def src_b(self) -> float:
        return self.src_a + (self.out_b - self.out_a)


def _cycle(out_a: float, out_b: float, src_a: float, src_b: float, part: str,
           align_end: bool = False) -> list[Piece]:
    """Lặp vòng đoạn nguồn [src_a, src_b) để lấp [out_a, out_b)."""
    length = src_b - src_a
    total = out_b - out_a
    if total <= EPS or length <= EPS:
        return []
    pieces: list[Piece] = []
    pos = out_a
    if align_end:
        # phần lẻ ở đầu, các vòng đủ kết thúc đúng tại out_b
        rem = total - math.floor(total / length + EPS) * length
        if rem > EPS:
            pieces.append(Piece(pos, pos + rem, src_b - rem, part))
            pos += rem
    while out_b - pos > EPS:
        step = min(length, out_b - pos)
        pieces.append(Piece(pos, pos + step, src_a, part))
        pos += step
    return pieces


@dataclass
class Layout:
    """Cách ghép: các mảnh (cho nhịp ngắn) và hàm giãn thời gian (cho đoạn liên tục)."""
    pieces: list[Piece]
    points: list[tuple[float, float]]   # (beat công thức, beat nhạc mới), không giảm
    bounds: list[float]                 # ranh giới các phần, beat công thức
    units: list[tuple[float, float, float]]  # (src_a, src_b, nhịp lặp) từng ảnh
    end: float = 0.0                    # beat kết thúc video trên nhạc mới

    def stretched(self) -> list[tuple[float, float]]:
        """Các vùng công thức bị giãn/co (GIỮA khác độ dài gốc)."""
        out = []
        for (s1, o1), (s2, o2) in zip(self.points, self.points[1:]):
            if abs((o2 - o1) - (s2 - s1)) > 0.05:
                out.append((s1, s2))
        return out

    def unwarp(self, beat: float, side: str = "lo") -> float:
        """beat công thức -> beat nhạc mới. Chỗ bị giãn đột ngột (GIỮA dài 0) có hai giá trị:
        'lo' lấy sớm nhất, 'hi' lấy muộn nhất."""
        pts = self.points
        if beat <= pts[0][0]:
            return pts[0][1] + (beat - pts[0][0])
        if beat >= pts[-1][0]:
            return pts[-1][1] + (beat - pts[-1][0])
        hits = [o for s, o in pts if abs(s - beat) < EPS]
        if hits:
            return min(hits) if side == "lo" else max(hits)
        for (s1, o1), (s2, o2) in zip(pts, pts[1:]):
            if s1 < beat < s2:
                return o1 + (o2 - o1) * (beat - s1) / (s2 - s1)
        return pts[-1][1]

    def unit_at(self, beat: float) -> float:
        for a, b, u in self.units:
            if a - EPS <= beat <= b + EPS:
                return u
        return DEFAULT_PERIOD


def _section(src_a: float, src_b: float, out_a: float, out_b: float, head: float, tail: float,
             unit: float, names: tuple[str, str, str, str]) -> tuple[list[Piece], list[tuple[float, float]]]:
    """Một ảnh: ĐẦU giữ nguyên, GIỮA phát một lần rồi lặp nhịp cuối, KẾT giữ nguyên."""
    n_head, n_mid, n_loop, n_tail = names
    size = src_b - src_a
    length = out_b - out_a
    tail = min(max(tail, 0.0), size)
    head = min(max(head, 0.0), size - tail)
    mid = size - head - tail
    if length <= tail + EPS:                                  # chỉ đủ chỗ cho cuối phần KẾT
        return ([Piece(out_a, out_b, src_b - length, n_tail)],
                [(src_a, out_a), (src_b - length, out_a), (src_b, out_b)])
    tail_out = out_b - tail
    h = min(head, tail_out - out_a)
    pieces: list[Piece] = []
    if h > EPS:
        pieces.append(Piece(out_a, out_a + h, src_a, n_head))
    room = tail_out - out_a - h
    if room <= mid + EPS:                                     # nhạc ngắn: rút GIỮA
        if room > EPS:
            pieces.append(Piece(out_a + h, tail_out, src_a + head, n_mid))
    else:                                                     # nhạc dài: lặp nhịp ngay trước KẾT
        if mid > EPS:
            pieces.append(Piece(out_a + h, out_a + h + mid, src_a + head, n_mid))
        u = min(max(unit, 0.25), src_b - tail - src_a)
        pieces += _cycle(out_a + h + mid, tail_out, src_b - tail - u, src_b - tail, n_loop, align_end=True)
    if tail > EPS:
        pieces.append(Piece(tail_out, out_b, src_b - tail, n_tail))
    points = [(src_a, out_a), (src_a + h, out_a + h), (src_b - tail, tail_out), (src_b, out_b)]
    return pieces, points


def plan_layout(formula: dict, st: Structure, plan: BeatPlan, end_beat_out: float) -> Layout:
    s0, end = float(formula["start_beat"]), float(formula["end_beat"])
    pick = s0 - round(s0)
    m0 = plan.start_index + pick
    mt = float(plan.transition_index)
    me = float(end_beat_out)
    if mt <= m0 + 0.25:
        raise ValueError("Beat chuyển cảnh phải nằm sau beat bắt đầu")
    if me <= mt + 0.25:
        raise ValueError("Nhạc kết thúc trước hoặc ngay tại beat chuyển cảnh, hãy chọn chuyển cảnh sớm hơn")

    tail1 = min(max(plan.intro_unit or st.intro_unit, 0.25), st.transition - s0)
    p1, pts1 = _section(s0, st.transition, m0, mt, 0.0, tail1, tail1,
                        ("ảnh 1", "ảnh 1", "lặp nhịp ảnh 1", "kết ảnh 1"))

    head2 = st.loop_start - st.transition
    tail2 = end - st.loop_end if plan.tail_beats is None else plan.tail_beats
    tail2 = min(max(tail2, 0.0), end - st.transition - head2)
    unit2 = plan.loop_period or st.unit
    # KẾT đặt cuối nhạc nhưng giữ đúng pha beat của công thức (lố cuối nhạc < 1 beat thì bị cắt)
    # KẾT giữ trọn và đúng pha beat của công thức: video có thể dừng sớm hơn cuối nhạc < 1 beat
    out_end = me
    shift = ((me - mt) - (end - st.transition)) % 1.0
    if EPS < shift < 1 - EPS and me - shift > mt + 0.25:
        out_end = me - shift
    p2, pts2 = _section(st.transition, end, mt, out_end, head2, tail2, unit2,
                        ("bùng ảnh 2", "giữa ảnh 2", "lặp nhịp ảnh 2", "kết ảnh 2"))
    bounds = sorted({s0, st.transition - tail1, st.transition, st.loop_start, end - tail2, end})
    units = [(s0, st.transition, tail1), (st.transition, end, unit2)]
    return Layout(p1 + p2, pts1 + pts2[1:], bounds, units, out_end)


def plan_pieces(formula: dict, st: Structure, plan: BeatPlan, end_beat_out: float) -> list[Piece]:
    return plan_layout(formula, st, plan, end_beat_out).pieces


# ---------------------------------------------------------------- dựng content
@dataclass
class ComposeResult:
    duration: int               # micro giây
    music_start_s: float
    tempo: float
    pieces: list[Piece]
    kept_slots: list[str]
    removed: list[str]
    beats_us: list[int]         # beat của nhạc mới (micro giây trong file nhạc), để ghi vào CapCut
    checks: list[str] = field(default_factory=list)  # kết quả tự kiểm tra so với khung gốc


class _Clock:
    """beat (lưới nhạc mới) -> micro giây trên timeline mới, làm tròn khung hình."""

    def __init__(self, grid: BeatGrid, start_beat: float, offset_s: float, fps: float, end_beat: float,
                 music_duration_s: float):
        self.grid = grid
        self.offset_s = offset_s
        self.fps = fps or 30.0
        self.music_start_s = max(grid.to_time(start_beat) + offset_s, 0.0)
        end_s = min(grid.to_time(end_beat) + offset_s, music_duration_s)
        self.duration = self.frame(end_s - self.music_start_s)
        if self.duration <= 0:
            raise ValueError("Đoạn nhạc được chọn quá ngắn")

    def frame(self, seconds: float) -> int:
        return round(round(seconds * self.fps) * US / self.fps)

    @property
    def frame_us(self) -> int:
        return round(US / self.fps)

    def at(self, beat: float) -> int:
        t = self.frame(self.grid.to_time(beat) + self.offset_s - self.music_start_s)
        return min(max(t, 0), self.duration)

    def period_us(self, beat: float) -> float:
        return (self.grid.to_time(beat + 1) - self.grid.to_time(beat)) * US


def _index(content: dict) -> dict[str, tuple[str, dict]]:
    out = {}
    for category, items in content["materials"].items():
        if isinstance(items, list):
            for m in items:
                if isinstance(m, dict) and "id" in m:
                    out[m["id"]] = (category, m)
    return out


def _new_id() -> str:
    return str(uuid.uuid4()).upper()


def _clone_segment(seg: dict, index: dict, content: dict) -> tuple[dict, dict[str, str]]:
    """Nhân bản đoạn và mọi material nó dùng (mỗi đoạn CapCut có material riêng)."""
    new = copy.deepcopy(seg)
    new["id"] = _new_id()
    mapping: dict[str, str] = {}
    for old in [seg["material_id"], *seg.get("extra_material_refs", [])]:
        if old not in index:
            continue
        category, mat = index[old]
        clone = copy.deepcopy(mat)
        clone["id"] = _new_id()
        content["materials"][category].append(clone)
        index[clone["id"]] = (category, clone)
        mapping[old] = clone["id"]
    new["material_id"] = mapping.get(seg["material_id"], seg["material_id"])
    new["extra_material_refs"] = [mapping.get(r, r) for r in seg.get("extra_material_refs", [])]
    for kf in new.get("common_keyframes", []):
        kf["id"] = str(uuid.uuid4())
        for item in kf.get("keyframe_list", []):
            item["id"] = _new_id()
    return new, mapping


@dataclass
class _Sub:
    out_a: float
    out_b: float
    src_a: float
    src_b: float


def _subs(f: dict, pieces: list[Piece]) -> list[list[_Sub]]:
    """Các lần xuất hiện của đoạn công thức f trên timeline mới, đã gộp phần liền nhau."""
    a0, b0 = f["start_beat"], f["end_beat"]
    point = b0 - a0 < EPS
    found: list[_Sub] = []
    for p in pieces:
        if point:
            if p.src_a - EPS <= a0 < p.src_b - EPS:
                o = p.out_a + (a0 - p.src_a)
                found.append(_Sub(o, o, a0, a0))
            continue
        a, b = max(a0, p.src_a), min(b0, p.src_b)
        if b - a > EPS:
            found.append(_Sub(p.out_a + (a - p.src_a), p.out_a + (b - p.src_a), a, b))
    is_video = f.get("material_type") == "video"
    groups: list[list[_Sub]] = []
    for s in found:
        if groups and not point:
            last = groups[-1][-1]
            joined = abs(last.out_b - s.out_a) < EPS
            if joined and (not is_video or abs(last.src_b - s.src_a) < EPS):
                groups[-1].append(s)
                continue
        groups.append([s])
    return groups


def _interp(items: list[tuple[float, dict]], beat: float) -> list[float]:
    """Giá trị keyframe tại beat (nội suy tuyến tính, ngoài vùng thì giữ giá trị biên)."""
    if beat <= items[0][0]:
        return list(items[0][1].get("values", []))
    if beat >= items[-1][0]:
        return list(items[-1][1].get("values", []))
    for (b1, k1), (b2, k2) in zip(items, items[1:]):
        if b1 <= beat <= b2:
            v1, v2 = k1.get("values", []), k2.get("values", [])
            if len(v1) != len(v2) or b2 - b1 < EPS:
                return list(v1)
            r = (beat - b1) / (b2 - b1)
            return [x + (y - x) * r for x, y in zip(v1, v2)]
    return list(items[-1][1].get("values", []))


def _kf_items(kf: dict, fk: dict) -> list[tuple[float, dict]]:
    return sorted(zip(fk["beats"], kf.get("keyframe_list", [])), key=lambda x: x[0])


def _kf_put(out: dict[int, dict], template: dict, t: int, values: list[float] | None = None) -> None:
    item = copy.deepcopy(template)
    item["id"] = _new_id()
    if values is not None:
        item["values"] = values
    item["time_offset"] = t
    out[t] = item


def _kf_by_pieces(items, group: list[_Sub], clock: _Clock, start_us: int, dur: int) -> list[dict]:
    """Keyframe đi theo các mảnh: phần giữ nguyên chạy y gốc, phần lặp lặp lại nhịp."""
    out: dict[int, dict] = {}

    def at(beat_out: float) -> int:
        return min(max(clock.at(beat_out) - start_us, 0), dur)

    for sub in group:
        span = sub.src_b - sub.src_a
        scale = (sub.out_b - sub.out_a) / span if span > EPS else 1.0
        _kf_put(out, items[0][1], at(sub.out_a), _interp(items, sub.src_a))
        for beat, item in items:
            if sub.src_a < beat < sub.src_b:
                _kf_put(out, item, at(sub.out_a + (beat - sub.src_a) * scale))
        _kf_put(out, items[-1][1], at(sub.out_b), _interp(items, sub.src_b))
    return [out[t] for t in sorted(out)]


def _kf_by_warp(items, layout: "Layout", clock: _Clock, start_us: int, dur: int) -> list[dict]:
    """Keyframe giãn theo thời gian: chuyển động chậm (zoom dài) kéo đều ra, không chạy lại."""
    out: dict[int, dict] = {}
    over = None
    for beat, item in items:
        for side in ("lo", "hi"):
            t = clock.at(layout.unwarp(beat, side)) - start_us
            if t > dur:
                if over is None:
                    over = item
                continue
            _kf_put(out, item, max(t, 0))
    if over is not None and dur not in out:
        _kf_put(out, over, dur)
    return [out[t] for t in sorted(out)]


def _is_fast(beats: list[float], layout: "Layout", unit: float) -> bool:
    """Keyframe dày (rung, giật) trong vùng bị giãn: phải lặp theo nhịp, không được kéo chậm."""
    for a, b in layout.stretched():
        inside = sorted(x for x in beats if a - EPS <= x <= b + EPS)
        if any(y - x <= unit + EPS for x, y in zip(inside, inside[1:])):
            return True
    return False


def _keyframes(seg: dict, f: dict, group: list[_Sub], clock: _Clock, start_us: int, dur: int) -> None:
    for kf, fk in zip(seg.get("common_keyframes", []), f.get("keyframes", [])):
        items = _kf_items(kf, fk)
        if items:
            kf["keyframe_list"] = _kf_by_pieces(items, group, clock, start_us, dur)


def _animations(seg: dict, f: dict, index: dict, clock: _Clock, out_start: float, dur: int,
                first: bool = True, last: bool = True) -> None:
    beats = {a["anim_id"]: a["end_beat"] - a["start_beat"] for a in f.get("animations", [])}
    # hiệu ứng out bắt đầu cách cuối đoạn bao nhiêu nhịp trong khung gốc
    leads = {a["anim_id"]: f["end_beat"] - a["start_beat"] for a in f.get("animations", []) if "end_beat" in f}
    period = clock.period_us(out_start)
    for ref in seg.get("extra_material_refs", []):
        category, mat = index.get(ref, ("", {}))
        if category != "material_animations":
            continue
        for a in mat.get("animations", []):
            kind = a.get("type")
            length = beats.get(a.get("id"))
            adur = round(length * period) if length is not None else a.get("duration", 0)
            if kind == "in":
                adur = min(max(adur, 0), dur)
                a["start"], a["duration"] = 0, adur if first else 0
            elif kind == "out":
                if not last:
                    a["start"], a["duration"] = dur, 0
                    continue
                # Giữ đúng chỗ bắt đầu như khung gốc, kể cả khi hiệu ứng dài quá cuối đoạn: có hiệu ứng
                # (vd "Rõ dần mờ") ở đoạn cuối làm ảnh rõ lại, khung gốc chỉ cho chạy tới khoảng 75%.
                lead = leads.get(a.get("id"))
                visible = round(lead * period) if lead is not None else adur
                visible = min(max(visible, 0), dur)
                # luôn kéo quá cuối đoạn ít nhất 2 khung: hết hiệu ứng trước cuối đoạn thì CapCut hiện lại ảnh
                a["start"] = dur - visible
                a["duration"] = max(adur, visible + 2 * clock.frame_us)
            else:                                   # group / loop: phủ hết đoạn
                a["start"], a["duration"] = 0, dur


def _source(seg: dict, mat: dict, f: dict, group: list[_Sub], formula_time, dur: int) -> None:
    src = seg.get("source_timerange")
    if not src:
        return
    speed = seg.get("speed") or 1.0
    need = round(dur * speed)
    if mat.get("type") == "video":
        offset = (formula_time(group[0].src_a) - formula_time(f["start_beat"])) * speed
        start = src.get("start", 0) + round(offset)
        available = mat.get("duration") or need
        src["start"] = max(0, min(start, available - need))
    elif mat.get("type") == "photo":
        src["start"] = 0
    src["duration"] = need


def _formula_clock(formula: dict, content: dict):
    """beat công thức -> micro giây trên timeline gốc (để tính điểm bắt đầu trong clip)."""
    grid = grid_from_dict(formula["beat_grid"])
    music = next((s for t in content["tracks"] for s in t["segments"]
                  if s["id"] == formula["music"]["segment_id"]), None)
    music_start = music["target_timerange"]["start"] if music else 0
    src0 = formula["music"].get("source_start_s", 0.0)
    speed = formula["music"].get("speed") or 1.0
    return lambda b: music_start + (grid.to_time(b) - src0) / speed * US


def _matches(name: str, removed: list[str]) -> bool:
    low = (name or "").strip().lower()
    return any(r and r.strip().lower() == low for r in removed)


def _transition(seg: dict, f: dict, index: dict, clock: _Clock, out_end: float, dur: int) -> None:
    if "transition" not in f:
        return
    tr_id = next((r for r in seg.get("extra_material_refs", []) if index.get(r, ("", {}))[0] == "transitions"), None)
    if tr_id:
        index[tr_id][1]["duration"] = min(round(f["transition"]["beats"] * clock.period_us(out_end)), dur)


def _is_continuous(f: dict, layout: Layout) -> bool:
    """Ảnh/lớp phủ dài hơn một nhịp lặp: một đoạn duy nhất, không nhân bản theo nhịp.
    Hiệu ứng luôn giữ đúng độ dài gốc (đi theo mảnh), không bị kéo giãn."""
    if f["track_type"] == "effect":
        return False
    a, b = f["start_beat"], f["end_beat"]
    return b - a > layout.unit_at((a + b) / 2) + EPS


def _set_speed(seg: dict, index: dict, speed: float) -> None:
    seg["speed"] = speed
    for ref in seg.get("extra_material_refs", []):
        category, mat = index.get(ref, ("", {}))
        if category == "speeds":
            mat["speed"] = speed


def _video_chunks(f: dict, layout: Layout) -> list[_Sub]:
    """Video phủ dài: phần giữ nguyên chạy y gốc; phần bị giãn phát lại đoạn đó nhiều lần ở tốc
    độ gần 1x thay vì làm chậm cả clip. Các mảnh liền mạch trong clip được gộp lại."""
    a, b = f["start_beat"], f["end_beat"]
    raw: list[_Sub] = []
    for (s1, o1), (s2, o2) in zip(layout.points, layout.points[1:]):
        lo, hi = max(s1, a), min(s2, b)
        if s2 - s1 < EPS:
            if lo <= hi and o2 - o1 > EPS and raw:      # GIỮA dài 0: lặp lại mảnh trước đó
                prev = raw[-1]
                span = min(prev.src_b - prev.src_a, layout.unit_at(lo))
                n = max(1, round((o2 - o1) / span)) if span > EPS else 1
                step = (o2 - o1) / n
                raw += [_Sub(o1 + k * step, o1 + (k + 1) * step, prev.src_b - span, prev.src_b) for k in range(n)]
            continue
        if hi - lo < EPS:
            continue
        oa, ob = layout.unwarp(lo, "hi"), layout.unwarp(hi, "lo")
        src_len, out_len = hi - lo, ob - oa
        if abs(out_len - src_len) <= 0.05:
            raw.append(_Sub(oa, ob, lo, hi))
            continue
        if out_len < src_len:                 # nhạc ngắn: cắt bớt phần GIỮA của clip, không tua nhanh
            if out_len > 1e-3:
                raw.append(_Sub(oa, ob, lo, lo + out_len))
            continue
        # phát nguyên một lần, phần dư lặp lại đoạn ngay trước KẾT (tối đa 8 beat) để nối liền vào KẾT
        extra = out_len - src_len
        rep = min(src_len, 8.0)
        n = round(extra / rep)
        if n == 0:
            raw.append(_Sub(oa, ob, lo, hi))
            continue
        raw.append(_Sub(oa, oa + src_len, lo, hi))
        step = extra / n
        raw += [_Sub(oa + src_len + k * step, oa + src_len + (k + 1) * step, hi - rep, hi) for k in range(n)]
    merged: list[_Sub] = []
    for c in raw:
        if merged and abs(merged[-1].src_b - c.src_a) < EPS and abs(merged[-1].out_b - c.out_a) < EPS:
            merged[-1] = _Sub(merged[-1].out_a, c.out_b, merged[-1].src_a, c.src_b)
        else:
            merged.append(c)
    return merged


def _place_video_overlay(seg: dict, f: dict, layout: Layout, clock: _Clock, index: dict, content: dict,
                         formula_time) -> list[dict] | None:
    template = copy.deepcopy(seg)
    src0 = template["source_timerange"]
    speed0 = template.get("speed") or 1.0
    chunks = [c for c in _video_chunks(f, layout) if clock.at(c.out_a) < clock.duration]
    if not chunks:
        return None
    made: list[dict] = []
    for i, c in enumerate(chunks):
        target = seg if i == 0 else _clone_segment(template, index, content)[0]
        start_us = clock.at(c.out_a)
        dur = max(min(clock.at(c.out_b), clock.duration) - start_us, clock.frame_us)
        src_start = src0.get("start", 0) + round((formula_time(c.src_a) - formula_time(f["start_beat"])) * speed0)
        src_dur = round((formula_time(c.src_b) - formula_time(c.src_a)) * speed0)
        full = clock.at(c.out_b) - start_us
        if full > dur:                       # bị cắt ở cuối video: bỏ phần cuối clip
            src_dur = round(src_dur * dur / full)
        target["target_timerange"] = {"start": start_us, "duration": dur}
        target["source_timerange"] = {"start": max(src_start, 0), "duration": max(src_dur, 1)}
        new_speed = src_dur / dur
        _set_speed(target, index, speed0 if abs(new_speed - speed0) <= speed0 * 0.002 else round(new_speed, 6))
        for kf, fk in zip(target.get("common_keyframes", []), f.get("keyframes", [])):
            items = _kf_items(kf, fk)
            if items:
                kf["keyframe_list"] = _kf_by_pieces(items, [c], clock, start_us, dur)
        _animations(target, f, index, clock, c.out_a, dur, first=i == 0, last=i == len(chunks) - 1)
        _transition(target, f, index, clock, c.out_b, dur)
        if i:
            made.append(target)
    return made


def _place_continuous(seg: dict, f: dict, layout: Layout, pieces: list[Piece], clock: _Clock, index: dict,
                      formula_time) -> bool:
    """Ảnh/lớp phủ ảnh: một đoạn duy nhất. Chuyển động chậm giãn đều; rung/giật lặp theo nhịp."""
    start_us = clock.at(layout.unwarp(f["start_beat"], "lo"))
    if start_us >= clock.duration:
        return False
    end_us = clock.at(layout.unwarp(f["end_beat"], "hi"))
    dur = max(min(end_us - start_us, clock.duration - start_us), clock.frame_us)
    seg["target_timerange"] = {"start": start_us, "duration": dur}
    mat = index.get(seg["material_id"], ("", {}))[1]
    if seg.get("source_timerange"):
        _source(seg, mat, f, [_Sub(0, 0, f["start_beat"], f["end_beat"])], formula_time, dur)
    group = [sub for g in _subs(f, pieces) for sub in g]
    unit = layout.unit_at((f["start_beat"] + f["end_beat"]) / 2)
    for kf, fk in zip(seg.get("common_keyframes", []), f.get("keyframes", [])):
        items = _kf_items(kf, fk)
        if not items:
            continue
        if group and _is_fast(fk["beats"], layout, unit):
            kf["keyframe_list"] = _kf_by_pieces(items, group, clock, start_us, dur)
        else:
            kf["keyframe_list"] = _kf_by_warp(items, layout, clock, start_us, dur)
    _animations(seg, f, index, clock, layout.unwarp(f["start_beat"]), dur)
    _transition(seg, f, index, clock, layout.unwarp(f["end_beat"], "hi"), dur)
    return True


def compose(content: dict, formula: dict, grid: BeatGrid, music_duration_s: float,
            plan: BeatPlan, structure: Structure | None = None) -> ComposeResult:
    """Sửa trực tiếp content (draft_content.json của project mẫu) theo nhạc mới."""
    st = clamp_structure(structure or default_structure(formula), formula)
    g = apply_density(grid, plan.density)
    end_beat_out = plan.end_index if plan.end_index is not None else g.to_beat(music_duration_s - plan.offset_ms / 1000)
    layout = plan_layout(formula, st, plan, end_beat_out)
    pieces = layout.pieces
    s0 = float(formula["start_beat"])
    clock = _Clock(g, plan.start_index + (s0 - round(s0)), plan.offset_ms / 1000,
                   formula["canvas"].get("fps") or 30.0, layout.end, music_duration_s)

    original = copy.deepcopy(content)
    index = _index(content)
    formula_time = _formula_clock(formula, content)
    by_id = {s["id"]: (ti, s) for ti, t in enumerate(content["tracks"]) for s in t["segments"]}
    missing = [f["id"] for f in formula["segments"] if f["id"] not in by_id]
    if missing:
        raise ValueError(f"Project mẫu đã bị sửa sau khi học, thiếu {len(missing)} đoạn. Hãy học lại công thức.")

    slots = set(formula.get("slots") or [])
    drop: set[str] = set()
    removed: list[str] = []
    new_segments: list[tuple[int, dict]] = []
    for f in formula["segments"]:
        ti, seg = by_id[f["id"]]
        if f["track_type"] == "effect" and _matches(f.get("name", ""), plan.remove_effects):
            drop.add(f["id"])
            removed.append(f.get("name", ""))
            continue
        point = (f["end_beat"] - f["start_beat"] < EPS
                 or seg["target_timerange"]["duration"] <= 2.5 * US / (formula["canvas"].get("fps") or 30.0))
        if not point and (f["id"] in slots or _is_continuous(f, layout)):
            mat = index.get(seg["material_id"], ("", {}))[1]
            if f["id"] not in slots and mat.get("type") == "video" and seg.get("source_timerange"):
                made = _place_video_overlay(seg, f, layout, clock, index, content, formula_time)
                if made is None:
                    drop.add(f["id"])
                else:
                    new_segments += [(ti, m) for m in made]
            elif not _place_continuous(seg, f, layout, pieces, clock, index, formula_time):
                drop.add(f["id"])
            continue
        groups = _subs(f, pieces)
        if not groups:
            drop.add(f["id"])
            continue
        template = copy.deepcopy(seg)  # bản gốc chưa sửa, để nhân bản
        for gi, group in enumerate(groups):
            start_us = clock.at(group[0].out_a)
            if start_us >= clock.duration:
                if gi == 0:
                    drop.add(seg["id"])
                continue
            if gi == 0:
                target = seg
            else:
                target, _ = _clone_segment(template, index, content)
                new_segments.append((ti, target))
            if point:
                # hiệu ứng chớp 1-2 khung hình: giữ đúng độ dài gốc, không co giãn theo beat
                dur = max(template["target_timerange"]["duration"], clock.frame_us)
            else:
                dur = max(clock.at(group[-1].out_b) - start_us, clock.frame_us)
            dur = max(min(dur, clock.duration - start_us), 1)
            target["target_timerange"] = {"start": start_us, "duration": dur}
            mat = index.get(target["material_id"], ("", {}))[1]
            _source(target, mat, f, group, formula_time, dur)
            _keyframes(target, f, group, clock, start_us, dur)
            _animations(target, f, index, clock, group[0].out_a, dur)
            _transition(target, f, index, clock, group[-1].out_b, dur)

    for ti, seg in new_segments:
        content["tracks"][ti]["segments"].append(seg)
    for track in content["tracks"]:
        track["segments"] = [s for s in track["segments"] if s["id"] not in drop]
    _fix_overlaps(content, clock.frame_us)
    content["duration"] = clock.duration

    kept = [sid for sid in formula.get("slots", []) if sid not in drop]
    lo, hi = clock.music_start_s, clock.music_start_s + clock.duration / US
    beats_us = [round((t + plan.offset_ms / 1000) * US) for t in g.times if lo - 0.01 <= t + plan.offset_ms / 1000 <= hi + 0.01]
    from .verify import check_structure
    try:
        checks = check_structure(formula, original, content, layout, clock)
    except Exception as e:  # kiểm tra không được làm hỏng việc tạo project
        checks = [f"⚠ không tự kiểm tra được: {e}"]
    return ComposeResult(clock.duration, clock.music_start_s, g.tempo, pieces, kept, sorted(set(removed)),
                         beats_us, checks)


def write_beat_marks(content: dict, music_segment_id: str, beats_us: list[int]) -> None:
    """Ghi beat đã dò vào điểm beat của đoạn nhạc để thấy vạch beat trong CapCut."""
    seg = next((s for t in content["tracks"] for s in t["segments"] if s["id"] == music_segment_id), None)
    if seg is None:
        return
    for ref in seg.get("extra_material_refs", []):
        for b in content["materials"].get("beats", []):
            if b["id"] == ref:
                b["user_beats"] = list(beats_us)
