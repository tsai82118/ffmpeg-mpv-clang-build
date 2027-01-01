"""Short local fixtures for native Windows FFmpeg and ffprobe. No external URLs."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


def smoke(directory, *, suite=False, long_path=False):
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)

        def ff(*args):
            subprocess.run([directory / "ffmpeg.exe", "-nostdin", "-v", "error", "-y", *args],
                           cwd=cwd, timeout=90, check=True)

        def payload(*args):
            return subprocess.check_output([directory / "ffmpeg.exe", "-nostdin", "-v", "error",
                                            *args, "pipe:1"], cwd=cwd, timeout=90)

        def probe(name):
            return json.loads(subprocess.check_output(
                [directory / "ffprobe.exe", "-v", "error", "-show_streams", "-show_chapters",
                 "-show_packets", "-show_entries", "packet=stream_index,pts,dts,duration",
                 "-of", "json", name], cwd=cwd, timeout=60))

        def check(ok, label):
            if not ok:
                raise RuntimeError(label)
            print("[OK]", label)

        tone = ["-f", "lavfi", "-i", "sine=sample_rate=48000:duration=1"]
        video = ["-f", "lavfi", "-i", "testsrc2=size=128x96:rate=8:duration=1"]
        ff(*tone, "-c:a", "aac", "-hls_time", "0.3", "-hls_list_size", "0", "local.m3u8")
        ff("-i", "local.m3u8", "-c", "copy", "聲音.m4a")
        src, dst = probe("local.m3u8"), probe("聲音.m4a")
        check(dst["streams"][0]["codec_name"] == "aac" and
              len(src["packets"]) == len(dst["packets"]) >= 47, "HLS AAC packet count")
        ff(*video, "-c:v", "libvpx-vp9", "-threads", "2", "-speed", "6", "source.webm")
        ff("-i", "source.webm", "-c", "copy", "video.mkv")
        pkt = probe("video.mkv")["packets"]
        check(len(pkt) == 8 and all(a[k] < b[k] for a, b in zip(pkt, pkt[1:])
                                     for k in ("pts", "dts")), "VP9 timestamps")
        ff(*video, "-c:v", "libx265", "-preset", "ultrafast", "-x265-params",
           "pools=1:frame-threads=1:log-level=error", "-f", "flv", "hevc.flv")
        ff("-i", "hevc.flv", "-c", "copy", "hevc.mp4")
        hevc = probe("hevc.mp4")
        check(hevc["streams"][0]["codec_name"] == "hevc" and len(hevc["packets"]) == 8,
              "HEVC in FLV")
        (cwd / "sub.vtt").write_bytes("WEBVTT\n\n00:00.000 --> 00:00.800\n字幕\n".encode())
        (cwd / "meta.txt").write_bytes(b";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=800\ntitle=Test\n")
        target = cwd / "測試.mkv"
        if long_path:
            target = cwd.joinpath(*(["local-video-fixture"] * 14), "測試.mkv")
            target.parent.mkdir(parents=True)
        ff("-i", "video.mkv", "-i", "sub.vtt", "-i", "meta.txt", "-map", "0:v", "-map", "1:s",
           "-map_chapters", "2", "-c", "copy", target)
        check(target.is_file() and target.stat().st_size > 0, "Output visible to Windows host")
        result = probe(target)
        check(result["chapters"][0]["tags"]["title"] == "Test" and
              result["streams"][1]["codec_name"] == "webvtt" and
              any(p["stream_index"] == 1 for p in result["packets"]),
              f"WebVTT, chapter and Unicode path ({len(str(target))} characters)")
        if suite:
            def decode(name, *options, frames=1):
                check((cwd / name).stat().st_size > 0, "Host readback " + name)
                rows = payload(*options, "-i", name, "-frames:v", str(frames), "-f", "framemd5")
                check(sum(row.startswith(b"0,") for row in rows.splitlines()) == frames,
                      f"Decoded {frames} frame(s) from {name}")

            for enc, ext in (("libwebp", "webp"), ("libtheora", "ogv"), ("libxvid", "avi"),
                             ("libastcenc", "astc"), ("hap", "mov")):
                ff(*video, "-frames:v", "1", "-c:v", enc, "test." + ext)
                decode("test." + ext)
                print("[OK]", enc)
            ff(*video, "-frames:v", "3", "-c:v", "libwebp_anim", "animation.webp")
            webp = payload("-f", "data", "-i", "animation.webp", "-map", "0", "-c", "copy", "-f", "data")
            check(webp == (cwd / "animation.webp").read_bytes(), "WebP host and FFmpeg readback")
            check(webp[:4] == b"RIFF" and webp[8:12] == b"WEBP" and
                  b"ANIM" in webp and webp.count(b"ANMF") >= 2, "Animated WebP container")
            # Exercise AVS2 without B-frame reordering. See docs/m2d.md for the separate DTS issue.
            ff("-f", "lavfi", "-i", "testsrc2=size=128x96:rate=25:duration=1",
               "-frames:v", "8", "-threads", "2", "-c:v", "libxavs2", "-bf", "0",
               "-f", "avs2", "test.avs2")
            decode("test.avs2", "-threads", "2", "-c:v", "libdavs2", frames=8)
            for enc, rate, bitrate in (("libopencore_amrnb", "8000", "12200"),
                                       ("libvo_amrwbenc", "16000", "12650")):
                ff(*tone, "-ac", "1", "-ar", rate, "-c:a", enc, "-b:a", bitrate, "test.amr")
                pcm = payload("-c:a", "libopencore_amrnb" if rate == "8000" else "libopencore_amrwb",
                              "-i", "test.amr", "-f", "s16le")
                check(len(pcm) >= int(rate), enc)
            ff(*tone, "-af", "rubberband=tempo=1.1,aformat=channel_layouts=stereo,bs2b",
               "-ar", "8000", "-ac", "1", "-c:a", "libgsm", "test.gsm")
            ff("-i", "test.gsm", "-f", "null", "-")
            print("[OK] Rubber Band, BS2B and GSM")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--suite", action="store_true")
    parser.add_argument("--long-path", action="store_true")
    options = parser.parse_args()
    smoke(options.directory.resolve(), suite=options.suite, long_path=options.long_path)
