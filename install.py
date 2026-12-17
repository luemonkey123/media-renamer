#!/usr/bin/env python3
"""
One-time setup for rename_media.py. Works on macOS, Linux and Windows.

    macOS / Linux:   python3 install.py
    Windows:         python install.py

It installs Ollama and ffmpeg (if missing), downloads the vision model, makes a
private Python environment with the image libraries, and adds a `rename-media`
command. Safe to run again: it skips whatever is already done.
"""
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DIR = Path(__file__).resolve().parent
MODEL = os.environ.get("RENAME_MEDIA_MODEL", "gemma3:4b")
SYSTEM = platform.system()  # "Darwin", "Linux" or "Windows"
WIN = SYSTEM == "Windows"
MAC = SYSTEM == "Darwin"
LINUX = SYSTEM == "Linux"


def step(msg):
    print(f"\n==> {msg}", flush=True)


def run(cmd, check=True, **kw):
    print("    $ " + " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=check, **kw)


def sudo():
    if WIN or os.geteuid() == 0 or not shutil.which("sudo"):
        return []
    return ["sudo"]


def first_existing(paths):
    for p in paths:
        if p and Path(p).exists():
            return str(p)
    return None


# --------------------------------------------------------------------------- package managers

def find_brew():
    return first_existing([shutil.which("brew"), Path.home() / ".homebrew/bin/brew",
                           "/opt/homebrew/bin/brew", "/usr/local/bin/brew"])


def brew_install(pkg):
    brew = find_brew()
    if not brew:
        return False
    if run([brew, "list", pkg], check=False, capture_output=True).returncode != 0:
        run([brew, "install", pkg])
    return True


def linux_install(pkg):
    managers = [
        ("apt-get", ["apt-get", "install", "-y"]),
        ("dnf", ["dnf", "install", "-y"]),
        ("pacman", ["pacman", "-S", "--noconfirm", "--needed"]),
        ("zypper", ["zypper", "--non-interactive", "install"]),
        ("apk", ["apk", "add"]),
    ]
    for mgr, cmd in managers:
        if shutil.which(mgr):
            if mgr == "apt-get":
                run(sudo() + ["apt-get", "update"], check=False)
            return run(sudo() + cmd + [pkg], check=False).returncode == 0
    return False


def winget_install(pkg_id):
    if not shutil.which("winget"):
        return False
    r = run(["winget", "install", "--id", pkg_id, "-e",
             "--accept-source-agreements", "--accept-package-agreements"], check=False)
    # winget returns non-zero when the package is already installed; check separately
    return r.returncode == 0 or run(["winget", "list", "--id", pkg_id, "-e"],
                                    check=False, capture_output=True).returncode == 0


# --------------------------------------------------------------------------- ollama

def find_ollama():
    candidates = [shutil.which("ollama")]
    if WIN:
        candidates.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe")
    if MAC:
        candidates += ["/Applications/Ollama.app/Contents/Resources/ollama",
                       "/opt/homebrew/bin/ollama", "/usr/local/bin/ollama",
                       Path.home() / ".homebrew/bin/ollama"]
    if LINUX:
        candidates += ["/usr/local/bin/ollama", "/usr/bin/ollama"]
    return first_existing(candidates)


def ollama_up():
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    if not host.startswith("http"):
        host = "http://" + host
    try:
        urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=2)
        return True
    except Exception:
        return False


def install_ollama():
    step("Ollama")
    if find_ollama():
        print("    already installed")
        return find_ollama()
    if MAC:
        if not brew_install("ollama"):
            sys.exit("    Install Ollama from https://ollama.com/download (or install Homebrew), then run this again.")
    elif LINUX:
        if not shutil.which("curl"):
            linux_install("curl")
        run(["sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"])
    elif WIN:
        if not winget_install("Ollama.Ollama"):
            sys.exit("    Install Ollama from https://ollama.com/download, then run this again.")
    path = find_ollama()
    if not path:
        sys.exit("    Ollama installed but not found. Open a new terminal and run this again.")
    return path


