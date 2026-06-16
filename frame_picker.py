"""
Video Frame Picker GUI — visually pick N numbered frames per video and log their timestamps.

For each video in a folder, you scrub frame-by-frame and record up to N "numbered
frames" (e.g. event start / pass / end). Each pick is stored as a frame index and a
time in seconds, written incrementally to a CSV. The number of picks per video, N,
is set on the command line (default 1) and can also be changed at runtime (key "s").
    Example: an inclined-plane experiment recording "starts moving" and "crosses the
    finish line" -> two picks per video -> run with -n 2.

Everything runs in a single OpenCV window driven by the keyboard (no tkinter needed) —
including the startup folder browser and the settings menu, both drawn in the window.
All videos in the folder are processed without closing the window (switch with n / p).
Saving is automatic on every edit (a green "SAVED" badge appears top-right and stays
until the next key press). Mistakes can be undone, and bad clips can be flagged.

Resume: if the output CSV already exists, it is loaded and the session resumes from the
first unprocessed video. N also defaults to that CSV's column count (so re-running without
-n keeps the same number of picks and never silently drops columns). (Just re-run the same
command after stopping.)

Defaults: step / N / shift-direction speed fall back to built-in values, but a per-workspace
defaults file (frame_picker.defaults.json, next to this script, git-ignored) overrides them
when present. Create it from the GUI with --set-defaults (no need to edit the file by hand).

Usage:
    python frame_picker.py [VIDEO_FOLDER] [-n N] [-o OUTPUT_CSV]
                           [-e EXT ...] [-r] [--keyboard jis|us]
    python frame_picker.py --set-defaults        # set workspace defaults in the GUI, then exit

    VIDEO_FOLDER      : folder containing the videos (optional; if omitted, an in-window
                        folder browser opens at startup so you can pick one)
    -n / --num        : number of frames to record per video. If omitted, defaults to the
                        existing CSV's column count when resuming (frame_1..3 -> 3), else the
                        workspace default (1 if unset). Keys handle 1..9; also changeable at
                        runtime via the menu (key "s").
    -o / --output     : output CSV (default: <VIDEO_FOLDER>/frame_timing.csv)
    -e / --ext        : video extensions to scan (default: mp4 mov avi mkv m4v webm; case-insensitive)
    -r / --recursive  : also search sub-folders
    --keyboard        : layout for shift+digit (jis / us). If omitted, uses the workspace
                        default (see --set-defaults; jis if unset).
    --set-defaults    : open a GUI to set this workspace's default step / N / shift speed /
                        keyboard, save them to frame_picker.defaults.json, and exit (no folder)

Keys (also shown in the on-screen help):
    1 .. N        : record the current frame as the N-th pick
                    (e.g. at frame 143, pressing "3" stores 143 as pick #3)
    shift+1 .. N  : clear the N-th pick (set to None)
    -> / l / .    : step forward       <- / j / ,   : step backward
    shift+l/. (L/>) : fast forward x3  shift+j/, (J/<) : fast backward x3
                    (moves the current step x the shift speed, default 3, at once;
                     change the speed in the settings menu, key "s";
                     shift on the arrow keys themselves is unreliable in OpenCV,
                     so the shifted letter/punct aliases are used)
    g             : jump to first frame
    ] / +         : step +1            [ / -        : step -1
    f             : type the step size directly (digits -> Enter to confirm / ESC cancel / Backspace)
    b             : flag this clip as BUST (press again to un-flag; clears all picks)
    n             : next video         p            : previous video
    w             : save CSV manually (saving is automatic anyway)
    s             : settings menu (rarely changed: N and the shift+direction speed)
    h             : toggle help overlay
    q / ESC       : quit
"""

import argparse
import csv
import json
import os

import cv2
import numpy as np  # ships with opencv-python; used for the in-window browser/settings canvas

__version__ = "0.1.0"     # keep in sync with pyproject.toml [project].version

DEFAULT_STEP = 1          # frames advanced per click by default
FAST_MULTIPLIER = 3       # shift+direction moves this many times the step (3x speed)
MAX_STEP = 100000         # upper bound for typed step (runaway guard)
MAX_DISP_WIDTH = 1280     # max display width (downscale only)

