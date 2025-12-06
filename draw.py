import subprocess, shlex, re, time, math, os, struct, tempfile
from typing import List, Tuple, Optional, Dict
from svgpathtools import svg2paths2, Path
import tkinter as tk
from tkinter import messagebox, simpledialog

# ========== CONFIG ==========
SVG_FILE = r"tes.svg"
POINT_SPACING_PX = 3.0
PER_SEGMENT_PX = 6
SEGMENT_DURATION_MS = 8
COUNTDOWN_SECONDS = 4
PAUSE_BETWEEN_STROKES = 60 / 1000
PREFER_SERIAL = "127.0.0.1"
# ============================

# ADB helper functions
def adb_raw(args: str, timeout: float = 10.0) -> str:
    proc = subprocess.run(
        shlex.split(f"adb {args}"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        text=True,
    )
    return proc.stdout.strip()

def adb(serial: str, args: str, timeout: float = 10.0) -> str:
    return adb_raw(f"-s {serial} {args}", timeout=timeout)

def adb_devices() -> List[str]:
    out = adb_raw("devices")
    lines = [l for l in out.splitlines() if "\tdevice" in l]
    return [l.split("\t")[0] for l in lines]

def adb_shell(serial: str, cmd: str, timeout: float = 10.0) -> str:
    return adb(serial, f"shell {cmd}", timeout=timeout)

def pick_device(devs: List[str]) -> Optional[str]:
    for d in devs:
        if PREFER_SERIAL and PREFER_SERIAL in d:
            return d
    if len(devs) == 1:
        return devs[0]

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    choice = simpledialog.askstring(
        "ADB device selection",
        "Multiple devices detected:\n" + "\n".join(devs) + "\n\nEnter serial:",
        parent=root,
    )
    try:
        root.destroy()
    except:
        pass
    if choice and choice in devs:
        return choice
    return None

# Resolution parsing
def parse_any_wh(out: str) -> Optional[Tuple[int, int]]:
    matches = re.findall(r"(\d+)\s*x\s*(\d+)", out)
    if matches:
        w, h = matches[-1]
        return int(w), int(h)
    return None

def read_png_size(path: str) -> Optional[Tuple[int, int]]:
    with open(path, "rb") as f:
        sig = f.read(8)
        if sig != b"\x89PNG\r\n\x1a\n":
            return None
        f.read(4)
        t = f.read(4)
        if t != b"IHDR":
            return None
        data = f.read(13)
        w, h = struct.unpack(">II", data[:8])
        return int(w), int(h)

def get_device_size(serial: str) -> Tuple[int, int]:
    out = adb_shell(serial, "wm size")
    res = parse_any_wh(out)
    if res:
        return res

    out = adb_shell(serial, "dumpsys display")
    res = parse_any_wh(out)
    if res:
        return res

    out = adb_shell(serial, "dumpsys window displays")
    res = parse_any_wh(out)
    if res:
        return res

    out = adb_shell(serial, "dumpsys SurfaceFlinger")
    res = parse_any_wh(out)
    if res:
        return res

    tmpdir = tempfile.gettempdir()
    remote = "/sdcard/__size_probe.png"
    local = os.path.join(tmpdir, f"size_probe_{serial.replace(':','_')}.png")
    try:
        adb_shell(serial, f"screencap -p {remote}", timeout=6.0)
        adb(serial, f"pull {remote} {local}", timeout=8.0)
        size = read_png_size(local)
        try:
            os.remove(local)
        except:
            pass
        adb_shell(serial, f"rm {remote}", timeout=5.0)
        if size:
            return size
    except Exception:
        pass

    raise RuntimeError("Cannot determine device resolution.")

def input_tap(serial: str, x: int, y: int):
    adb_shell(serial, f"input tap {x} {y}", timeout=2.0)

def input_swipe(serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int):
    adb_shell(serial, f"input swipe {x1} {y1} {x2} {y2} {duration_ms}", timeout=2.5)

# SVG color parsing
def parse_style(style: Optional[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not style:
        return out
    for item in style.split(";"):
        if ":" in item:
            k, v = item.split(":", 1)
            out[k.strip()] = v.strip()
    return out

def norm_color(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    v = val.strip().lower()
    if v in ("none", "transparent"):
        return None
    return v

def get_path_color(attr: dict) -> str:
    style = parse_style(attr.get("style"))
    stroke = norm_color(attr.get("stroke") or style.get("stroke"))
    fill = norm_color(attr.get("fill") or style.get("fill"))
    return stroke or fill or "default"

def split_into_subpaths(p: Path) -> List[Path]:
    subs: List[Path] = []
    cur: List = []
    prev_end = None
    for seg in p:
        if prev_end is None or seg.start == prev_end:
            cur.append(seg)
        else:
            if cur:
                subs.append(Path(*cur))
            cur = [seg]
        prev_end = seg.end
    if cur:
        subs.append(Path(*cur))
    return subs

def sample_path_points(path: Path, spacing: float) -> List[complex]:
    L = path.length(error=1e-3)
    if L <= 0:
        return []
    n = max(2, int(L / spacing))
    pts = []
    for i in range(n + 1):
        s = L * i / n
        try:
            t = path.ilength(s)
        except:
            t = i / n
        pts.append(path.point(t))
    return pts

def compute_bounds(all_points: List[complex]) -> Tuple[float, float, float, float]:
    xs = [p.real for p in all_points]
    ys = [p.imag for p in all_points]
    return min(xs), min(ys), max(xs), max(ys)

def scale_points(points: List[complex], minx: float, miny: float, scale: float,
                 offset: Tuple[int, int]) -> List[Tuple[int, int]]:
    ox, oy = offset
    out = []
    for p in points:
        x = int(round((p.real - minx) * scale + ox))
        y = int(round((p.imag - miny) * scale + oy))
        out.append((x, y))
    return out

def manhattan(a: Tuple[int, int], b: Tuple[int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])

# basic UI dialog
def prompt_ok(title: str, text: str) -> bool:
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    res = messagebox.askokcancel(title, text)
    try:
        root.destroy()
    except:
        pass
    return res

# draw gesture via ADB
def draw_stroke_adb(serial: str, points: List[Tuple[int, int]]):
    if len(points) < 2:
        return
    x0, y0 = points[0]
    input_tap(serial, x0, y0)
    time.sleep(0.05)

    prev = points[0]
    for x, y in points[1:]:
        dx, dy = x - prev[0], y - prev[1]
        dist = max(1, int(math.hypot(dx, dy)))
        steps = max(1, dist // max(1, PER_SEGMENT_PX))
        last_x, last_y = prev
        for i in range(1, steps + 1):
            nx = int(round(prev[0] + dx * i / steps))
            ny = int(round(prev[1] + dy * i / steps))
            input_swipe(serial, last_x, last_y, nx, ny, SEGMENT_DURATION_MS)
            last_x, last_y = nx, ny
        prev = (x, y)

def main():
    devs = adb_devices()
    if not devs:
        print("No ADB device.")
        return
    print("ADB devices:", devs)

    serial = pick_device(devs)
    if not serial:
        print("No device selected.")
        return

    try:
        w, h = get_device_size(serial)
    except Exception as e:
        print("Error:", e)
        return
    print(f"Android screen [{serial}]: {w}x{h}")

    paths, attrs, svg_attr = svg2paths2(SVG_FILE)

    vb = svg_attr.get("viewBox")
    if vb:
        parts = [p for p in vb.replace(",", " ").split() if p.strip()]
        minx, miny, vbw, vbh = map(float, parts[:4])
    else:
        rough = []
        for p in paths:
            rough += sample_path_points(p, 10.0)
        if not rough:
            print("Empty SVG.")
            return
        minx, miny, maxx, maxy = compute_bounds(rough)
        vbw, vbh = maxx - minx, maxy - miny

    if vbw <= 0 or vbh <= 0:
        print("Invalid SVG dimensions.")
        return

    color_to_subpaths: Dict[str, List[Path]] = {}
    for p, a in zip(paths, attrs):
        col = get_path_color(a)
        subs = split_into_subpaths(p)
        if subs:
            color_to_subpaths.setdefault(col, []).extend(subs)
    if not color_to_subpaths:
        print("No drawable paths.")
        return

    scale = min(w / vbw, h / vbh)
    offset = (int((w - vbw * scale) / 2), int((h - vbh * scale) / 2))
    desired_spacing_svg = max(0.5, POINT_SPACING_PX / max(scale, 1e-6))
    print(f"Scale={scale:.4f} offset={offset} spacingSvg≈{desired_spacing_svg:.2f}")

    color_to_strokes: Dict[str, List[List[Tuple[int, int]]]] = {}
    for col, spaths in color_to_subpaths.items():
        strokes: List[List[Tuple[int, int]]] = []
        for sp in spaths:
            pts = sample_path_points(sp, desired_spacing_svg)
            if not pts:
                continue
            coords = scale_points(pts, minx, miny, scale, offset)
            simp = [coords[0]]
            for x, y in coords[1:]:
                px, py = simp[-1]
                if abs(x - px) + abs(y - py) >= 1:
                    simp.append((x, y))
            if len(simp) >= 2:
                strokes.append(simp)
        if strokes:
            color_to_strokes[col] = strokes

    for i in range(COUNTDOWN_SECONDS, 0, -1):
        print(f"Starting in {i}...")
        time.sleep(1)

    colors = list(color_to_strokes.keys())
    for idx, col in enumerate(colors, 1):
        nb_strokes = len(color_to_strokes[col])
        if not prompt_ok(
            "Select color",
            f"Color {idx}/{len(colors)}: {col}\n{nb_strokes} stroke(s).\n\nPress OK when ready.",
        ):
            print("Stopped by user.")
            return

        for stroke in color_to_strokes[col]:
            draw_stroke_adb(serial, stroke)
            time.sleep(PAUSE_BETWEEN_STROKES)

        print(f"Color done: {col}")

    print("Done.")

if __name__ == "__main__":
    main()
