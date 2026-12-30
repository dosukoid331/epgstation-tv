"""TSのPCR、PMT、音声PESを集計する。使い方: tsinfo.py ファイル[@サービスID]..."""

import itertools
import statistics
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

SEARCH_WIDTH = 282000  # バイト。アプリのPCR探索幅で、これより広いPCRの間隔を一覧にする


def analyze(arg):
    path, _, want = arg.partition("@")
    want = int(want) if want else None
    data = Path(path).read_bytes()
    n = len(data) // 188
    pmt_pid = None
    pmts = []  # （バイト位置, バージョン, PCRのPID, [（ストリーム形式, PID, コンポーネントタグ）]）
    last_pmt = None
    pcr_pid = None
    pcrs = []
    audio_pids = set()
    pes_total = {}
    pes_nopts = {}
    pes_start_not_sync = {}
    for i in range(n):
        o = i * 188
        p = data[o : o + 188]
        if p[0] != 0x47:
            continue
        pid = ((p[1] & 0x1F) << 8) | p[2]
        pusi = p[1] & 0x40
        afc = (p[3] >> 4) & 3
        pos = 4
        if afc & 2:
            alen = p[4]
            if alen and pid == pcr_pid and p[5] & 0x10:
                b = p[6:12]
                base = (
                    (b[0] << 25)
                    | (b[1] << 17)
                    | (b[2] << 9)
                    | (b[3] << 1)
                    | (b[4] >> 7)
                )
                pcrs.append((o, base))
            pos = 5 + alen
        if not afc & 1 or pos >= 188:
            continue
        pl = p[pos:]
        if pid == 0 and pusi and pmt_pid is None:
            sec = pl[1 + pl[0] :]
            slen = ((sec[1] & 0xF) << 8) | sec[2]
            for j in range(8, 3 + slen - 4, 4):
                prog = (sec[j] << 8) | sec[j + 1]
                if prog and (want is None or prog == want):
                    pmt_pid = ((sec[j + 2] & 0x1F) << 8) | sec[j + 3]
                    break
        elif pid == pmt_pid and pusi:
            sec = pl[1 + pl[0] :]
            if sec[0] != 2:
                continue
            slen = ((sec[1] & 0xF) << 8) | sec[2]
            sec = sec[: 3 + slen]
            ver = (sec[5] >> 1) & 0x1F
            pcr = ((sec[8] & 0x1F) << 8) | sec[9]
            pil = ((sec[10] & 0xF) << 8) | sec[11]
            j = 12 + pil
            es = []
            while j < len(sec) - 4:
                st = sec[j]
                epid = ((sec[j + 1] & 0x1F) << 8) | sec[j + 2]
                il = ((sec[j + 3] & 0xF) << 8) | sec[j + 4]
                d = sec[j + 5 : j + 5 + il]
                tags = []
                k = 0
                while k + 2 <= len(d):
                    if d[k] == 0x52:
                        tags.append(d[k + 2])
                    k += 2 + d[k + 1]
                es.append((st, epid, tuple(tags)))
                j += 5 + il
            key = (ver, pcr, tuple(es))
            if key != last_pmt:
                pmts.append((o, ver, pcr, es))
                last_pmt = key
            pcr_pid = pcr
            audio_pids = {e[1] for e in es if e[0] == 0x0F}
        elif pid in audio_pids and pusi and pl[:3] == b"\x00\x00\x01":
            pes_total[pid] = pes_total.get(pid, 0) + 1
            flags = pl[7]
            hlen = pl[8]
            if not flags & 0x80:
                pes_nopts[pid] = pes_nopts.get(pid, 0) + 1
            body = pl[9 + hlen :]
            if not (len(body) >= 2 and body[0] == 0xFF and body[1] & 0xF0 == 0xF0):
                pes_start_not_sync[pid] = pes_start_not_sync.get(pid, 0) + 1
    gaps = [b[0] - a[0] for a, b in itertools.pairwise(pcrs)]
    tgaps = [(b[1] - a[1]) / 90 for a, b in itertools.pairwise(pcrs)]
    dur = (pcrs[-1][1] - pcrs[0][1]) / 90000 if len(pcrs) > 1 else 0
    print(f"== {path.split('/')[-1]} size={len(data)} packets={n}")
    print(
        f"  PCR pid=0x{pcr_pid:x} count={len(pcrs)} bytes between PCRs: min={min(gaps)} median={statistics.median(gaps):.0f} max={max(gaps)}; ms: median={statistics.median(tgaps):.1f} max={max(tgaps):.1f}"
    )
    print(
        f"  bitrate by PCR={len(data) * 8 / dur / 1e6:.2f} Mbps over {dur:.1f} s; max PCR gap / search width {SEARCH_WIDTH} = {max(gaps) / SEARCH_WIDTH:.2f}"
    )
    wide = sorted(
        ((g, a[0], t) for a, g, t in zip(pcrs, gaps, tgaps) if g > SEARCH_WIDTH),
        reverse=True,
    )
    for g, off, t in wide[:3]:
        print(
            f"  PCR gap of {g} bytes, {t:.1f} ms @{off} ({off / len(data):.1%}); {len(wide)} gaps wider than the search width"
        )
    for off, ver, pcr, es in pmts:
        print(
            f"  PMT @{off} ({off / len(data):.0%}) v{ver} pcr=0x{pcr:x} "
            + " ".join(
                f"{st:02x}:0x{epid:x}{'/tag' + ','.join(f'{t:02x}' for t in tags) if tags else ''}"
                for st, epid, tags in es
            )
        )
    for pid in sorted(pes_total):
        print(
            f"  audio 0x{pid:x}: PES={pes_total[pid]} without PTS={pes_nopts.get(pid, 0)} not starting at ADTS sync={pes_start_not_sync.get(pid, 0)}"
        )


for f in sys.argv[1:]:
    analyze(f)
