"""
Video Frame Picker GUI — visually pick N numbered frames per video and log their timestamps.

For each video in a folder, you scrub frame-by-frame and record up to N "numbered
frames" (e.g. event start / pass / end). Each pick is stored as a frame index and a
time in seconds, written incrementally to a CSV. The number of picks per video, N,
is set on the command line (default 1).
    Example: an inclined-plane experiment recording "starts moving" and "crosses the
    finish line" -> two picks per video -> run with -n 2.

Everything runs in a single OpenCV window driven by the keyboard (no tkinter needed).
All videos in the folder are processed without closing the window (switch with n / p).
Saving is automatic on every edit (a green "SAVED" badge appears top-right and stays
until the next key press). Mistakes can be undone, and bad clips can be flagged.

Resume: if the output CSV already exists, it is loaded and the session resumes from the
first unprocessed video. (Just re-run the same command after stopping.)

Usage:
    python frame_picker.py VIDEO_FOLDER [-n N] [-o OUTPUT_CSV]
                           [-e EXT ...] [-r] [--keyboard jis|us]

    VIDEO_FOLDER      : folder containing the videos (required)
    -n / --num        : number of frames to record per video (default 1; keys handle 1..9)
    -o / --output     : output CSV (default: <VIDEO_FOLDER>/frame_timing.csv)
    -e / --ext        : video extensions to scan (default: mp4 mov avi mkv m4v webm; case-insensitive)
    -r / --recursive  : also search sub-folders
    --keyboard        : layout for shift+digit (jis / us; default jis)

Keys (also shown in the on-screen help):
    1 .. N        : record the current frame as the N-th pick
                    (e.g. at frame 143, pressing "3" stores 143 as pick #3)
    shift+1 .. N  : clear the N-th pick (set to None)
    -> / l / .    : step forward       <- / j / ,   : step backward
    shift+l/. (L/>) : fast forward x3  shift+j/, (J/<) : fast backward x3
                    (moves FAST_MULTIPLIER=3 times the current step at once;
                     shift on the arrow keys themselves is unreliable in OpenCV,
                     so the shifted letter/punct aliases are used)
    g             : jump to first frame
    ] / +         : step +1            [ / -        : step -1
    f             : type the step size directly (digits -> Enter to confirm / ESC cancel / Backspace)
    b             : flag this clip as BUST (press again to un-flag; clears all picks)
    n             : next video         p            : previous video
    w             : save CSV manually (saving is automatic anyway)
    h             : toggle help overlay
    q / ESC       : quit
"""

import argparse
import csv
import os

import cv2

DEFAULT_STEP = 1          # frames advanced per click by default
FAST_MULTIPLIER = 3       # shift+direction moves this many times the step (3x speed)
MAX_STEP = 100000         # upper bound for typed step (runaway guard)
MAX_DISP_WIDTH = 1280     # max display width (downscale only)

DEFAULT_EXTS = ["mp4", "mov", "avi", "mkv", "m4v", "webm"]  # scanned extensions
DEFAULT_CSV_NAME = "frame_timing.csv"

WINDOW = "Video Frame Picker"

# Marker colors (BGR), cycled by slot number.
SLOT_COLORS = [
    (0, 255, 0), (0, 165, 255), (255, 255, 0), (255, 0, 255),
    (0, 255, 255), (255, 128, 0), (128, 0, 255), (0, 128, 255), (200, 200, 200),
]


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
class Annotation:
    """Annotation for one video: N numbered frame picks, or a BUST flag."""

    def __init__(self, filename, fps, num):
        self.filename = filename
        self.fps = fps
        self.num = num
        self.frames = [None] * num  # frames[i-1] is the i-th pick
        self.bust = False

    @property
    def status(self):
        if self.bust:
            return "BUST"
        if all(fr is not None for fr in self.frames):
            return "OK"
        return ""  # incomplete

    @property
    def pending(self):
        """Slot numbers (1-based) not yet recorded."""
        return [i + 1 for i, fr in enumerate(self.frames) if fr is None]

    def set_slot(self, n, frame):
        self.frames[n - 1] = frame
        self.bust = False

    def clear_slot(self, n):
        self.frames[n - 1] = None

    def row(self):
        fmt = lambda v: "" if v is None else (f"{v:.6f}" if isinstance(v, float) else str(v))
        d = {"filename": self.filename, "fps": f"{self.fps:.6f}"}
        for i in range(1, self.num + 1):
            fr = self.frames[i - 1]
            d[f"frame_{i}"] = fmt(fr)
            d[f"sec_{i}"] = fmt(None if fr is None else fr / self.fps)
        d["status"] = self.status
        return d


