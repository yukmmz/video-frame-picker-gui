# Video Frame Picker GUI

*English / [日本語](README_ja.md)*

A small, keyboard-driven [OpenCV](https://opencv.org/) GUI to **visually pick `N` numbered
frames per video** and log their **timestamps** (frame index + seconds) to a CSV.

You point it at a folder of videos (or pick one in an **in-window folder browser** at
startup). For each video you scrub frame-by-frame and press a number key to record "this
frame is pick #k". It saves automatically, lets you undo, flag bad clips, switch between
videos without closing the window, and **resume** where you left off. Common settings
(`N`, step, shift-speed, keyboard) are adjustable **inside the window** — minimal
command-line flags needed.

> Example use case — an inclined-plane physics experiment: record when the box **starts
> moving** and when it **crosses the finish line** (two picks per clip), then compute the
> elapsed time from the CSV. The tool itself is generic: any task that needs a few
> human-judged frames per video fits.

- **Single file**, no project layout — just `frame_picker.py`.
- **One dependency**: `opencv-python`.
- **No tkinter / no extra GUI toolkit** — everything (folder browser, settings menu, the
  picker itself) is drawn in the OpenCV window.
- **In-window settings** (key `s`) and an optional **per-workspace defaults** file
  (`--set-defaults`) so you rarely need command-line flags.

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
uv run python frame_picker.py /path/to/videos
# or just `uv run python frame_picker.py` and pick the folder in the window
```

### Option B — with plain pip

```bash
git clone https://github.com/yukmmz/video-frame-picker-gui.git
cd video-frame-picker-gui

python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install opencv-python

python frame_picker.py /path/to/videos
```

---

## Usage

```text
uv run python frame_picker.py [VIDEO_FOLDER] [-e EXT ...] [--keyboard jis|us] [-n N] [-o CSV] [-r]
uv run python frame_picker.py --set-defaults     # set workspace defaults in the GUI, then exit
```

> Commands here use `uv run python` (the uv workflow). If you installed with plain pip or
> activated a venv, drop the `uv run` and just use `python` (e.g. `python frame_picker.py ...`).

**Common arguments** — usually all you need:

| Argument | Meaning | Default |
|---|---|---|
| `VIDEO_FOLDER` | Folder containing the videos. **Optional** — if omitted, an in-window folder browser opens at startup. | folder browser |
| `-e`, `--ext` | Video extensions to scan (case-insensitive) | `mp4 mov avi mkv m4v webm` |
| `--keyboard` | Layout for `shift`+digit (`jis` / `us`). Omit to use the workspace default. | `jis` |

**Other arguments** — mostly set inside the window or auto-handled, so rarely passed:

| Argument | Meaning | Default |
|---|---|---|
| `-n`, `--num` | Picks per video. **Normally set in the GUI** (settings menu, key `s`) and auto-detected from an existing CSV when resuming. | CSV columns → workspace default → `1` |
| `-o`, `--output` | Output CSV path (rarely needed) | `<VIDEO_FOLDER>/frame_timing.csv` |
| `-r`, `--recursive` | Also search sub-folders | off |
| `--set-defaults` | Set this workspace's default `step` / `N` / shift-speed / keyboard in a GUI, then exit (no folder needed). See [Settings & defaults](#settings--defaults). | — |

`step` and the `shift`+direction **speed** are not command-line flags at all — set them in the
window (and persist them with `--set-defaults`).

Examples:

```bash
# point at a folder (N, step, etc. set in the window)
uv run python frame_picker.py ./clips

# launch with no folder and pick it in the in-window browser
uv run python frame_picker.py

# only .mp4, recurse into sub-folders, US keyboard
uv run python frame_picker.py ./clips -e mp4 -r --keyboard us

# set this workspace's defaults once, in the GUI
uv run python frame_picker.py --set-defaults
```

---

## Settings & defaults

Most configuration lives **in the window**, not on the command line:

- **Folder browser** — start with no `VIDEO_FOLDER` and a browser opens: `↑`/`↓` move,
  `Enter`/`→` open a sub-folder, `Backspace`/`←` go up, `o` choose the current folder,
  `q`/`ESC` cancel. The video count of each folder is shown to help you pick.
- **Settings menu (`s`)** — change, live, the **`shift`+direction speed** and **`N`**
  (frames recorded per video). `↑`/`↓` select a field, `←`/`→` (or `-`/`+`) change it,
  `Enter` applies, `q`/`ESC` cancels. Lowering `N` hides the extra picks but **keeps them in
  memory** — raising `N` again this session restores them.
- **Per-workspace defaults (`--set-defaults`)** — opens a GUI to set the default `step`,
  `N`, `shift`+direction speed, and keyboard layout, saved to `frame_picker.defaults.json`
  next to the script (**git-ignored**, so it stays local). On the next run those become the
  defaults; you never need to edit the file by hand. If the file is missing or malformed,
  the built-in defaults are used.

**Where a value comes from**, highest priority first:

- `step`, shift-speed, keyboard → explicit CLI flag → defaults file → built-in.
- `N` → explicit `-n` → **existing CSV's column count when resuming** → defaults file → `1`.

The CSV-column rule means re-running on an existing CSV keeps the same number of picks and
never silently drops columns.

---

## Keys

| Key | Action |
|---|---|
| `1` … `N` | Record the current frame as **pick #k** (e.g. at frame 143, pressing `3` stores 143 as pick #3) |
| `shift`+`1` … `N` | Clear pick #k (set to empty) |
| `→` / `l` / `.` | Step **forward** by `step` frames |
| `←` / `j` / `,` | Step **backward** by `step` frames |
| `shift`+`l`/`.` (`L`/`>`) | **Fast forward** — step × the shift-speed (default 3×) |
| `shift`+`j`/`,` (`J`/`<`) | **Fast backward** — step × the shift-speed |
| `g` | Jump to the first frame |
| `]` / `+` | `step` **+1** |
| `[` / `-` | `step` **−1** |
| `f` | Type the step size directly (digits → `Enter` to confirm, `ESC` to cancel, `Backspace` to delete) |
| `s` | Open the **settings menu** (`N`, shift-speed) |
| `b` | Flag this clip as **BUST** (press again to un-flag; clears all picks) |
| `n` | Next video |
| `p` | Previous video |
| `w` | Save CSV manually (saving is automatic on every edit anyway) |
| `h` | Toggle the on-screen help overlay |
| `q` / `ESC` | Quit (also saves) |

> **Why `L`/`J` for fast moves?** OpenCV can't reliably tell whether `shift` is held on the
> arrow keys (especially on macOS), so the fast moves are bound to the shifted forms of the
> letter/punctuation aliases — `shift`+`l` produces `L`, etc. — which work everywhere.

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

When resuming, **`N` defaults to that CSV's column count** (a `frame_1..frame_3` CSV resumes
at `N = 3`), so you don't need to remember the `-n` you used — and re-running without `-n`
never silently drops columns. Pass `-n` explicitly to override.

---

## Note on `shift`+digit and keyboard layout

OpenCV reports the *character* produced, not the modifier state, so `shift`+digit arrives as
a symbol (`!`, `@`, `#`, …) whose mapping depends on your keyboard layout. This tool supports
both **JIS** and **US** layouts via `--keyboard` (default `jis`, or your `--set-defaults`
value):

- Slots **1–5** work on either layout (the symbols don't collide).
- Slots **6–9** depend on the layout — use a US keyboard? Pass `--keyboard us` once, or set it
  as the workspace default with `--set-defaults` so you never pass the flag again.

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
