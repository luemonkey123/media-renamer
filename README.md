# media-renamer

Rename photos and videos by what's in them, using a vision model that runs **entirely on your own computer** (via [Ollama](https://ollama.com)). Nothing is uploaded anywhere.

```
IMG_4821.CR3   ->  dog-catching-frisbee-in-park.cr3
MVI_0032.MP4   ->  kids-building-sandcastle-on-beach.mp4
```

## Setup

Needs Python 3. Then, from this folder:

```
python3 install.py      # macOS / Linux
python install.py       # Windows
```

On macOS the app's own files and Python environment go in `~/Library/Application Support/Media Renamer` (macOS won't let apps opened from Finder load code from Documents), so run the installer again after changing the code.

The installer sets up Ollama, ffmpeg, the vision model (`gemma3:4b`, ~3 GB), a private Python environment, the Media Renamer window app, and `rename-media` / `rename-media-gui` commands. It's safe to run again.

## Window app

Open **Media Renamer** (the installer puts `Media Renamer.app` in this folder on a Mac, a menu entry on Linux, and a Start Menu shortcut on Windows), or run `rename-media-gui`.

1. Drop a folder (or some files) on the window, or click **Choose Folder…**
2. It describes each item with the local model; click a row to see the preview and what the model said
3. Double-click any new name to change it, untick anything you want to leave alone
4. Click **Rename** — and **Undo Last Rename** if you change your mind

## Command line

```
rename-media ~/Pictures/trip --dry-run   # preview new names, change nothing
rename-media ~/Pictures/trip             # rename in place
rename-media ~/Pictures/trip -r          # include subfolders
rename-media --undo ~/Pictures/trip      # undo the last run in that folder
```

Options:

| Flag | What it does |
|---|---|
| `-n`, `--dry-run` | Show new names without renaming |
| `-r`, `--recursive` | Include subfolders |
| `--words 2-4` | Description length (default `3-6`) |
| `-m MODEL` | Use a different Ollama vision model, e.g. `qwen2.5vl:7b` |
| `--unlock` | Also rename files locked in Finder (they stay locked) |
| `--undo` | Reverse the last run (uses `.rename-media-log.jsonl` in the folder) |

Environment variables: `RENAME_MEDIA_MODEL` (default model), `OLLAMA_HOST` (if Ollama runs elsewhere).

## Formats

- **Camera RAW:** CR3, CR2, NEF, ARW, RAF, ORF, RW2, PEF, DNG, X3F, 3FR, IIQ and more (uses the embedded preview, so it's fast)
- **Photos:** JPEG, PNG, HEIC, AVIF, JPEG XL, WebP, TIFF, GIF, PSD, EXR, ...
- **Video:** MP4, MOV, MKV, AVI, WMV, MTS/M2TS, MPG, WebM, ... (3 frames sampled across the clip)
- Anything Pillow can't open gets one more try through ffmpeg.

Files that belong together are renamed together: Live Photos (`IMG_1234.HEIC` + `IMG_1234.MOV`), RAW+JPEG pairs, and sidecars (`.xmp`, `.aae`, ...). Files locked in Finder are flagged with 🔒; the window asks before renaming them (they stay locked). Duplicate descriptions get `-2`, `-3`, ... so nothing is overwritten.
