"""Generate a small local MPEG-TS containing alternating page 100 and 101 DVB Teletext subtitles."""
from struct import pack

TEXT = "ZVBI PAGE TEST"
HAM = bytes.fromhex("15 02 49 5e 64 73 38 2f d0 c7 8c 9b a1 b6 fd ea")


def hamming(value):
    return bytes((HAM[value & 15], HAM[value >> 4]))


def unit(row, data, line):
    raw = hamming((row << 3) | 1) + data
    if len(raw) != 42:
        raise ValueError("invalid row size")
    return bytes((3, 44, 0xE0 | line, 0xE4)) + bytes(int(f"{n:08b}"[::-1], 2) for n in raw)


def packet(pid, counter, data):
    if len(data) > 184:
        raise ValueError("oversized TS payload")
    return pack(">BHB", 0x47, 0x4000 | pid, 0x10 | (counter & 15)) + data.ljust(184, b"\xff")


def section(data):
    crc = 0xffffffff
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04c11db7 if crc & 0x80000000 else 0)) & 0xffffffff
    return b"\x00" + data + pack(">I", crc)


def fixture():
    pat = section(bytes.fromhex("00 b0 0d 00 01 c1 00 00 00 01 e1 00"))
    pmt = section(bytes.fromhex("02 b0 19 00 01 c1 00 00 e1 01 f0 00 06 e1 01 f0 07 56 05 65 6e 67 11 00"))
    payload = bytearray()
    for i in range(8):
        payload += packet(0, i, pat) + packet(256, i, pmt)
        pts = (i + 1) * 90000
        # Adaptation-only packet preceding the subtitle PES. PCR lags PTS by 0.5s.
        clock = ((pts - 45000) << 15) | 0x7e00
        pcr = pack(">BHB", 0x47, 257, 0x20 | ((i - 1) & 15)) + bytes((183, 0x10))
        payload += (pcr + clock.to_bytes(6, "big")).ljust(188, b"\xff")
        timestamp = bytes((0x21, (pts >> 22) & 255, ((pts >> 14) & 254) | 1,
                           (pts >> 7) & 255, ((pts << 1) & 254) | 1))
        pes = bytes.fromhex("00 00 01 bd 00 b2 84 80 24") + timestamp + b"\xff" * 31 + b"\x10"
        header = b"".join(hamming(n) for n in (i % 2, 0x80, 0x80, 1)) + b" " * 32
        row = (b"\x0b" + TEXT.encode() + b"\x0a").ljust(40)
        row = bytes(n if n.bit_count() & 1 else n | 128 for n in row)
        pes += unit(0, header, 7) + unit(20, row, 8) + unit(21, b" " * 40, 9)
        payload += packet(257, i, pes)
    return bytes(payload)


ARGS = ["-nostdin", "-v", "error", "-f", "mpegts", "-c:s", "libzvbi_teletextdec",
        "-txt_duration", "1000", "-txt_format", "text", "-txt_page", "subtitle", "-i", "teletext.ts", "-map", "0:s:0",
        "-c:s", "srt", "-f", "srt", "pipe:1"]


def check(directory, run):
    (directory / "teletext.ts").write_bytes(fixture())
    result = run("ffmpeg.exe", ARGS)
    expected = "\n\n".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i+1},000\n{TEXT}" for i in range(1, 8))
    if result.returncode or result.stderr.strip() or result.stdout.replace("\r\n", "\n").strip() != expected:
        raise RuntimeError(f"Teletext decode failed ({result.returncode}): {result.stderr[:400]} {result.stdout[:400]}")
    return "7 exact DVB Teletext cues"
