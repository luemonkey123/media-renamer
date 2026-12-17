#!/usr/bin/env python3
"""
rename_media.py - rename photos and videos by what's in them, fully locally.

Uses a vision model running in Ollama (https://ollama.com) on this machine.
Nothing leaves your computer.

Usage:
    python3 rename_media.py ~/Pictures/trip            # rename everything in a folder
    python3 rename_media.py ~/Pictures/trip -r         # include subfolders
    python3 rename_media.py photo.jpg clip.mov         # specific files
    python3 rename_media.py ~/Pictures/trip --dry-run  # show names, change nothing
    python3 rename_media.py --undo ~/Pictures/trip     # undo the last run in that folder

Setup (once):  python3 install.py   (macOS / Linux / Windows; does all of the below)

Manual setup:
    1. Install Ollama, then:  ollama pull gemma3:4b
    2. pip install pillow pillow-heif rawpy pillow-jxl-plugin
         pillow-heif: iPhone .HEIC / .AVIF    rawpy: camera RAW (CR3, NEF, ARW, RAF, DNG...)
         pillow-jxl-plugin: JPEG XL          (all optional; other formats still work)
    3. For videos, install ffmpeg (Mac: brew install ffmpeg, Linux: apt install ffmpeg)
"""

import argparse
import base64
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

DEFAULT_MODEL = os.environ.get("RENAME_MEDIA_MODEL", "gemma3:4b")
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
if not OLLAMA_URL.startswith("http"):
    OLLAMA_URL = "http://" + OLLAMA_URL

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".apng", ".heic", ".heif", ".hif", ".avif", ".jxl",
    ".webp", ".bmp", ".tif", ".tiff", ".gif", ".psd", ".tga", ".ico", ".jp2", ".j2k", ".exr", ".hdr",
    ".dds", ".pcx", ".ppm", ".pgm", ".pbm", ".qoi",
}
# Camera RAW formats (read with rawpy / LibRaw)
RAW_EXTS = {
    ".cr3", ".cr2", ".crw",            # Canon
    ".nef", ".nrw",                    # Nikon
    ".arw", ".srf", ".sr2",            # Sony
    ".raf",                            # Fujifilm
    ".orf", ".ori",                    # Olympus / OM System
    ".rw2", ".rwl",                    # Panasonic / Leica
    ".pef", ".ptx",                    # Pentax
    ".dng",                            # Adobe / phones / DJI / Leica / Ricoh
    ".srw",                            # Samsung
    ".x3f",                            # Sigma
    ".3fr", ".fff",                    # Hasselblad
    ".iiq",                            # Phase One
    ".erf", ".mef", ".mos", ".kdc", ".dcr", ".k25", ".mrw", ".raw", ".rwz", ".gpr", ".bay", ".cap",
}
VIDEO_EXTS = {
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".3gp", ".3g2", ".mts", ".m2ts",
    ".mpg", ".mpeg", ".m2v", ".wmv", ".asf", ".flv", ".f4v", ".ogv", ".vob", ".mxf", ".dv",
    ".divx", ".rm", ".rmvb", ".lrv", ".insv", ".braw", ".r3d",
}
STILL_EXTS = IMAGE_EXTS | RAW_EXTS
# Files that travel with a photo/video and should get the same new name
SIDECAR_EXTS = {".xmp", ".aae", ".json", ".srt", ".thm"}

LOG_NAME = ".rename-media-log.jsonl"
MAX_SIDE = 768  # downscale before sending to the model: much faster, same result

PROMPT = (
    "Describe what is in this {kind} in {lo} to {hi} words, like a short file name. "
    "Focus on the main subject and what is happening. "
    "Reply with ONLY those words: lowercase, no punctuation, no extra text."
)

FILLER = {"a", "an", "the", "of", "this", "image", "photo", "picture", "video", "showing", "shows", "depicting"}


# --------------------------------------------------------------------------- helpers

def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def slugify(text, max_words, max_len=60):
    text = text.strip().splitlines()[0] if text.strip() else ""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s-]", " ", text)
    words = [w for w in re.split(r"[\s-]+", text) if w]
    # drop leading filler like "a photo of"
    while words and words[0] in FILLER:
        words.pop(0)
    words = [w for w in words if w not in {"a", "an", "the"}] or words  # keep names tight
    words = words[:max_words]
    slug = "-".join(words)
    if len(slug) > max_len:
        slug = slug[:max_len].rsplit("-", 1)[0]
    return slug or "untitled"