def csv_fields(num):
    fields = ["filename", "fps"]
    for i in range(1, num + 1):
        fields += [f"frame_{i}", f"sec_{i}"]
    fields.append("status")
    return fields


def load_existing(csv_path, anns, num):
    """Load an existing CSV into anns so a session can resume.
    Tolerates a different N: only the overlapping slots are read."""
    if not os.path.exists(csv_path):
        return
    by_name = {a.filename: a for a in anns}
    try:
        with open(csv_path, newline="") as f:
            for r in csv.DictReader(f):
                a = by_name.get(r.get("filename"))
                if a is None:
                    continue
                a.bust = r.get("status") == "BUST"
                for i in range(1, num + 1):
                    v = r.get(f"frame_{i}", "")
                    a.frames[i - 1] = int(v) if v not in ("", None) else None
        print(f"[info] loaded existing annotations: {csv_path}")
    except Exception as e:  # noqa: BLE001
        print(f"[warn] failed to read existing CSV (ignored): {e}")


def save_csv(csv_path, anns, num):
    """Write all annotations to CSV atomically (one row per video)."""
    tmp = csv_path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields(num))
        w.writeheader()
        for a in anns:
            w.writerow(a.row())
    os.replace(tmp, csv_path)


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def fmt_time(frame, fps):
    if frame is None:
        return "--"
    sec = frame / fps
    m = int(sec // 60)
    s = sec - 60 * m
    return f"{m:02d}:{s:06.3f}"


def put_lines(img, lines, org, scale=0.6, color=(255, 255, 255), thick=1, pad=6):
    """Draw multiple text lines from top-left `org` over a semi-transparent panel."""
    font = cv2.FONT_HERSHEY_SIMPLEX
    sizes = [cv2.getTextSize(t, font, scale, thick)[0] for t, _ in lines]
    lh = max(s[1] for s in sizes) + 8
    w = max(s[0] for s in sizes) + 2 * pad
    h = lh * len(lines) + pad
    x0, y0 = org
    overlay = img.copy()
    cv2.rectangle(overlay, (x0, y0), (x0 + w, y0 + h), (0, 0, 0), -1)
    cv2.addWeighted(overlay, 0.55, img, 0.45, 0, img)
    y = y0 + lh
    for (text, c) in lines:
        cv2.putText(img, text, (x0 + pad, y), font, scale, c or color, thick, cv2.LINE_AA)
        y += lh


HELP_LINES = [
    "[1..N] record slot at current frame   [shift+1..N] clear slot",
    "[<-/j/,] back  [->/l/.] fwd  [g] head",
    "[shift+j/, = J/<] back x3  [shift+l/. = L/>] fwd x3",
    "[-/[ ] step-1  [+/] ] step+1  [f] set step (number)",
    "[b] BUST toggle  [n] next  [p] prev  [w] save",
    "[h] help on/off  [q/ESC] quit",
]


def slot_color(i):
    return SLOT_COLORS[(i - 1) % len(SLOT_COLORS)]


def render(frame_bgr, ann, idx, total, cur_frame, total_frames, step, show_help,
           input_buf=None, progress=None, flash=None):
    img = frame_bgr.copy()
    h0, w0 = img.shape[:2]
    if w0 > MAX_DISP_WIDTH:
        sc = MAX_DISP_WIDTH / w0
        img = cv2.resize(img, (int(w0 * sc), int(h0 * sc)), interpolation=cv2.INTER_AREA)

    g, y, r, c = (0, 255, 0), (0, 255, 255), (0, 80, 255), (255, 255, 255)

    prog = f"   [done {progress[0]}/{progress[1]} videos]" if progress else ""
    info = [
        (f"[{idx + 1}/{total}]  {ann.filename}{prog}", c),
        (f"fps={ann.fps:.3f}   frame {cur_frame}/{total_frames - 1}   "
         f"t={fmt_time(cur_frame, ann.fps)} ({cur_frame / ann.fps:.3f}s)", c),
        (f"step = {input_buf}_  (typing... Enter=OK / ESC=cancel)" if input_buf is not None
         else f"step = {step} frame(s)", r if input_buf is not None else y),
    ]
    # pending summary (which slots are still missing)
    if ann.bust:
        info.append(("status: BUST", r))
    else:
        pend = ann.pending
        if pend:
            info.append((f"pending slots: {', '.join(map(str, pend))}  ({len(pend)} left)", y))
        else:
            info.append(("status: OK (all slots recorded)", g))
    # per-slot values
    for i in range(1, ann.num + 1):
        fr = ann.frames[i - 1]
        if fr is None:
            info.append((f"#{i}: ---  (missing)", r))
        else:
            info.append((f"#{i}: frame {fr}  t={fmt_time(fr, ann.fps)} ({fr / ann.fps:.3f}s)", slot_color(i)))
    put_lines(img, info, (10, 10), scale=0.6)

    # save indicator (stays until next key press): badge top-right
    if flash:
        font = cv2.FONT_HERSHEY_SIMPLEX
        (tw, th), _ = cv2.getTextSize(flash, font, 0.7, 2)
        bx, by = img.shape[1] - tw - 24, 12
        overlay = img.copy()
        cv2.rectangle(overlay, (bx - 10, by), (bx + tw + 10, by + th + 16), (0, 120, 0), -1)
        cv2.addWeighted(overlay, 0.75, img, 0.25, 0, img)
        cv2.putText(img, flash, (bx, by + th + 6), font, 0.7, (255, 255, 255), 2, cv2.LINE_AA)

    if show_help:
        hh = img.shape[0]
        put_lines(img, [(t, (200, 200, 200)) for t in HELP_LINES],
                  (10, hh - 16 * (len(HELP_LINES) + 1) - 10), scale=0.48)

    # marker strip at the top: one tick per recorded slot (colored + numbered), current = white
    wimg = img.shape[1]
    if total_frames > 1:
        def xpos(fr):
            return int(fr / (total_frames - 1) * (wimg - 1))
        for i in range(1, ann.num + 1):
            fr = ann.frames[i - 1]
            if fr is not None:
                x = xpos(fr)
                cv2.line(img, (x, 0), (x, 12), slot_color(i), 3)
                cv2.putText(img, str(i), (max(0, x - 3), 26), cv2.FONT_HERSHEY_SIMPLEX,
                            0.5, slot_color(i), 1, cv2.LINE_AA)
        cv2.line(img, (xpos(cur_frame), 0), (xpos(cur_frame), 12), (255, 255, 255), 1)

    cv2.imshow(WINDOW, img)


# --------------------------------------------------------------------------- #
# Video access
# --------------------------------------------------------------------------- #
class Video:
    def __init__(self, path):
        self.path = path
        self.cap = cv2.VideoCapture(path)
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.total = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self._cache_idx = -1
        self._cache_frame = None

    def read_frame(self, idx):
        idx = max(0, min(idx, self.total - 1))
        if idx == self._cache_idx and self._cache_frame is not None:
            return idx, self._cache_frame
        self.cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = self.cap.read()
        if not ok or frame is None:
            # decoding can fail near the end: fall back to the last good frame
            if self._cache_frame is not None:
                return self._cache_idx, self._cache_frame
            return idx, None
        self._cache_idx = idx
        self._cache_frame = frame
        return idx, frame

    def release(self):
        self.cap.release()


# --------------------------------------------------------------------------- #
# Key codes
# --------------------------------------------------------------------------- #
# Arrow keys differ per platform/backend, so accept several candidate codes.
LEFT_KEYS = {2424832, 65361, 63234, 81}   # win / linux / macos / fallback
RIGHT_KEYS = {2555904, 65363, 63235, 83}

# Shift + direction = fast move (FAST_MULTIPLIER x step). OpenCV's waitKeyEx does not
# reliably expose the shift modifier on the actual arrow keys (the native macOS backend
# in particular gives the same code with or without shift), so "shift + left/right" is
# implemented via the shifted forms of the existing letter/punct nav aliases, which carry
# distinct, portable ASCII codes:
#   shift+l / shift+. -> 'L' / '>'  (fast forward)
#   shift+j / shift+, -> 'J' / '<'  (fast back)
FAST_FWD_CHARS = {ord("L"), ord(">")}
FAST_BACK_CHARS = {ord("J"), ord("<")}

# shift+digit yields a symbol that depends on keyboard layout. ascii code -> slot (1..9).
SHIFT_DIGIT_MAPS = {
    "us": {ord("!"): 1, ord("@"): 2, ord("#"): 3, ord("$"): 4, ord("%"): 5,
           ord("^"): 6, ord("&"): 7, ord("*"): 8, ord("("): 9},
    "jis": {ord("!"): 1, ord('"'): 2, ord("#"): 3, ord("$"): 4, ord("%"): 5,
            ord("&"): 6, ord("'"): 7, ord("("): 8, ord(")"): 9},
}


def build_shift_map(layout):
    """Prefer the chosen layout, but also merge the other's non-conflicting entries
    (slots 1..5 work on either layout)."""
    other = "us" if layout == "jis" else "jis"
    m = dict(SHIFT_DIGIT_MAPS[other])
    m.update(SHIFT_DIGIT_MAPS[layout])
    return m


# --------------------------------------------------------------------------- #
def parse_args():
    p = argparse.ArgumentParser(
        description="Visually pick N numbered frames per video and log their timestamps to CSV.")
    p.add_argument("folder", help="folder containing the videos (required)")
    p.add_argument("-n", "--num", type=int, default=1,
                   help="number of frames to record per video (default 1)")
    p.add_argument("-o", "--output", default=None,
                   help=f"output CSV (default: <folder>/{DEFAULT_CSV_NAME})")
    p.add_argument("-e", "--ext", nargs="+", default=DEFAULT_EXTS,
                   help="video extensions, case-insensitive (default: " + " ".join(DEFAULT_EXTS) + ")")
    p.add_argument("-r", "--recursive", action="store_true", help="also search sub-folders")
    p.add_argument("--keyboard", choices=["jis", "us"], default="jis",
                   help="keyboard layout for shift+digit (default jis)")
    return p.parse_args()


def collect_videos(folder, exts, recursive):
    """Return sorted video paths under `folder`, matched by extension (case-insensitive)."""
    wanted = {("." + e.lower().lstrip(".")) for e in exts}
    found = []
    if recursive:
        for root, _dirs, files in os.walk(folder):
            for fn in files:
                if os.path.splitext(fn)[1].lower() in wanted:
                    found.append(os.path.join(root, fn))
    else:
        for fn in os.listdir(folder):
            full = os.path.join(folder, fn)
            if os.path.isfile(full) and os.path.splitext(fn)[1].lower() in wanted:
                found.append(full)
    return sorted(found)


def main():
    a = parse_args()
    folder = a.folder
    if not os.path.isdir(folder):
        print(f"[error] folder not found: {folder}")
        return
    num = a.num
    if num < 1:
        print(f"[warn] num={num} is invalid; using 1.")
        num = 1
    if num > 9:
        print(f"[warn] num={num}: only slots 1..9 are reachable by keys; 10+ cannot be recorded.")

    csv_path = a.output or os.path.join(folder, DEFAULT_CSV_NAME)
    shift_map = build_shift_map(a.keyboard)

    paths = collect_videos(folder, a.ext, a.recursive)
    if not paths:
        print(f"[error] no videos found: {folder} (ext={a.ext}, recursive={a.recursive})")
        return
    print(f"[info] processing {len(paths)} videos. N={num}, keyboard={a.keyboard}, CSV: {csv_path}")

    # read metadata (fps) up front
    anns = []
    for p in paths:
        cap = cv2.VideoCapture(p)
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        cap.release()
        anns.append(Annotation(os.path.basename(p), fps, num))

    resuming = os.path.exists(csv_path)
    load_existing(csv_path, anns, num)

    def done_count():
        return sum(1 for a in anns if a.status)  # OK or BUST counts as processed

    cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)

    # resume: if a CSV existed, start from the first unprocessed (empty-status) video
    idx = 0
    if resuming:
        idx = next((i for i, a in enumerate(anns) if not a.status), 0)
        print(f"[resume] resuming from existing CSV. processed {done_count()}/{len(paths)}. "
              f"starting at first pending #{idx + 1} ({anns[idx].filename}).")

    step = DEFAULT_STEP
    input_buf = None  # None=normal / str=typing a step value
    show_help = True
    flash = None      # save indicator (kept until next key)

    video = Video(paths[idx])
    cur_frame = next((fr for fr in anns[idx].frames if fr is not None), 0)
    need_redraw = True
    cur_img = None

    def open_video(new_idx):
        nonlocal video, idx, cur_frame, need_redraw
        video.release()
        idx = new_idx % len(paths)
        video = Video(paths[idx])
        cur_frame = next((fr for fr in anns[idx].frames if fr is not None), 0)
        need_redraw = True

    while True:
        if need_redraw:
            cur_frame, frame = video.read_frame(cur_frame)
            if frame is not None:
                cur_img = frame
            if cur_img is not None:
                render(cur_img, anns[idx], idx, len(paths), cur_frame, video.total,
                       step, show_help, input_buf, (done_count(), len(paths)), flash)
            need_redraw = False

        key = cv2.waitKeyEx(50)

        if key == -1:
            try:
                if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                    break
            except cv2.error:
                break
            continue

        ann = anns[idx]
        ch = key & 0xFF  # ascii part
        if flash is not None:  # any key press clears the save badge (re-set below on save)
            flash = None
            need_redraw = True

        # --- step value entry mode (captured before everything else) ---
        if input_buf is not None:
            if ch in (13, 10):  # Enter: confirm
                if input_buf != "":
                    step = max(1, min(int(input_buf), MAX_STEP))
                    print(f"[step] set step = {step}")
                input_buf = None
            elif ch == 27:  # ESC: cancel
                input_buf = None
            elif ch in (8, 127):  # Backspace / Delete
                input_buf = input_buf[:-1]
            elif ord("0") <= ch <= ord("9"):
                if len(input_buf) < 6:
                    input_buf += chr(ch)
            need_redraw = True
            continue

        # --- record a slot (digits 1..9) ---
        if ord("1") <= ch <= ord("9"):
            n = ch - ord("0")
            if n <= num:
                ann.set_slot(n, cur_frame)
                save_csv(csv_path, anns, num)
                flash = f"SAVED  slot #{n} = {cur_frame}"
                print(f"[set] {ann.filename} slot#{n} = frame {cur_frame} ({cur_frame / ann.fps:.3f}s)")
            else:
                print(f"[skip] slot#{n} is outside N={num}")
            need_redraw = True
        # --- clear a slot (shift+digit) ---
        elif ch in shift_map:
            n = shift_map[ch]
            if n <= num:
                ann.clear_slot(n)
                save_csv(csv_path, anns, num)
                flash = f"SAVED  slot #{n} cleared"
                print(f"[clr] {ann.filename} slot#{n} cleared")
            else:
                print(f"[skip] slot#{n} is outside N={num}")
            need_redraw = True
        # --- navigation (shift = fast / FAST_MULTIPLIER x step) ---
        elif ch in FAST_FWD_CHARS:   # shift+l / shift+. : fast forward
            cur_frame = min(cur_frame + step * FAST_MULTIPLIER, video.total - 1)
            need_redraw = True
        elif ch in FAST_BACK_CHARS:  # shift+j / shift+, : fast backward
            cur_frame = max(cur_frame - step * FAST_MULTIPLIER, 0)
            need_redraw = True
        elif key in RIGHT_KEYS or ch in (ord("l"), ord(".")):
            cur_frame = min(cur_frame + step, video.total - 1)
            need_redraw = True
        elif key in LEFT_KEYS or ch in (ord("j"), ord(",")):
            cur_frame = max(cur_frame - step, 0)
            need_redraw = True
        elif ch == ord("g"):
            cur_frame = 0
            need_redraw = True
        # --- step adjust ---
        elif ch in (ord("]"), ord("+"), ord("=")):
            step = min(step + 1, MAX_STEP)
            need_redraw = True
        elif ch in (ord("["), ord("-"), ord("_")):
            step = max(step - 1, 1)
            need_redraw = True
        elif ch == ord("f"):  # type the step value directly
            input_buf = ""
            need_redraw = True
        # --- bust ---
        elif ch == ord("b"):
            ann.bust = not ann.bust
            if ann.bust:
                ann.frames = [None] * num
            save_csv(csv_path, anns, num)
            flash = f"SAVED  {'BUST' if ann.bust else 'un-bust'}"
            print(f"[bust] {ann.filename} -> {'BUST' if ann.bust else 'un-bust'}")
            need_redraw = True
        # --- switch video ---
        elif ch == ord("n"):
            open_video(idx + 1)
        elif ch == ord("p"):
            open_video(idx - 1)
        # --- save / help / quit ---
        elif ch == ord("w"):
            save_csv(csv_path, anns, num)
            flash = "SAVED  (manual)"
            print(f"[save] {csv_path}")
            need_redraw = True
        elif ch == ord("h"):
            show_help = not show_help
            need_redraw = True
        elif ch in (ord("q"), 27):  # q / ESC
            break
        else:
            # unknown key: print code (useful to map arrow keys / layouts)
            print(f"[key] unknown code={key} (ascii={ch})")

    save_csv(csv_path, anns, num)
    video.release()
    cv2.destroyAllWindows()
    print(f"[done] saved: {csv_path}")


if __name__ == "__main__":
    main()
