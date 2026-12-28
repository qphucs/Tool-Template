"""Link động theo beat: dựng project mới từ công thức trên nhạc có độ dài bất kỳ.

Mỗi ảnh (ô thay) của công thức chia làm ba phần, tính bằng beat của nhạc gốc:

    ảnh i: [ĐẦU | GIỮA: vòng | vòng | vòng … | KẾT]
           a  head_end                 tail_start  b

- ĐẦU và KẾT luôn giữ nguyên như công thức.
- GIỮA là các vòng lặp đều nhau (lớp phủ, hiệu ứng nháy theo beat). Nhạc dài hơn thì GIỮA
  chạy hết rồi lặp lại từ đầu GIỮA; nhạc ngắn hơn thì cắt bớt cuối GIỮA. Các vòng luôn xếp
  liền nhau từ đầu GIỮA, phần dư (nếu có) chỉ nằm ở cuối GIỮA, sát trước KẾT.
- Ảnh, lớp phủ chạy suốt, hiệu ứng dài: chỉ một đoạn, được giãn theo thời gian, không nhân bản.
- Chỗ chuyển ảnh do người dùng chọn trên thanh beat (mặc định: đúng số beat như công thức).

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
STRUCTURE_VERSION = 3
SHORT_EVENT = 4.0            # lớp phủ/hiệu ứng ngắn hơn chừng này beat mới được coi là "nhịp" để dò vòng lặp
CYCLE_UNITS = (1.0, 2.0, 3.0, 4.0, 6.0, 8.0)


@dataclass
class Part:
    """Một ảnh của công thức, tính bằng beat của nhạc gốc.

    [a, head_end): ĐẦU, giữ nguyên. [head_end, tail_start): GIỮA, gồm các vòng ``unit`` beat
    lặp đều. [tail_start, b): KẾT, giữ nguyên."""
    a: float
    head_end: float
    tail_start: float
    b: float
    unit: float = DEFAULT_PERIOD
    auto: bool = True            # tool tự đoán (False: người dùng đã chỉnh tay)
    cycle: bool = True           # GIỮA có nhịp lặp đều (False: ảnh không có nhịp, cắt/lặp cả GIỮA)

    @property
    def head(self) -> float:
        return self.head_end - self.a

    @property
    def mid(self) -> float:
        return self.tail_start - self.head_end

    @property
    def tail(self) -> float:
        return self.b - self.tail_start

    def to_dict(self) -> dict:
        return {"a": round(self.a, 4), "head_end": round(self.head_end, 4), "tail_start": round(self.tail_start, 4),
                "b": round(self.b, 4), "unit": round(self.unit, 4), "auto": self.auto, "cycle": self.cycle}


@dataclass
class Structure:
    """Cách chia từng ảnh của công thức thành ĐẦU – GIỮA – KẾT."""
    parts: list[Part]

    @property
    def transitions(self) -> list[float]:
        """Chỗ chuyển ảnh (beat nhạc gốc)."""
        return [p.b for p in self.parts[:-1]]

    def to_dict(self) -> dict:
        return {"v": STRUCTURE_VERSION, "parts": [p.to_dict() for p in self.parts]}

    @classmethod
    def from_dict(cls, data: dict) -> "Structure":
        if data.get("v") != STRUCTURE_VERSION:
            raise ValueError("cấu trúc kiểu cũ")
        return cls([Part(float(p["a"]), float(p["head_end"]), float(p["tail_start"]), float(p["b"]),
                         float(p.get("unit", DEFAULT_PERIOD)), bool(p.get("auto", True)), bool(p.get("cycle", True)))
                    for p in data["parts"]])


def _slot_segments(formula: dict) -> list[dict]:
    slots = set(formula.get("slots") or [])
    return sorted((s for s in formula["segments"] if s["id"] in slots), key=lambda s: s["start_beat"])


def photo_bounds(formula: dict) -> list[tuple[float, float]]:
    """Khoảng beat của từng ảnh (ô thay): ảnh đầu từ đầu công thức, ảnh cuối tới hết công thức."""
    start, end = float(formula["start_beat"]), float(formula["end_beat"])
    cuts = sorted({float(s["start_beat"]) for s in _slot_segments(formula)} - {start})
    cuts = [c for c in cuts if start + 0.25 <= c <= end - 0.25]
    edges = [start, *cuts, end]
    return list(zip(edges, edges[1:]))


def _events(formula: dict, a: float, b: float) -> list[tuple[float, tuple]]:
    """Các lớp phủ/hiệu ứng ngắn bắt đầu trong [a, b): (beat bắt đầu, dấu nhận diện).
    Hiệu ứng nhận theo tên (hay được đổi qua lại giữa các track), lớp phủ theo track."""
    slots = set(formula.get("slots") or [])
    out = []
    for s in formula["segments"]:
        if s["id"] in slots or s.get("track_type") == "audio":
            continue
        length = s["end_beat"] - s["start_beat"]
        if length > SHORT_EVENT + EPS or not (a - EPS <= s["start_beat"] < b - EPS):
            continue
        sig = ("fx", s.get("name", "")) if s.get("track_type") == "effect" else ("layer", s["track"])
        out.append((float(s["start_beat"]), sig))
    return out


def _similar(x: list[tuple[float, tuple]], y: list[tuple[float, tuple]], tol: float = 0.3) -> float:
    """Độ giống hai vòng (0..1): tỉ lệ lớp phủ/hiệu ứng có cặp cùng loại, lệch không quá tol beat."""
    if not x and not y:
        return 1.0
    used = [False] * len(y)
    hits = 0
    for off, sig in x:
        best, k = tol + EPS, -1
        for n, (off2, sig2) in enumerate(y):
            if not used[n] and sig2 == sig and abs(off2 - off) <= best:
                best, k = abs(off2 - off), n
        if k >= 0:
            used[k] = True
            hits += 1
    return 2 * hits / (len(x) + len(y))


def _cycle_runs(events, a: float, b: float, u: float, threshold: float):
    """Các chuỗi vòng liền nhau giống nhau: (độ phủ, có neo, bắt đầu, kết thúc). Có neo = vòng nào
    cũng mở đầu bằng cùng một lớp phủ/hiệu ứng ngay đầu vòng (vd video phủ mỗi 4 beat)."""
    base = math.ceil(a - EPS)            # vòng luôn bắt đầu đúng beat (số nguyên)
    for ph in range(int(u)):
        s0 = float(base + ph)
        cycles = []
        k = 0
        while s0 + (k + 1) * u <= b + EPS:
            lo, hi = s0 + k * u, s0 + (k + 1) * u
            cycles.append([(s - lo, sig) for s, sig in events if lo - EPS <= s < hi - EPS])
            k += 1
        i = 0
        while i < len(cycles):
            j = i
            while (cycles[i] and j + 1 < len(cycles) and _similar(cycles[j + 1], cycles[j]) >= threshold
                   and _similar(cycles[j + 1], cycles[i]) >= threshold - 0.1):
                j += 1
            if cycles[i] and j > i:
                # neo: thứ chỉ xuất hiện một lần mỗi vòng và luôn ở ngay đầu vòng
                heads = [{sig for off, sig in c if off <= 0.3 and sum(1 for _, x in c if x == sig) == 1}
                         for c in cycles[i:j + 1]]
                anchored = bool(set.intersection(*heads))
                yield (j - i + 1) * u, anchored, s0 + i * u, s0 + (j + 1) * u
            i = j + 1


def find_cycles(formula: dict, a: float, b: float) -> tuple[float, float, float] | None:
    """Tìm đoạn dài nhất trong [a, b) mà lớp phủ/hiệu ứng lặp lại (gần) y hệt nhau theo từng vòng.
    Ưu tiên vòng có neo (vd video phủ đầu mỗi vòng), giống hệt nhau; edit tay lệch chút thì nới
    dần độ giống. Không cắt ngang hiệu ứng dài mở màn / khép lại ảnh.
    Trả về (bắt đầu, kết thúc, độ dài một vòng) hoặc None nếu ảnh không có nhịp lặp."""
    events = _events(formula, a, b)
    if len(events) < 2:
        return None
    opening, closing = _long_edges(formula, a, b)
    best = None
    for weight, threshold in ((1.0, 1.0), (0.9, 0.95), (0.8, 0.9)):
        for u in CYCLE_UNITS:
            for cover, anchored, lo, hi in _cycle_runs(events, a, b, u, threshold):
                lo, hi = _fit_edges(lo, hi, u, opening, closing)
                if hi - lo < 2.0 - EPS or hi - lo < u - EPS:
                    continue
                cand = (anchored, (hi - lo) * weight, -u, lo, hi)
                if best is None or cand[:3] > best[:3]:
                    best = cand
    if best is None:
        return None
    return best[3], best[4], -best[2]


def _fit_edges(lo: float, hi: float, u: float, opening: float, closing: float) -> tuple[float, float]:
    """Bỏ các vòng đầu/cuối còn dính hiệu ứng dài mở màn/khép ảnh (giữ ít nhất một vòng)."""
    if opening > lo + EPS:
        lo2 = lo + math.ceil((opening - lo) / u - EPS) * u
        if lo2 <= hi - u + EPS:
            lo = lo2
    if closing < hi - EPS:
        hi2 = hi - math.ceil((hi - closing) / u - EPS) * u
        if hi2 >= lo + u - EPS:
            hi = hi2
    return lo, hi


def _long_edges(formula: dict, a: float, b: float) -> tuple[float, float]:
    """Hiệu ứng/lớp phủ dài mở màn ảnh (bắt đầu ngay đầu ảnh) và khép ảnh (kết thúc ngay cuối ảnh):
    trả về (beat hết hiệu ứng mở màn muộn nhất, beat bắt đầu hiệu ứng khép sớm nhất)."""
    slots = set(formula.get("slots") or [])
    size = b - a
    opening, closing = a, b
    for s in formula["segments"]:
        if s["id"] in slots or s.get("track_type") == "audio":
            continue
        x, y = float(s["start_beat"]), float(s["end_beat"])
        if not (2.0 <= y - x < 0.8 * size):
            continue
        if abs(x - a) <= 0.5 and y < b - EPS:
            opening = max(opening, y)
        if abs(y - b) <= 0.5 and x > a + EPS:
            closing = min(closing, x)
    return opening, closing


def detect_part(formula: dict, a: float, b: float) -> Part:
    """Đoán ĐẦU – GIỮA – KẾT của một ảnh: GIỮA là đoạn lặp đều dài nhất, không cắt ngang
    hiệu ứng dài mở màn / khép lại ảnh."""
    found = find_cycles(formula, a, b)
    if found:
        lo, hi, u = found
        return Part(a, lo, hi, b, u)
    # ảnh không có nhịp lặp: giữ 4 beat đầu và 4 beat cuối, phần còn lại là GIỮA
    size = b - a
    keep = min(DEFAULT_PERIOD, size / 3)
    head_end = max(a, min(float(round(a + keep)), b))
    tail_start = max(head_end, min(float(round(b - keep)), b))
    return Part(a, head_end, tail_start, b, DEFAULT_PERIOD, cycle=False)


def detect_structure(formula: dict) -> Structure:
    return Structure([detect_part(formula, a, b) for a, b in photo_bounds(formula)])


def default_structure(formula: dict) -> Structure:
    """Cấu trúc đã lưu trong công thức (nếu còn khớp các ảnh), không thì tự đoán."""
    if "structure" in formula:
        try:
            st = Structure.from_dict(formula["structure"])
            bounds = photo_bounds(formula)
            if len(st.parts) == len(bounds) and all(abs(p.a - a) < 1e-3 and abs(p.b - b) < 1e-3
                                                    for p, (a, b) in zip(st.parts, bounds)):
                return clamp_structure(st, formula)
        except (KeyError, TypeError, ValueError):
            pass
    return detect_structure(formula)


def clamp_structure(st: Structure, formula: dict) -> Structure:
    parts = []
    for p in st.parts:
        h = min(max(p.head_end, p.a), p.b)
        t = min(max(p.tail_start, h), p.b)
        parts.append(Part(p.a, h, t, p.b, min(max(p.unit, 0.25), 64.0), p.auto, p.cycle))
    return Structure(parts)


def describe_structure(st: Structure) -> list[str]:
    """Mỗi ảnh một dòng: đầu, giữa (bao nhiêu vòng), kết."""
    lines = []
    for i, p in enumerate(st.parts, 1):
        n = p.mid / p.unit if p.unit > EPS else 0
        if p.mid <= EPS:
            rounds = "không có"
        elif p.cycle:
            rounds = f"{n:g} vòng × {p.unit:g} beat"
        else:
            rounds = "không có nhịp lặp"
        lines.append(f"Ảnh {i}: đầu {p.head:g} beat · giữa {p.mid:g} beat ({rounds}) · kết {p.tail:g} beat"
                     + ("" if p.auto else " (đã chỉnh tay)"))
    return lines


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
    transition_index: int = 13      # beat của nhạc mới chuyển sang ảnh 2 (= transitions[0])
    end_index: float | None = None  # None: tới hết nhạc
    remove_effects: list[str] = field(default_factory=list)
    intro_unit: float | None = None  # (cũ, không còn dùng)
    loop_period: float | None = None  # (cũ, không còn dùng)
    tail_beats: float | None = None   # ghi đè số beat KẾT của ảnh cuối
    note: str = ""
    transitions: list[int] = field(default_factory=list)  # beat chuyển sang ảnh 2, 3, … (nhạc mới)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "BeatPlan":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


def plan_transitions(plan: BeatPlan, st: Structure) -> list[int]:
    """Beat chuyển ảnh trên nhạc mới. Thiếu thì suy ra từ chuyển cảnh đầu và độ dài từng ảnh trong công thức."""
    n = len(st.parts) - 1
    if n <= 0:
        return []
    if len(plan.transitions) == n and plan.transitions[0] == plan.transition_index:
        return [int(x) for x in plan.transitions]
    out = [int(plan.transition_index)]
    for p in st.parts[1:-1]:
        out.append(out[-1] + max(1, round(p.b - p.a)))
    return out


def with_transitions(plan: BeatPlan, transitions: list[int]) -> BeatPlan:
    from dataclasses import replace as _replace
    transitions = [int(x) for x in transitions]
    return _replace(plan, transitions=transitions,
                    transition_index=transitions[0] if transitions else plan.transition_index)


def default_plan(formula: dict, grid: BeatGrid, same_music: bool,
                 density: float | None = None, structure: Structure | None = None) -> BeatPlan:
    """Kế hoạch mặc định: mỗi ảnh dài đúng số beat như công thức."""
    st = structure or default_structure(formula)
    start = float(formula["start_beat"])
    if same_music:
        dens = 1.0 if density is None else density
        factor = dens
        trans = [round(t * factor) for t in st.transitions]
        return BeatPlan(density=dens, start_index=round(round(start) * factor),
                        transition_index=trans[0] if trans else round(float(formula["end_beat"]) * factor),
                        end_index=float(formula["end_beat"]) * factor if dens == 1.0 else None,
                        transitions=trans)
    dens = auto_density(grid, formula["music"]["tempo"]) if density is None else density
    g = apply_density(grid, dens)
    pick = start - round(start)               # vd -0.25: video bắt đầu trước beat một chút
    first = 0
    while g.to_time(first + pick) < -0.06 and first < len(g.times) - 1:
        first += 1
    trans = [first + round(t - round(start)) for t in st.transitions]
    return BeatPlan(density=dens, start_index=first,
                    transition_index=trans[0] if trans else first + round(float(formula["end_beat"]) - round(start)),
                    transitions=trans)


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
    sections: list = field(default_factory=list)  # từng ảnh trên nhạc mới (Section)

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


@dataclass
class Section:
    """Một ảnh trên nhạc mới (beat nhạc mới)."""
    index: int                  # ảnh thứ mấy, đếm từ 1
    part: Part
    out_a: float
    out_head: float
    out_tail: float
    out_b: float

    @property
    def mid_out(self) -> float:
        return self.out_tail - self.out_head

    def rounds(self) -> tuple[int, float]:
        """(số vòng GIỮA đủ, phần dư beat) trên nhạc mới."""
        u = self.part.unit
        if u <= EPS or self.mid_out <= EPS or not self.part.cycle:
            return 0, 0.0
        n = math.floor(self.mid_out / u + EPS)
        rem = self.mid_out - n * u
        return n, (0.0 if rem < 0.05 or u - rem < 0.05 else rem)


def part_names(i: int) -> tuple[str, str, str, str]:
    return (f"đầu ảnh {i}", f"giữa ảnh {i}", f"giữa ảnh {i} (lặp)", f"kết ảnh {i}")


def _section(p: Part, out_a: float, out_b: float, names: tuple[str, str, str, str],
             tail_override: float | None = None) -> tuple[list[Piece], list[tuple[float, float]], tuple[float, float]]:
    """Một ảnh: ĐẦU giữ nguyên; GIỮA chạy từ đầu, nhạc dài thì lặp lại cả đoạn GIỮA (từng vòng
    đều nhau), nhạc ngắn thì cắt bớt cuối GIỮA; KẾT giữ nguyên. Phần dư luôn nằm cuối GIỮA."""
    n_head, n_mid, n_loop, n_tail = names
    src_a, src_b = p.a, p.b
    size = src_b - src_a
    length = out_b - out_a
    tail = p.tail if tail_override is None else tail_override
    tail = min(max(tail, 0.0), size)
    head = min(max(p.head, 0.0), size - tail)
    mid_a, mid_b = src_a + head, src_b - tail
    mid = mid_b - mid_a
    if length <= tail + EPS:                                  # chỉ đủ chỗ cho cuối phần KẾT
        return ([Piece(out_a, out_b, src_b - length, n_tail)],
                [(src_a, out_a), (src_b - length, out_a), (src_b, out_b)], (out_a, out_a))
    tail_out = out_b - tail
    h = min(head, tail_out - out_a)
    pieces: list[Piece] = []
    if h > EPS:
        pieces.append(Piece(out_a, out_a + h, src_a, n_head))
    pos = out_a + h
    if mid > EPS:
        first = True
        while tail_out - pos > EPS:
            step = min(mid, tail_out - pos)
            pieces.append(Piece(pos, pos + step, mid_a, n_mid if first else n_loop))
            pos += step
            first = False
    elif tail_out - pos > EPS:                                # ảnh không có GIỮA: lặp nhịp ngay trước KẾT
        u = min(max(p.unit, 0.25), mid_b - src_a) if mid_b - src_a > EPS else 0.0
        if u > EPS:
            pieces += _cycle(pos, tail_out, mid_b - u, mid_b, n_loop, align_end=True)
    if tail > EPS:
        pieces.append(Piece(tail_out, out_b, mid_b, n_tail))
    points = [(src_a, out_a), (src_a + h, out_a + h), (mid_b, tail_out), (src_b, out_b)]
    return pieces, points, (out_a + h, tail_out)


def plan_layout(formula: dict, st: Structure, plan: BeatPlan, end_beat_out: float) -> Layout:
    s0 = float(formula["start_beat"])
    pick = s0 - round(s0)
    m0 = plan.start_index + pick
    me = float(end_beat_out)
    parts = st.parts
    trans = plan_transitions(plan, st)
    # giữ đúng phần lẻ của beat như công thức (vd ảnh 2 bắt đầu ở beat 13.5)
    outs = [m0] + [t + (p.a - round(p.a)) for t, p in zip(trans, parts[1:])] + [me]
    for i in range(1, len(outs) - 1):
        if outs[i] <= outs[i - 1] + 0.25:
            raise ValueError(f"Chuyển sang ảnh {i + 1} phải nằm sau " +
                             ("beat bắt đầu" if i == 1 else f"chuyển cảnh sang ảnh {i}"))
    if me <= outs[-2] + 0.25:
        raise ValueError("Nhạc kết thúc trước hoặc ngay tại chuyển cảnh cuối, hãy chọn chuyển cảnh sớm hơn")

    pieces: list[Piece] = []
    points: list[tuple[float, float]] = []
    sections: list[Section] = []
    bounds: set[float] = set()
    units = []
    for i, p in enumerate(parts):
        out_a, out_b = outs[i], outs[i + 1]
        last = i == len(parts) - 1
        tail_override = plan.tail_beats if last and plan.tail_beats is not None else None
        if last:
            # KẾT giữ trọn và đúng pha beat của công thức: video có thể dừng sớm hơn cuối nhạc < 1 beat
            shift = ((out_b - out_a) - (p.b - p.a)) % 1.0
            if EPS < shift < 1 - EPS and out_b - shift > out_a + 0.25:
                out_b -= shift
        ps, pts, (oh, ot) = _section(p, out_a, out_b, part_names(i + 1), tail_override)
        pieces += ps
        points += pts if not points else pts[1:]
        sections.append(Section(i + 1, p, out_a, oh, ot, out_b))
        tail = p.tail if tail_override is None else min(max(tail_override, 0.0), p.b - p.a)
        bounds |= {p.a, p.head_end, p.b - tail, p.b}
        units.append((p.a, p.b, p.unit))
    return Layout(pieces, points, sorted(bounds), units, outs[-1] if len(parts) == 0 else sections[-1].out_b,
                  sections)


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