_plugins_loaded = False


def load_plugins():
    """Optional Pillow plugins for HEIC/AVIF and JPEG XL. Missing ones are fine."""
    global _plugins_loaded
    if _plugins_loaded:
        return
    _plugins_loaded = True
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        if hasattr(pillow_heif, "register_avif_opener"):
            pillow_heif.register_avif_opener()
    except Exception:
        pass
    try:
        import pillow_jxl  # noqa: F401  (registers .jxl on import)
    except Exception:
        pass


def to_jpeg_b64(im):
    from PIL import ImageOps
    im = ImageOps.exif_transpose(im)  # respect camera/phone rotation
    if im.mode in ("I;16", "I;16B", "I", "F"):
        im = im.point(lambda v: v / 256).convert("L")
    im = im.convert("RGB")
    im.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def raw_to_image(path):
    """Camera RAW -> PIL image. Uses the embedded JPEG preview (fast), else decodes the RAW."""
    try:
        import rawpy
    except ImportError:
        raise RuntimeError("RAW files need rawpy: pip install rawpy")
    from PIL import Image
    with rawpy.imread(str(path)) as raw:
        flip = raw.sizes.flip
        im = None
        try:
            thumb = raw.extract_thumb()
            if thumb.format == rawpy.ThumbFormat.JPEG:
                im = Image.open(io.BytesIO(thumb.data))
                im.load()
            elif thumb.format == rawpy.ThumbFormat.BITMAP:
                im = Image.fromarray(thumb.data)
            if im is not None and min(im.size) < 300:  # tiny thumbnail, not useful
                im = None
        except Exception:
            im = None
        if im is None:
            rgb = raw.postprocess(half_size=True, use_camera_wb=True, no_auto_bright=False)
            return Image.fromarray(rgb)  # postprocess already applies rotation
    # previews usually aren't rotated; apply the camera's orientation unless the JPEG has its own
    if im.getexif().get(0x0112, 1) == 1:
        im = {3: im.rotate(180, expand=True), 5: im.rotate(90, expand=True),
              6: im.rotate(-90, expand=True)}.get(flip, im)
    return im


def ffmpeg_still(path):
    """Last resort for odd formats: let ffmpeg decode it."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("unsupported format (installing ffmpeg may help)")
    with tempfile.TemporaryDirectory() as tmp:
        fp = Path(tmp) / "still.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1",
                        "-vf", f"scale='min({MAX_SIDE},iw)':-2", "-y", str(fp)], capture_output=True)
        if not fp.exists() or fp.stat().st_size == 0:
            raise RuntimeError("couldn't decode this file")
        return base64.b64encode(fp.read_bytes()).decode()


def image_to_b64(path):
    from PIL import Image
    load_plugins()
    ext = path.suffix.lower()
    if ext in RAW_EXTS:
        try:
            return to_jpeg_b64(raw_to_image(path))
        except Exception as raw_err:
            try:
                return ffmpeg_still(path)
            except Exception:
                raise raw_err
    try:
        with Image.open(path) as im:
            return to_jpeg_b64(im)
    except Exception as pil_err:
        try:
            return ffmpeg_still(path)
        except Exception:
            raise RuntimeError(f"can't read this image ({pil_err})")


def video_frames_b64(path, n=3):
    """Grab n frames spread across the video (at 20%, 50%, 80%)."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("videos need ffmpeg installed (brew install ffmpeg / apt install ffmpeg)")
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        duration = float(out.stdout.strip())
    except ValueError:
        duration = 0.0
    points = [duration * f for f in (0.2, 0.5, 0.8)][:n] if duration > 1 else [0]
    frames = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, t in enumerate(points):
            fp = Path(tmp) / f"f{i}.jpg"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path),
                 "-frames:v", "1", "-vf", f"scale='min({MAX_SIDE},iw)':-2", "-y", str(fp)],
                capture_output=True,
            )
            if fp.exists() and fp.stat().st_size > 0:
                frames.append(base64.b64encode(fp.read_bytes()).decode())
    if not frames:
        raise RuntimeError("couldn't read any frames from the video")
    return frames


