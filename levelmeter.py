#!/usr/bin/env python3
"""stdin(s16le 48k, 1 또는 2채널) → stdout 으로 그대로 넘기면서
50 ms 마다 L/R peak·RMS(dBFS)를 UDP 로 백엔드(127.0.0.1:9101)에 보낸다.
UDP 라서 백엔드가 없어도 오디오 경로는 절대 막히지 않는다."""
import json
import socket
import sys

import numpy as np

KHZ = int(sys.argv[1]) if len(sys.argv) > 1 else 0
CH = int(sys.argv[2]) if len(sys.argv) > 2 else 2
MONO = len(sys.argv) > 3 and sys.argv[3] == "1"
RATE = 48000
FRAMES = RATE // 20            # 50 ms
CHUNK = FRAMES * 2 * CH        # 16bit × 채널
DEST = ("127.0.0.1", 9101)


def dbfs(v):
    return round(20 * np.log10(max(float(v), 1e-5)), 1)


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    while True:
        buf = inp.read(CHUNK)
        if not buf:
            break
        try:
            out.write(buf)
            out.flush()
        except BrokenPipeError:
            break
        n = len(buf) // (2 * CH) * (2 * CH)
        if n == 0:
            continue
        a = np.frombuffer(buf[:n], dtype="<i2").reshape(-1, CH).astype(np.float32) / 32768.0
        peak = np.abs(a).max(axis=0)
        rms = np.sqrt((a * a).mean(axis=0))
        r = CH - 1   # 모노면 L=R
        msg = json.dumps({"khz": KHZ, "mono": MONO,
                          "peak": [dbfs(peak[0]), dbfs(peak[r])],
                          "rms": [dbfs(rms[0]), dbfs(rms[r])]}).encode()
        try:
            sock.sendto(msg, DEST)
        except OSError:
            pass


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
