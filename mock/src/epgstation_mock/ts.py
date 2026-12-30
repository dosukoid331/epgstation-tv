"""TSの長さと、ライブ配信を実時間の速度で送る処理"""

import subprocess
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path

PACKET = 188
PCR_HZ = 90000
PCR_WRAP = 1 << 33
MARK_INTERVAL = 0.1  # 速度を合わせる間隔（秒）
BURST = 1.0  # 最初にまとめて送る長さ（秒）。プレーヤーがすぐ再生を始められるようにする


@cache
def duration(path: Path) -> float:
    """秒。EPGStationと同じくffprobeで測る"""
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return float(out.strip())


@dataclass
class Timeline:
    path: Path
    size: int
    duration: float  # 最初のPCRから最後のPCRまでの秒数
    marks: list[tuple[int, float]]  # （PCRのパケットのバイト位置, 最初のPCRからの秒数）


@cache
def timeline(path: Path) -> Timeline:
    data = path.read_bytes()
    pcr_pid = None
    last = 0
    seconds = 0.0
    marks = []
    for o in range(0, len(data) - PACKET + 1, PACKET):
        # アダプテーションフィールドがあり、空でなく、PCRを含む
        if (
            not data[o + 3] & 0x20
            or not data[o + 4]
            or not data[o + 5] & 0x10
            or data[o] != 0x47
        ):
            continue
        pid = ((data[o + 1] & 0x1F) << 8) | data[o + 2]
        if pcr_pid is None:
            pcr_pid = pid
        elif pid != pcr_pid:
            continue
        pcr = int.from_bytes(data[o + 6 : o + 11], "big") >> 7
        if not marks:
            last = pcr
        seconds += ((pcr - last) % PCR_WRAP) / PCR_HZ
        last = pcr
        if not marks or seconds - marks[-1][1] >= MARK_INTERVAL:
            marks.append((o, seconds))
    if len(marks) < 2:
        raise ValueError(f"{path}: no PCR")
    return Timeline(path, len(data), seconds, marks)


def live(t: Timeline):
    """ファイルをPCRの速度に合わせて繰り返し返す。StreamingResponseは同期のジェネレーターを別スレッドで回すので、sleepで待ってよい"""
    start = time.monotonic() - BURST
    with open(t.path, "rb") as f:
        while True:
            f.seek(0)
            pos = 0
            for offset, seconds in t.marks[1:] + [(t.size, t.duration)]:
                yield f.read(offset - pos)
                pos = offset
                wait = start + seconds - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            start += t.duration