DEFAULT_EXTS = ["mp4", "mov", "avi", "mkv", "m4v", "webm"]  # scanned extensions
DEFAULT_CSV_NAME = "frame_timing.csv"

# Optional per-workspace defaults for step / N / shift speed. Written by --set-defaults,
# read on startup; absent -> the built-in defaults above are used. Lives next to this script
# (git-ignored) so it does not travel with the public repo.
DEFAULTS_NAME = "frame_picker.defaults.json"
DEFAULTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), DEFAULTS_NAME)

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
        # picks hidden by lowering N are kept here (slot number -> frame) so that raising N
        # again restores them. In-memory only (this session); not written to the CSV.
        self.stash = {}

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
        self.stash.pop(n, None)  # the live value is authoritative
        self.bust = False

    def clear_slot(self, n):
        self.frames[n - 1] = None
        self.stash.pop(n, None)  # explicit clear: don't resurrect on a later N increase

    def resize(self, new_num):
        """Change how many slots are active. Lowering N hides the extra picks in `stash`
        (kept, not lost); raising N restores any stashed picks for the slots brought back."""
        cur = len(self.frames)
        if new_num < cur:
            for i in range(new_num, cur):
                slot = i + 1
                if self.frames[i] is not None:
                    self.stash[slot] = self.frames[i]
                else:
                    self.stash.pop(slot, None)  # an empty slot stays empty if restored
            self.frames = self.frames[:new_num]
        elif new_num > cur:
            self.frames = self.frames + [None] * (new_num - cur)
            for i in range(cur, new_num):
                slot = i + 1
                if slot in self.stash:
                    self.frames[i] = self.stash.pop(slot)
        self.num = new_num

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


def infer_num_from_csv(csv_path):
    """Return how many frame_i columns an existing CSV has, i.e. the N it was written with
    (0 if the file is missing or has no such columns). Used to default N when resuming."""
    if not os.path.exists(csv_path):
        return 0
    try:
        with open(csv_path, newline="") as f:
            header = next(csv.reader(f), [])
    except OSError:
        return 0
    nums = [int(c[len("frame_"):]) for c in header
            if c.startswith("frame_") and c[len("frame_"):].isdigit()]
    return max(nums) if nums else 0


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
# Workspace defaults (optional JSON file: step / num / fast_mult / keyboard)
# --------------------------------------------------------------------------- #
def load_defaults(path):
    """Return the workspace defaults as {step, num, fast_mult, keyboard}. Missing file or
    bad/invalid entries fall back to the built-in defaults (the app never fails to start)."""
    base = {"step": DEFAULT_STEP, "num": 1, "fast_mult": FAST_MULTIPLIER, "keyboard": "jis"}
    if not os.path.exists(path):
        return base
    try:
        with open(path) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("top-level JSON is not an object")
    except (OSError, ValueError) as e:
        print(f"[warn] failed to read defaults file (using built-in defaults): {e}")
        return base
    out = dict(base)
    for k in ("step", "num", "fast_mult"):
        v = data.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            out[k] = v
    if data.get("keyboard") in ("jis", "us"):
        out["keyboard"] = data["keyboard"]
    out["step"] = min(out["step"], MAX_STEP)
    return out


def save_defaults(path, step, num, fast_mult, keyboard):
    """Write the workspace defaults JSON atomically."""
    data = {"step": int(step), "num": int(num), "fast_mult": int(fast_mult),
            "keyboard": keyboard}
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    return data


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


def help_lines(fast_mult):
    """Help overlay text. The fast-move multiplier is shown live so it tracks the setting."""
    return [
        "[1..N] record slot at current frame   [shift+1..N] clear slot",
        "[<-/j/,] back  [->/l/.] fwd  [g] head",
        f"[shift+j/, = J/<] back x{fast_mult}  [shift+l/. = L/>] fwd x{fast_mult}",
        "[-/[ ] step-1  [+/] ] step+1  [f] set step (number)",
        "[b] BUST toggle  [n] next  [p] prev  [w] save",
        "[s] settings (N / shift speed)  [h] help on/off  [q/ESC] quit",
    ]


def slot_color(i):
    return SLOT_COLORS[(i - 1) % len(SLOT_COLORS)]


