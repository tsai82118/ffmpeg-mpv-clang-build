"""Native same-run ZIP and software-rendered Teletext acceptance."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

import teletext_smoke


def run(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, timeout=60)


def render(root):
    ff = str(root / "ffmpeg.exe")
    mpv = str(root / "mpv.com")
    print(teletext_smoke.check(root, lambda _, args: subprocess.run(
        [ff, *args], cwd=root, capture_output=True, text=True, timeout=30)))
    run([ff, "-v", "error", "-f", "lavfi", "-i", "color=black:s=720x576:r=10:d=9",
         "-f", "mpegts", "-i", "teletext.ts", "-map", "0:v", "-map", "1:s",
         "-c:v", "mpeg2video", "-c:s", "copy", "-metadata:s:s:0", "language=eng", "page.ts"], root)
    (root / "capture.lua").write_text("""
mp.observe_property("time-pos", "number", function(_, t)
    if t and t >= 3.5 then
        mp.set_property_native("pause", true)
        mp.msg.info("cue time=" .. t .. " track=" .. mp.get_property("sid"))
        mp.commandv("screenshot-to-file", "off.png", "video")
        mp.commandv("screenshot-to-file", "on.png", "subtitles")
        mp.commandv("quit", "0")
    end
end)
""", encoding="ascii")
    try:
        run([mpv, "--no-config", "--vo=null", "--ao=null", "--sid=1", "--teletext-page=100",
             "--log-file=render.log", "--script=capture.lua", "--osd-level=0", "page.ts"], root)
    finally:
        log = (root / "render.log").read_text(errors="replace")
        for line in log.splitlines():
            if any(k in line.lower() for k in ("teletext", "zvbi", "cue time", "screenshot", "[e]")):
                print(line[:300])
    if "cue time=" not in log or "track=1" not in log or not any(
            key in log.lower() for key in ("dvb_teletext", "libzvbi", "dvb teletext")):
        raise ValueError("Missing selected DVB Teletext track or cue time")

    def pixels(name):
        return run([ff, "-v", "error", "-i", name, "-vf", "scale=720:576", "-pix_fmt", "gray",
                    "-f", "rawvideo", "pipe:1"], root).stdout
    off, on = pixels("off.png"), pixels("on.png")
    changed = [i for i, (a, b) in enumerate(zip(off, on)) if b - a > 48]
    if len(off) != 720 * 576 or len(on) != len(off) or max(off) > 16 or len(changed) < 80 or min(changed) < 288 * 720:
        raise ValueError(f"page 100 bitmap mismatch ({len(changed)} changed pixels)")
    print("Teletext page 100 visible", len(changed), "pixels, rows", min(changed)//720, max(changed)//720)


def main(root):
    summary = json.loads((root / "summary.json").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        for name in ("ffmpeg", "mpv"):
            info = summary[name]
            archive = root / info["filename"]
            with archive.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != info["sha256"]:
                    raise ValueError("ZIP digest mismatch")
            args = ["-ExpectCuratedShaders", "-ExpectPlayerSuite"] if name == "mpv" else []
            subprocess.run(["pwsh", "-NoProfile", "-File", "scripts/Verify-WindowsBuild.ps1",
                            "-Target", str(archive), "-Package", name, "-License", "gpl",
                            "-Profile", "full", "-NoReport", *args], check=True)
            with zipfile.ZipFile(archive) as z:
                for exe in (["mpv.com", "mpv.exe"] if name == "mpv" else ["ffmpeg.exe"]):
                    z.extract(exe, tmp)
        render(Path(tmp))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
