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

The installer sets up Ollama, ffmpeg, the vision model (`gemma3:4b`, ~3 GB), a private Python environment, and a `rename-media` command. It's safe to run again.

## Usage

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
| `--undo` | Reverse the last run (uses `.rename-media-log.jsonl` in the folder) |

Environment variables: `RENAME_MEDIA_MODEL` (default model), `OLLAMA_HOST` (if Ollama runs elsewhere).

## Formats

- **Camera RAW:** CR3, CR2, NEF, ARW, RAF, ORF, RW2, PEF, DNG, X3F, 3FR, IIQ and more (uses the embedded preview, so it's fast)
- **Photos:** JPEG, PNG, HEIC, AVIF, JPEG XL, WebP, TIFF, GIF, PSD, EXR, ...
- **Video:** MP4, MOV, MKV, AVI, WMV, MTS/M2TS, MPG, WebM, ... (3 frames sampled across the clip)
- Anything Pillow can't open gets one more try through ffmpeg.

Files that belong together are renamed together: Live Photos (`IMG_1234.HEIC` + `IMG_1234.MOV`), RAW+JPEG pairs, and sidecars (`.xmp`, `.aae`, ...). Duplicate descriptions get `-2`, `-3`, ... so nothing is overwritten.