def start_ollama(ollama):
    step("Starting Ollama")
    if ollama_up():
        print("    already running")
        return
    if MAC and find_brew() and run([find_brew(), "list", "ollama"], check=False,
                                   capture_output=True).returncode == 0:
        run([find_brew(), "services", "start", "ollama"], check=False)   # also starts at login
    elif MAC and Path("/Applications/Ollama.app").exists():
        run(["open", "-a", "Ollama"], check=False)
    elif LINUX and shutil.which("systemctl"):
        run(sudo() + ["systemctl", "enable", "--now", "ollama"], check=False)
    for _ in range(15):
        if ollama_up():
            return
        time.sleep(1)
    # fallback: run the server in the background ourselves
    print("    starting 'ollama serve' in the background")
    kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if WIN:
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([ollama, "serve"], **kw)
    for _ in range(30):
        if ollama_up():
            return
        time.sleep(1)
    sys.exit("    Couldn't start Ollama. Start it yourself (open the Ollama app, or run 'ollama serve') and run this again.")


def pull_model(ollama):
    step(f"Downloading vision model {MODEL} (about 3 GB the first time)")
    run([ollama, "pull", MODEL])


# --------------------------------------------------------------------------- ffmpeg

def install_ffmpeg():
    step("ffmpeg (for videos)")
    if shutil.which("ffmpeg"):
        print("    already installed")
        return
    ok = (brew_install("ffmpeg") if MAC else
          linux_install("ffmpeg") if LINUX else
          winget_install("Gyan.FFmpeg") if WIN else False)
    if not ok:
        print("    !! Couldn't install ffmpeg automatically. Photos will work; for videos install it from https://ffmpeg.org")


# --------------------------------------------------------------------------- python env

# On macOS the app's runtime lives outside ~/Documents: macOS blocks apps opened from Finder
# from reading Documents, so Python couldn't even load its own environment from this folder.
APP_HOME = Path.home() / "Library/Application Support/Media Renamer"
VENV = APP_HOME / ".venv" if MAC else DIR / ".venv"
APP_FILES = ["rename_media.py", "gui.py", "assets"]


def venv_python():
    return VENV / ("Scripts/python.exe" if WIN else "bin/python")


MAC_PYTHON = "3.13"  # well supported by PySide6


def find_uv():
    cands = [shutil.which("uv"), Path.home() / ".local/bin/uv", Path.home() / ".cargo/bin/uv"]
    brew = find_brew()
    if brew:
        cands.append(Path(brew).parent / "uv")
    return first_existing(cands)


def is_standalone_venv(venv):
    """True if the venv uses a uv-managed standalone Python (not a framework build)."""
    cfg = venv / "pyvenv.cfg"
    return cfg.exists() and "/uv/python/" in cfg.read_text()


def setup_venv_mac():
    """
    On macOS, Homebrew/python.org Python relaunches itself as a separate 'Python' app.
    macOS privacy rules then treat it as a different app from Media Renamer, so it gets
    refused access to ~/Documents, ~/Pictures etc. A standalone Python (from uv) runs as
    part of whatever launched it, so it shares Media Renamer's permissions.
    Returns the pip command to use, or None to fall back to the normal setup.
    """
    uv = find_uv()
    if not uv and brew_install("uv"):
        uv = find_uv()
    if not uv:
        print("    (uv not available; using the regular Python. The window app may not get folder access.)")
        return None
    venv = VENV
    venv.parent.mkdir(parents=True, exist_ok=True)
    if venv.exists() and not is_standalone_venv(venv):
        print("    rebuilding the environment with a standalone Python")
        shutil.rmtree(venv)
    if not venv_python().exists():
        r = run([uv, "venv", "--python", MAC_PYTHON, "--managed-python", venv], check=False)
        if r.returncode != 0:  # older uv
            run([uv, "venv", "--python", MAC_PYTHON, "--python-preference", "only-managed", venv])
    old = DIR / ".venv"   # environment from earlier versions, no longer used on macOS
    if old.exists():
        print(f"    removing the old environment in {old}")
        shutil.rmtree(old, ignore_errors=True)
    return [uv, "pip", "install", "--quiet", "--python", venv_python()]