def render(frame_bgr, ann, idx, total, cur_frame, total_frames, step, show_help,
           input_buf=None, progress=None, flash=None, fast_mult=FAST_MULTIPLIER):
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
         else f"step = {step} frame(s)   shift = x{fast_mult} ({step * fast_mult} frames)",
         r if input_buf is not None else y),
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
        hlines = help_lines(fast_mult)
        put_lines(img, [(t, (200, 200, 200)) for t in hlines],
                  (10, hh - 16 * (len(hlines) + 1) - 10), scale=0.48)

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
UP_KEYS = {2490368, 65362, 63232, 82}     # used by the folder browser / settings menus
DOWN_KEYS = {2621440, 65364, 63233, 84}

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
# In-window menus (folder browser + settings). Both draw on a plain canvas in the
# same OpenCV window, so no extra GUI toolkit (e.g. tkinter) is needed.
# --------------------------------------------------------------------------- #
def _menu_canvas(title_lines, body_lines, sel=None, w=900, h=600):
    """Render a simple menu: bold-ish title block, then body rows. If `sel` is given,
    the body row at that index gets a highlight bar. body_lines is a list of (text, color)."""
    img = np.zeros((h, w, 3), np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX
    y = 36
    for t in title_lines:
        cv2.putText(img, t, (24, y), font, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        y += 30
    y += 8
    lh = 28
    for i, (text, color) in enumerate(body_lines):
        ytop = y + i * lh
        if sel is not None and i == sel:
            cv2.rectangle(img, (16, ytop - 20), (w - 16, ytop + 8), (70, 70, 70), -1)
        cv2.putText(img, text, (28, ytop), font, 0.6, color, 1, cv2.LINE_AA)
    return img


def _window_gone():
    try:
        return cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1
    except cv2.error:
        return True


def browse_for_folder(start_dir, exts):
    """In-window folder browser (OpenCV only). Returns the chosen absolute path, or None
    if cancelled / the window is closed.

    Keys: up/down (or k/j) move the cursor; Enter or -> opens the highlighted sub-folder;
    Backspace or <- goes up to the parent; 'o' chooses the current folder; q/ESC cancels.
    """
    wanted = {("." + e.lower().lstrip(".")) for e in exts}
    cur = os.path.abspath(start_dir if os.path.isdir(start_dir) else os.getcwd())

    def list_dirs(d):
        try:
            return sorted(n for n in os.listdir(d)
                          if not n.startswith(".") and os.path.isdir(os.path.join(d, n)))
        except OSError:
            return []

    def count_videos(d):
        try:
            return sum(1 for n in os.listdir(d)
                       if os.path.splitext(n)[1].lower() in wanted
                       and os.path.isfile(os.path.join(d, n)))
        except OSError:
            return 0

    dirs = list_dirs(cur)
    nvid = count_videos(cur)
    sel, top, visible = 0, 0, 16
    dirty = True
    while True:
        entries = [".. (parent)"] + dirs
        sel = max(0, min(sel, len(entries) - 1))
        if sel < top:
            top = sel
        elif sel >= top + visible:
            top = sel - visible + 1
        if dirty:
            title = [
                "Select a video folder",
                "[up/down] move   [Enter/->] open   [Backspace/<-] up   [o] choose this   [q/ESC] cancel",
                f"current: {cur}",
                f"videos in this folder: {nvid}   (press 'o' to use it)",
            ]
            body = []
            for i in range(top, min(len(entries), top + visible)):
                col = (255, 255, 255) if i == sel else (190, 190, 190)
                body.append((entries[i], col))
            if not dirs:
                body.append(("  (no sub-folders here)", (140, 140, 140)))
            cv2.imshow(WINDOW, _menu_canvas(title, body, sel - top if sel >= top else None))
            dirty = False

        key = cv2.waitKeyEx(50)
        if key == -1:
            if _window_gone():
                return None
            continue
        ch = key & 0xFF
        if key in UP_KEYS or ch == ord("k"):
            sel -= 1; dirty = True
        elif key in DOWN_KEYS or ch == ord("j"):
            sel += 1; dirty = True
        elif key in RIGHT_KEYS or ch in (13, 10):  # open highlighted entry
            cur = os.path.dirname(cur) if sel == 0 else os.path.join(cur, entries[sel])
            cur = cur or os.path.sep
            dirs, nvid, sel, top, dirty = list_dirs(cur), count_videos(cur), 0, 0, True
        elif key in LEFT_KEYS or ch in (8, 127):  # go up to parent
            cur = os.path.dirname(cur) or os.path.sep
            dirs, nvid, sel, top, dirty = list_dirs(cur), count_videos(cur), 0, 0, True
        elif ch == ord("o"):  # choose current folder
            return cur
        elif ch in (ord("q"), 27):
            return None


def edit_settings(num, fast_mult, max_recorded):
    """In-window settings editor. Returns (new_num, new_fast_mult), or None if cancelled.

    Keys: up/down select a field; left/right (or -/+) change it; Enter or 'o' applies;
    q/ESC cancels. `max_recorded` is the highest 1-based slot holding data across all videos;
    lowering N below it notes that those picks are hidden but kept (restored if N is raised
    again this session).
    """
    nv, fv, sel = num, fast_mult, 0
    MIN_N, MAX_N, MIN_F, MAX_F = 1, 9, 1, 100
    dirty = True
    while True:
        if dirty:
            title = [
                f"Settings  (rarely changed)        Video Frame Picker v{__version__}",
                "[up/down] field   [left/right or -/+] change   [Enter/o] apply   [q/ESC] cancel",
            ]
            # N is last: it is the least frequently changed setting.
            body = [
                (f"Shift+direction speed (x current step)  : {fv}x   (e.g. step 5 -> {fv * 5} frames)",
                 (255, 255, 255) if sel == 0 else (190, 190, 190)),
                (f"N  (numbered frames recorded per video) : {nv}    (keys reach slots 1..9)",
                 (255, 255, 255) if sel == 1 else (190, 190, 190)),
            ]
            if nv < max_recorded:
                body.append(("", (0, 0, 0)))
                body.append((f"note: slots {nv + 1}..{max_recorded} are hidden while N={nv}, but "
                             f"kept in memory - raise N again to restore them (this session).",
                             (0, 220, 255)))
            cv2.imshow(WINDOW, _menu_canvas(title, body, sel if sel < 2 else None))
            dirty = False

        key = cv2.waitKeyEx(50)
        if key == -1:
            if _window_gone():
                return None
            continue
        ch = key & 0xFF
        if key in UP_KEYS or ch == ord("k"):
            sel = (sel - 1) % 2; dirty = True
        elif key in DOWN_KEYS or ch == ord("j"):
            sel = (sel + 1) % 2; dirty = True
        elif key in LEFT_KEYS or ch in (ord("-"), ord("_"), ord("[")):
            if sel == 0:
                fv = max(MIN_F, fv - 1)
            else:
                nv = max(MIN_N, nv - 1)
            dirty = True
        elif key in RIGHT_KEYS or ch in (ord("+"), ord("="), ord("]")):
            if sel == 0:
                fv = min(MAX_F, fv + 1)
            else:
                nv = min(MAX_N, nv + 1)
            dirty = True
        elif ch in (13, 10) or ch == ord("o"):  # apply
            return nv, fv
        elif ch in (ord("q"), 27):
            return None


def edit_defaults(step, num, fast_mult, keyboard):
    """In-window editor for the workspace default step / shift speed / N / keyboard layout
    (used by --set-defaults). Returns (step, num, fast_mult, keyboard) to save, or None if
    cancelled.

    Same key scheme as the settings menu: up/down pick a field; left/right (or -/+) change
    it (the keyboard field toggles jis<->us); Enter or 'o' saves; q/ESC cancels.
    """
    sv, fv, nv, kb, sel = step, fast_mult, num, keyboard, 0
    NF = 4  # number of fields
    MIN_S, MAX_S, MIN_F, MAX_F, MIN_N, MAX_N = 1, MAX_STEP, 1, 100, 1, 9
    dirty = True
    while True:
        if dirty:
            title = [
                f"Set workspace defaults        Video Frame Picker v{__version__}",
                "[up/down] field   [left/right or -/+] change   [Enter/o] save   [q/ESC] cancel",
                f"file: {DEFAULTS_PATH}",
            ]
            # N and keyboard are last: the least frequently changed settings.
            body = [
                (f"step (frames moved per <-/->)           : {sv}",
                 (255, 255, 255) if sel == 0 else (190, 190, 190)),
                (f"Shift+direction speed (x step)          : {fv}x",
                 (255, 255, 255) if sel == 1 else (190, 190, 190)),
                (f"N  (numbered frames recorded per video) : {nv}    (keys reach slots 1..9)",
                 (255, 255, 255) if sel == 2 else (190, 190, 190)),
                (f"keyboard layout (for shift+digit)       : {kb}   (left/right toggles jis/us)",
                 (255, 255, 255) if sel == 3 else (190, 190, 190)),
            ]
            cv2.imshow(WINDOW, _menu_canvas(title, body, sel))
            dirty = False

        key = cv2.waitKeyEx(50)
        if key == -1:
            if _window_gone():
                return None
            continue
        ch = key & 0xFF
        if key in UP_KEYS or ch == ord("k"):
            sel = (sel - 1) % NF; dirty = True
        elif key in DOWN_KEYS or ch == ord("j"):
            sel = (sel + 1) % NF; dirty = True
        elif key in LEFT_KEYS or ch in (ord("-"), ord("_"), ord("[")):
            if sel == 0:
                sv = max(MIN_S, sv - 1)
            elif sel == 1:
                fv = max(MIN_F, fv - 1)
            elif sel == 2:
                nv = max(MIN_N, nv - 1)
            else:
                kb = "us" if kb == "jis" else "jis"
            dirty = True
        elif key in RIGHT_KEYS or ch in (ord("+"), ord("="), ord("]")):
            if sel == 0:
                sv = min(MAX_S, sv + 1)
            elif sel == 1:
                fv = min(MAX_F, fv + 1)
            elif sel == 2:
                nv = min(MAX_N, nv + 1)
            else:
                kb = "us" if kb == "jis" else "jis"
            dirty = True
        elif ch in (13, 10) or ch == ord("o"):  # save
            return sv, nv, fv, kb
        elif ch in (ord("q"), 27):
            return None


def max_recorded_slot(anns):
    """Highest 1-based slot index that holds data across all videos, counting both live picks
    and ones stashed by a lower N (0 if none). Used to note what a smaller N would hide."""
    m = 0
    for a in anns:
        for i, fr in enumerate(a.frames):
            if fr is not None:
                m = max(m, i + 1)
        if a.stash:
            m = max(m, max(a.stash))
    return m


def resize_annotations(anns, new_num):
    """Resize every annotation to new_num, stashing/restoring hidden picks (see Annotation.resize)."""
    for a in anns:
        a.resize(new_num)


# --------------------------------------------------------------------------- #
def parse_args():
    p = argparse.ArgumentParser(
        description="Visually pick N numbered frames per video and log their timestamps to CSV.")
    p.add_argument("folder", nargs="?", default=None,
                   help="folder containing the videos (optional; if omitted, an in-window "
                        "folder browser opens at startup)")
    p.add_argument("-n", "--num", type=int, default=None,
                   help="number of frames to record per video. If omitted, it defaults to the "
                        "existing CSV's column count when resuming (e.g. a CSV with frame_1..3 "
                        "-> 3), else the workspace default (see --set-defaults; 1 if unset).")
    p.add_argument("-o", "--output", default=None,
                   help=f"output CSV (default: <folder>/{DEFAULT_CSV_NAME})")
    p.add_argument("-e", "--ext", nargs="+", default=DEFAULT_EXTS,
                   help="video extensions, case-insensitive (default: " + " ".join(DEFAULT_EXTS) + ")")
    p.add_argument("-r", "--recursive", action="store_true", help="also search sub-folders")
    p.add_argument("--keyboard", choices=["jis", "us"], default=None,
                   help="keyboard layout for shift+digit. If omitted, uses the workspace "
                        "default (see --set-defaults; jis if unset).")
    p.add_argument("--set-defaults", action="store_true",
                   help=f"open a GUI to set this workspace's default step / N / shift speed / "
                        f"keyboard, save them to {DEFAULTS_NAME} (next to this script), and exit. "
                        f"No video folder is needed.")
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
    defaults = load_defaults(DEFAULTS_PATH)

    cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)

    # --set-defaults: edit and save the workspace defaults in the GUI, then exit (no videos).
    if a.set_defaults:
        res = edit_defaults(defaults["step"], defaults["num"], defaults["fast_mult"],
                            defaults["keyboard"])
        cv2.destroyAllWindows()
        if res is None:
            print("[abort] defaults unchanged.")
            return
        saved = save_defaults(DEFAULTS_PATH, *res)
        print(f"[done] saved defaults to {DEFAULTS_PATH}: {saved}")
        return

    # resolve the video folder: use the CLI argument, or open the in-window browser
    folder = a.folder
    if folder is None or not os.path.isdir(folder):
        if folder is not None:
            print(f"[warn] folder not found: {folder}; opening folder browser.")
        folder = browse_for_folder(os.getcwd(), a.ext)
        if folder is None:
            print("[abort] no folder selected.")
            cv2.destroyAllWindows()
            return
        print(f"[info] selected folder: {folder}")

    csv_path = a.output or os.path.join(folder, DEFAULT_CSV_NAME)
    keyboard = a.keyboard if a.keyboard is not None else defaults["keyboard"]
    shift_map = build_shift_map(keyboard)
    fast_mult = defaults["fast_mult"]  # shift+direction multiplier (runtime-adjustable via settings)

    # decide N: an explicit -n wins; otherwise the existing CSV's column count when resuming
    # (so a frame_1..frame_3 CSV uses N=3), otherwise the workspace default.
    inferred = infer_num_from_csv(csv_path)
    if a.num is not None:
        num = a.num
        if num < 1:
            print(f"[warn] num={num} is invalid; using 1.")
            num = 1
        if inferred and inferred != num:
            print(f"[warn] -n {num} overrides the existing CSV (N={inferred}); "
                  f"saving will rewrite it to N={num} (extra columns are dropped).")
    else:
        num = inferred if inferred >= 1 else defaults["num"]
        if inferred:
            print(f"[resume] existing CSV has N={inferred}; defaulting to N={num} "
                  f"(override with -n).")
    if num > 9:
        print(f"[warn] num={num}: only slots 1..9 are reachable by keys; 10+ cannot be recorded.")

    paths = collect_videos(folder, a.ext, a.recursive)
    if not paths:
        print(f"[error] no videos found: {folder} (ext={a.ext}, recursive={a.recursive})")
        return
    print(f"[info] processing {len(paths)} videos. N={num}, keyboard={keyboard}, CSV: {csv_path}")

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

    # resume: if a CSV existed, start from the first unprocessed (empty-status) video
    idx = 0
    if resuming:
        idx = next((i for i, a in enumerate(anns) if not a.status), 0)
        print(f"[resume] resuming from existing CSV. processed {done_count()}/{len(paths)}. "
              f"starting at first pending #{idx + 1} ({anns[idx].filename}).")

    step = defaults["step"]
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
                       step, show_help, input_buf, (done_count(), len(paths)), flash,
                       fast_mult=fast_mult)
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
        # --- navigation (shift = fast / fast_mult x step) ---
        elif ch in FAST_FWD_CHARS:   # shift+l / shift+. : fast forward
            cur_frame = min(cur_frame + step * fast_mult, video.total - 1)
            need_redraw = True
        elif ch in FAST_BACK_CHARS:  # shift+j / shift+, : fast backward
            cur_frame = max(cur_frame - step * fast_mult, 0)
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
        # --- settings menu (rarely-changed: N and shift speed) ---
        elif ch == ord("s"):
            res = edit_settings(num, fast_mult, max_recorded_slot(anns))
            if res is not None:
                new_num, fast_mult = res
                if new_num != num:
                    resize_annotations(anns, new_num)
                    num = new_num
                save_csv(csv_path, anns, num)
                flash = f"SAVED  settings: N={num}  shift={fast_mult}x"
                print(f"[settings] N={num}, shift_mult={fast_mult}")
            need_redraw = True
        # --- bust ---
        elif ch == ord("b"):
            ann.bust = not ann.bust
            if ann.bust:
                ann.frames = [None] * num
                ann.stash.clear()  # BUST clears all picks, including hidden ones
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