def ollama(path, payload=None, timeout=300):
    req = urllib.request.Request(
        OLLAMA_URL + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def list_models():
    """Names of models downloaded in Ollama. Raises RuntimeError if Ollama isn't running."""
    try:
        tags = ollama("/api/tags", timeout=5)
    except (urllib.error.URLError, OSError):
        raise RuntimeError(f"can't reach Ollama at {OLLAMA_URL}. Is it installed and running? (https://ollama.com)")
    return sorted(m["name"] for m in tags.get("models", []))


def check_ollama(model):
    names = set(list_models())
    if model not in names and f"{model}:latest" not in names:
        raise RuntimeError(f"model '{model}' isn't downloaded. Run:  ollama pull {model}")


def load_images(path):
    """The JPEG(s) the model will look at, base64: one for a photo, 3 frames for a video."""
    if path.suffix.lower() in VIDEO_EXTS:
        return video_frames_b64(path)
    return [image_to_b64(path)]


def describe(path, model, lo, hi, images=None):
    is_video = path.suffix.lower() in VIDEO_EXTS
    if images is None:
        images = load_images(path)
    kind = "video (these are frames from it)" if is_video else "photo"
    resp = ollama("/api/chat", {
        "model": model,
        "stream": False,
        "keep_alive": "10m",
        "options": {"temperature": 0.2, "num_predict": 30},
        "messages": [{"role": "user", "content": PROMPT.format(kind=kind, lo=lo, hi=hi), "images": images}],
    })
    return resp["message"]["content"]


# --------------------------------------------------------------------------- file grouping

def collect(paths, recursive):
    files = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            it = p.rglob("*") if recursive else p.iterdir()
            files += [f for f in it if f.is_file() and not f.name.startswith(".")]
        elif p.is_file():
            files.append(p)
        else:
            print(f"skipping (not found): {p}", file=sys.stderr)
    return sorted(set(files))


def group_files(files):
    """
    Group files sharing a folder + base name (e.g. IMG_1234.HEIC + IMG_1234.MOV live photo,
    or photo.jpg + photo.xmp) so they're renamed together. The model looks at one 'primary'
    file per group: a photo if there is one, otherwise the video.
    """
    groups = defaultdict(list)
    for f in files:
        ext = f.suffix.lower()
        if ext in STILL_EXTS | VIDEO_EXTS | SIDECAR_EXTS:
            groups[(f.parent, f.stem)].append(f)
    result = []
    for (_, _), members in sorted(groups.items()):
        # RAW+JPEG pairs: look at the JPEG (faster), rename both
        imgs = [m for m in members if m.suffix.lower() in IMAGE_EXTS]
        raws = [m for m in members if m.suffix.lower() in RAW_EXTS]
        vids = [m for m in members if m.suffix.lower() in VIDEO_EXTS]
        primary = (imgs or raws or vids or [None])[0]
        if primary:  # ignore orphan sidecars
            result.append((primary, members))
    return result


def unique_stem(folder, stem, exts, taken):
    """Find stem, stem-2, stem-3... that's free for every extension in the group."""
    n = 1
    while True:
        cand = stem if n == 1 else f"{stem}-{n}"
        if all((folder / (cand + e)) not in taken and not (folder / (cand + e)).exists() for e in exts):
            return cand
        n += 1


def new_run_id():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


# "Locked" in Finder (Get Info) is the user-immutable flag. macOS/BSD only; elsewhere a no-op.
_LOCK = getattr(stat, "UF_IMMUTABLE", 0) | getattr(stat, "UF_APPEND", 0)


class LockedError(OSError):
    def __init__(self, files):
        super().__init__(f"locked in Finder: {', '.join(f.name for f in files)}")
        self.files = files


def is_locked(path):
    try:
        return bool(_LOCK and getattr(os.stat(path), "st_flags", 0) & _LOCK)
    except OSError:
        return False


def locked_members(members):
    return [m for m in members if is_locked(m)]


def rename_keep_lock(src, dst):
    """Rename even if the file is locked; it stays locked under its new name."""
    flags = getattr(os.stat(src), "st_flags", 0) if _LOCK else 0
    if not flags & _LOCK:
        src.rename(dst)
        return
    os.chflags(src, flags & ~_LOCK)
    try:
        src.rename(dst)
    finally:
        os.chflags(dst if dst.exists() else src, flags)


def rename_group(members, stem, run_id, taken, allow_locked=False):
    """
    Rename every file in a group to `stem` (made unique), log it for undo. Returns [(old, new)].
    Locked files raise LockedError unless allow_locked, in which case they're renamed and stay locked.
    """
    locked = locked_members(members)
    if locked and not allow_locked:
        raise LockedError(locked)
    folder = members[0].parent
    new_stem = unique_stem(folder, stem, [m.suffix for m in members], taken)
    done = []
    for m in members:
        new = folder / (new_stem + m.suffix)
        taken.add(new)
        rename_keep_lock(m, new)
        with open(folder / LOG_NAME, "a") as log:
            log.write(json.dumps({"run": run_id, "old": str(m), "new": str(new)}) + "\n")
        done.append((m, new))
    return done


# --------------------------------------------------------------------------- undo

def has_undo(folder):
    return (Path(folder).expanduser() / LOG_NAME).exists()


def undo(folder, out=print):
    """Undo the last run in `folder`. Returns how many files were restored."""
    folder = Path(folder).expanduser()
    log = folder / LOG_NAME
    if not log.exists():
        raise RuntimeError(f"nothing to undo in {folder}")
    entries = [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
    if not entries:
        log.unlink()
        raise RuntimeError("nothing to undo")
    last_run = entries[-1]["run"]
    to_undo = [e for e in entries if e["run"] == last_run]
    keep = [e for e in entries if e["run"] != last_run]
    done = 0
    for e in reversed(to_undo):
        src, dst = Path(e["new"]), Path(e["old"])
        if src.exists() and not dst.exists():
            rename_keep_lock(src, dst)
            out(f"  {src.name}  ->  {dst.name}")
            done += 1
        else:
            out(f"  can't restore {src.name} (missing, or {dst.name} already exists)")
    if keep:
        log.write_text("".join(json.dumps(e) + "\n" for e in keep))
    else:
        log.unlink()
    out(f"Undid {done} rename(s) from run {last_run}.")
    return done


# --------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Rename photos/videos by what's in them, using a local vision model.")
    ap.add_argument("paths", nargs="+", help="files and/or folders")
    ap.add_argument("-r", "--recursive", action="store_true", help="include subfolders")
    ap.add_argument("-n", "--dry-run", action="store_true", help="show new names without renaming")
    ap.add_argument("-m", "--model", default=DEFAULT_MODEL, help=f"Ollama vision model (default {DEFAULT_MODEL})")
    ap.add_argument("--words", default="3-6", help="description length, e.g. 2-4 (default 3-6)")
    ap.add_argument("--undo", action="store_true", help="undo the last run in the given folder")
    ap.add_argument("--unlock", action="store_true",
                    help="also rename files that are locked in Finder (they stay locked)")
    args = ap.parse_args()

    if args.undo:
        for p in args.paths:
            try:
                undo(p)
            except RuntimeError as e:
                die(str(e))
        return

    try:
        lo, hi = (int(x) for x in args.words.split("-"))
    except ValueError:
        die("--words should look like 3-6")

    try:
        import PIL  # noqa: F401
    except ImportError:
        die("needs Pillow: pip install pillow pillow-heif rawpy")

    groups = group_files(collect(args.paths, args.recursive))
    if not groups:
        die("no photos or videos found")
    try:
        check_ollama(args.model)
    except RuntimeError as e:
        die(str(e))

    run_id = new_run_id()
    taken = set()
    renamed = failed = 0
    start = time.time()

    for i, (primary, members) in enumerate(groups, 1):
        prefix = f"[{i}/{len(groups)}]"
        try:
            raw = describe(primary, args.model, lo, hi)
            stem = slugify(raw, hi)
        except Exception as e:
            print(f"{prefix} {primary.name}: failed ({e})")
            failed += 1
            continue

        if stem == primary.stem:
            print(f"{prefix} {primary.name}: already named, skipping")
            continue
        locked = locked_members(members)
        if locked and not args.unlock:
            print(f"{prefix} {primary.name}: locked in Finder, skipping (add --unlock to rename it anyway)")
            continue
        if args.dry_run:
            folder = primary.parent
            new_stem = unique_stem(folder, stem, [m.suffix for m in members], taken)
            for m in members:
                taken.add(folder / (new_stem + m.suffix))
                print(f"{prefix} {m.name}  ->  {new_stem + m.suffix}")
        else:
            for old, new in rename_group(members, stem, run_id, taken, allow_locked=args.unlock):
                print(f"{prefix} {old.name}  ->  {new.name}")
        renamed += 1

    took = time.time() - start
    verb = "Would rename" if args.dry_run else "Renamed"
    print(f"\n{verb} {renamed} item(s), {failed} failed, in {took:.0f}s.")
    if renamed and not args.dry_run:
        print("To undo:  rename-media --undo <folder>")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Files renamed so far are in the undo log.")