def setup_venv():
    step("Python environment")
    pip = setup_venv_mac() if MAC else None
    if pip is None:
        if not venv_python().exists():
            r = run([sys.executable, "-m", "venv", VENV], check=False)
            if r.returncode != 0 and LINUX:
                # Debian/Ubuntu ship venv separately
                shutil.rmtree(VENV, ignore_errors=True)
                linux_install("python3-venv")
                run([sys.executable, "-m", "venv", VENV])
            elif r.returncode != 0:
                sys.exit("    Couldn't create a Python environment.")
        py = venv_python()
        run([py, "-m", "pip", "install", "-q", "--upgrade", "pip"])
        pip = [py, "-m", "pip", "install", "-q"]
    run(pip + ["--upgrade", "pillow", "pillow-heif", "rawpy"])
    if run(pip + ["pillow-jxl-plugin"], check=False).returncode != 0:
        print("    (JPEG XL support skipped; everything else works)")
    if run(pip + ["--upgrade", "PySide6"], check=False).returncode != 0:
        print("    (window app skipped: PySide6 isn't available here; the rename-media command still works)")


# --------------------------------------------------------------------------- command

def make_launchers():
    sh = DIR / "rename-media"
    sh.write_text('#!/bin/sh\nDIR="$(cd "$(dirname "$0")" && pwd)"\n'
                  f'exec "{venv_python()}" "$DIR/rename_media.py" "$@"\n')
    if not WIN:
        sh.chmod(0o755)
    with open(DIR / "rename-media.cmd", "w", newline="") as f:  # exact \r\n on every OS
        f.write('@echo off\r\n"%~dp0.venv\\Scripts\\python.exe" "%~dp0rename_media.py" %*\r\n')
    # window app
    gui = DIR / "rename-media-gui"
    gui.write_text('#!/bin/sh\nDIR="$(cd "$(dirname "$0")" && pwd)"\n'
                   f'exec "{venv_python()}" "$DIR/gui.py" "$@"\n')
    if not WIN:
        gui.chmod(0o755)
    with open(DIR / "rename-media-gui.cmd", "w", newline="") as f:
        f.write('@echo off\r\nstart "" "%~dp0.venv\\Scripts\\pythonw.exe" "%~dp0gui.py" %*\r\n')


def sync_app_files():
    """macOS: copy the program into ~/Library/Application Support/Media Renamer for the app to run."""
    if not MAC:
        return
    step("Copying the app's files to " + str(APP_HOME))
    APP_HOME.mkdir(parents=True, exist_ok=True)
    for name in APP_FILES:
        src, dst = DIR / name, APP_HOME / name
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
    print("    (run install.py again after changing the code, to update the app)")


