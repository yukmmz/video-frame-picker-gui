# Video Frame Picker GUI

A small, keyboard-driven [OpenCV](https://opencv.org/) GUI to **visually pick `N` numbered
frames per video** and log their **timestamps** (frame index + seconds) to a CSV.

You point it at a folder of videos. For each video you scrub frame-by-frame and press a
number key to record "this frame is pick #k". It saves automatically, lets you undo,
flag bad clips, switch between videos without closing the window, and **resume** where you
left off.

> Example use case — an inclined-plane physics experiment: record when the box **starts
> moving** and when it **crosses the finish line** (two picks per clip), then compute the
> elapsed time from the CSV. The tool itself is generic: any task that needs a few
> human-judged frames per video fits.

- **Single file**, no project layout — just `frame_picker.py`.
- **One dependency**: `opencv-python`.
- **No tkinter / no extra GUI toolkit** — everything is drawn in the OpenCV window.

---

## Requirements

- Python ≥ 3.9
- `opencv-python` (pulls in `numpy` automatically)
- A desktop environment with a window server (the GUI opens a real window).

---

## Install & run

### Option A — with [uv](https://docs.astral.sh/uv/) (recommended)

```bash
git clone https://github.com/yukmmz/video-frame-picker-gui.git
cd video-frame-picker-gui

uv sync                                   # creates .venv and installs deps
uv run python frame_picker.py /path/to/videos -n 2
```

### Option B — with plain pip

```bash
git clone https://github.com/yukmmz/video-frame-picker-gui.git
cd video-frame-picker-gui

python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install opencv-python

python frame_picker.py /path/to/videos -n 2
```

---

## Usage

```text
python frame_picker.py VIDEO_FOLDER [-n N] [-o OUTPUT_CSV]
                       [-e EXT ...] [-r] [--keyboard jis|us]
```

| Argument | Meaning | Default |
|---|---|---|
| `VIDEO_FOLDER` | Folder containing the videos (**required**) | — |
| `-n`, `--num` | Number of frames to record per video (keys handle 1..9) | `1` |
| `-o`, `--output` | Output CSV path | `<VIDEO_FOLDER>/frame_timing.csv` |
| `-e`, `--ext` | Video extensions to scan (case-insensitive) | `mp4 mov avi mkv m4v webm` |
| `-r`, `--recursive` | Also search sub-folders | off |
| `--keyboard` | Layout for `shift`+digit (`jis` / `us`) | `jis` |

Examples:

```bash
# one pick per video (e.g. "moment of impact")
python frame_picker.py ./clips

# two picks per video, recurse into sub-folders, custom CSV
python frame_picker.py ./clips -n 2 -r -o ./results/timing.csv

# only .mp4, US keyboard for shift+digit
python frame_picker.py ./clips -e mp4 --keyboard us
```

---

## Keys

| Key | Action |
|---|---|
| `1` … `N` | Record the current frame as **pick #k** (e.g. at frame 143, pressing `3` stores 143 as pick #3) |
| `shift`+`1` … `N` | Clear pick #k (set to empty) |
| `→` / `l` / `.` | Step **forward** by `step` frames |
| `←` / `j` / `,` | Step **backward** by `step` frames |
| `g` | Jump to the first frame |
| `]` / `+` | `step` **+1** |
| `[` / `-` | `step` **−1** |
| `f` | Type the step size directly (digits → `Enter` to confirm, `ESC` to cancel, `Backspace` to delete) |
| `b` | Flag this clip as **BUST** (press again to un-flag; clears all picks) |
| `n` | Next video |
| `p` | Previous video |
| `w` | Save CSV manually (saving is automatic on every edit anyway) |
| `h` | Toggle the on-screen help overlay |
| `q` / `ESC` | Quit (also saves) |

The current frame, time, FPS, filename, per-pick values, and **which picks are still
pending** are shown on screen. A green **`SAVED`** badge appears top-right after each save
and stays until the next key press.

---

## Output CSV

One row per video. Columns scale with `N`:

```text
filename, fps, frame_1, sec_1, frame_2, sec_2, ..., frame_N, sec_N, status
```

| Column | Meaning |
|---|---|
| `filename` | Video file name |
| `fps` | Frames per second read from the video |
| `frame_k` | Frame index of pick #k (0-based), or empty |
| `sec_k` | Time of pick #k in seconds = `frame_k / fps`, or empty |
| `status` | `OK` (all `N` picks set), `BUST` (flagged), or empty (incomplete) |

Example (`N = 2`):

```csv
filename,fps,frame_1,sec_1,frame_2,sec_2,status
clip001.mp4,59.940060,42,0.700700,158,2.635971,OK
clip002.mp4,59.940060,30,0.500500,,,
clip003.mp4,59.940060,,,,,BUST
```

(top to bottom: complete, only pick #1 set, flagged as bust.)

Saving is **atomic** (write to a temp file, then replace), so an interrupted save will not
corrupt your CSV.

---

## Resume

If the output CSV already exists, it is loaded on startup and the session **resumes from
the first unprocessed video** (one whose status is still empty). Just stop (`q` or close the
window) and re-run the same command later — `OK` and `BUST` videos count as done, and the
on-screen `[done x/total videos]` shows your progress.

---

## Note on `shift`+digit and keyboard layout

OpenCV reports the *character* produced, not the modifier state, so `shift`+digit arrives as
a symbol (`!`, `@`, `#`, …) whose mapping depends on your keyboard layout. This tool supports
both **JIS** and **US** layouts via `--keyboard` (default `jis`):

- Slots **1–5** work on either layout (the symbols don't collide).
- Slots **6–9** depend on the layout — pass `--keyboard us` if you use a US keyboard.

If a key doesn't do what you expect, the terminal prints `[key] unknown code=... (ascii=...)`,
which makes it easy to identify and extend the mapping.

---

## Tips

- Videos are processed in sorted filename order.
- Frame seeking uses `CAP_PROP_POS_FRAMES`; for most H.264/MOV/MP4 files this is
  frame-accurate. Decoding near the very end can occasionally fail — the tool then keeps
  showing the last decoded frame instead of crashing.
- Large frames are downscaled to ≤ 1280 px wide for display only; recorded frame indices and
  times are unaffected.

---

## License

[MIT](LICENSE) © 2026 Yu Kamimizu