def make_app_shortcut():
    """Something to double-click: a .app on Mac, a menu entry on Linux, a Start Menu shortcut on Windows."""
    step("Adding the Media Renamer app")
    if MAC:
        app = DIR / "Media Renamer.app"
        (app / "Contents/MacOS").mkdir(parents=True, exist_ok=True)
        exe = app / "Contents/MacOS/Media Renamer"
        # log output and show an alert on failure: apps opened from Finder have nowhere to print errors
        log = Path.home() / "Library/Logs/Media Renamer.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text(
            f'#!/bin/sh\nHOME_DIR="{APP_HOME}"\nLOG="{log}"\n'
            f'"{venv_python()}" "$HOME_DIR/gui.py" "$@" > "$LOG" 2>&1\n'
            'if [ $? -ne 0 ]; then\n'
            '  osascript -e \'display alert "Media Renamer couldn’t start" '
            'message "The error is saved in ~/Library/Logs/Media Renamer.log"\'\n'
            'fi\n')
        exe.chmod(0o755)
        (app / "Contents/Resources").mkdir(exist_ok=True)
        shutil.copy(DIR / "assets/icon.icns", app / "Contents/Resources/AppIcon.icns")
        (app / "Contents/Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            '  <key>CFBundleName</key><string>Media Renamer</string>\n'
            '  <key>CFBundleDisplayName</key><string>Media Renamer</string>\n'
            '  <key>CFBundleIdentifier</key><string>local.media-renamer</string>\n'
            '  <key>CFBundleExecutable</key><string>Media Renamer</string>\n'
            '  <key>CFBundlePackageType</key><string>APPL</string>\n'
            '  <key>CFBundleVersion</key><string>1.0</string>\n'
            '  <key>CFBundleIconFile</key><string>AppIcon</string>\n'
            '  <key>NSHighResolutionCapable</key><true/>\n'
            '</dict></plist>\n')
        # ad-hoc sign it: unsigned apps get silently refused access to ~/Documents, ~/Pictures etc.
        run(["codesign", "--force", "--deep", "--sign", "-", app], check=False)
        # forget any earlier refusal so macOS asks again on first launch
        run(["tccutil", "reset", "All", "local.media-renamer"], check=False, capture_output=True)
        run(["touch", app], check=False)  # make Finder pick up the new icon
        print(f"    {app}  (drag it to Applications or the Dock if you like)")
    elif LINUX:
        apps = Path.home() / ".local/share/applications"
        apps.mkdir(parents=True, exist_ok=True)
        (apps / "media-renamer.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Media Renamer\n"
            "Comment=Rename photos and videos by what's in them\n"
            f'Exec="{DIR}/rename-media-gui" %F\nIcon={DIR}/assets/icon.png\nTerminal=false\n'
            "Categories=Graphics;Utility;\n")
        print("    added 'Media Renamer' to your applications menu")
    elif WIN:
        programs = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"
        lnk = str(programs / "Media Renamer.lnk").replace("'", "''")
        target = str(DIR / ".venv/Scripts/pythonw.exe").replace("'", "''")
        script = str(DIR / "gui.py").replace("'", "''")
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut('" + lnk + "'); "
              f"$s.TargetPath='{target}'; $s.Arguments='\"{script}\"'; "
              f"$s.WorkingDirectory='{str(DIR)}'; "
              f"$s.IconLocation='{str(DIR / 'assets/icon.ico')}'; $s.Save()")
        run(["powershell", "-NoProfile", "-Command", ps], check=False)
        print("    added 'Media Renamer' to the Start Menu")


def add_command():
    step("Adding the rename-media command")
    if WIN:
        d = str(DIR).replace("'", "''")
        ps = ("$p=[string][Environment]::GetEnvironmentVariable('Path','User'); "
              f"if (-not (($p -split ';') -contains '{d}')) "
              f"{{ [Environment]::SetEnvironmentVariable('Path', ($p.TrimEnd(';') + ';{d}').TrimStart(';'), 'User'); 'added' }}")
        run(["powershell", "-NoProfile", "-Command", ps], check=False)
        return
    shell = Path(os.environ.get("SHELL", "")).name
    home = Path.home()
    rc = {"zsh": home / ".zshrc",
          "bash": home / (".bash_profile" if MAC else ".bashrc"),
          "fish": home / ".config/fish/config.fish"}.get(shell, home / ".profile")
    rc.parent.mkdir(parents=True, exist_ok=True)
    for name in ("rename-media", "rename-media-gui"):
        line = f"alias {name}='{DIR}/{name}'"
        existing = rc.read_text() if rc.exists() else ""
        if line in existing:
            print(f"    {name}: already in {rc}")
            continue
        with open(rc, "a") as f:
            f.write(("\n" if existing and not existing.endswith("\n") else "") + line + "\n")
        print(f"    {name}: added to {rc}")


def main():
    print(f"Setting up rename-media on {SYSTEM} ({platform.machine()})")
    ollama = install_ollama()
    start_ollama(ollama)
    pull_model(ollama)
    install_ffmpeg()
    setup_venv()
    sync_app_files()
    make_launchers()
    add_command()
    make_app_shortcut()
    print("\nAll set. Open the Media Renamer app, or in a NEW terminal window try:")
    print("    rename-media-gui                 (the window)")
    print("    rename-media <folder> --dry-run  (command line)")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(f"\nA step failed: {' '.join(map(str, e.cmd))}\nFix the error above and run this again.")
    except KeyboardInterrupt:
        sys.exit("\nCancelled.")
