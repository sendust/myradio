#!/usr/bin/env python3
"""ngsoftfm 의 stderr 를 읽어
  - 0.5초마다 수신 지표(MPX SNR, 파일럿, 주파수 오차)를 UDP 로 백엔드(127.0.0.1:9101)에 보내고
  - 스테레오 검출/튜닝/오류 같은 이벤트 줄만 run/softfm.log 에 남긴다 (통계 줄은 버려 로그가 커지지 않음).

ngsoftfm 통계 줄 예:
  blk=  23  freq=100.003867MHz  ppm=-14.52  IF=-12.9dB  BB= -1.8dB  audio=-15.5dB  mpxsnr=  3.5dB  pilot=-0.1114
mpxsnr = 비어 있는 72~98 kHz MPX 대역 잡음이 최대 편이(75 kHz)보다 몇 dB 낮은가. 높을수록 깨끗한 수신.
"""
import json
import re
import socket
import sys
import time

KHZ = int(sys.argv[1]) if len(sys.argv) > 1 else 0
LOG = sys.argv[2] if len(sys.argv) > 2 else "/dev/null"
DEST = ("127.0.0.1", 9101)
EVENT = re.compile(r"stereo|error|fail|tuned for", re.I)
NUM = r"\s*([-+]?\d+(?:\.\d+)?)"
RX = {k: re.compile(k + "=" + NUM) for k in ("mpxsnr", "pilot", "ppm", "IF")}
RX_OPT = {k: re.compile(k + "=" + NUM) for k in ("width", "hicut")}   # 블렌드 상태 (패치된 ngsoftfm)


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    log = open(LOG, "a", buffering=1)
    acc, n, stereo, last = {"mpxsnr": 0.0, "pilot": 0.0, "ppm": 0.0, "IF": 0.0}, 0, False, time.monotonic()
    buf = b""
    last_opt = {}
    inp = sys.stdin.buffer.raw if hasattr(sys.stdin.buffer, "raw") else sys.stdin.buffer
    while True:
        chunk = inp.read(4096)
        if not chunk:
            break
        buf += chunk
        parts = re.split(rb"[\r\n]", buf)
        buf = parts.pop()
        for raw in parts:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("blk="):
                vals = {k: rx.search(line) for k, rx in RX.items()}
                if all(vals.values()):
                    for k, m in vals.items():
                        acc[k] += float(m.group(1))
                    for k, rx in RX_OPT.items():
                        m = rx.search(line)
                        if m:
                            last_opt[k] = float(m.group(1))
                    n += 1
            elif EVENT.search(line):
                log.write(line + "\n")
                if "got stereo" in line:
                    stereo = True
                elif "lost stereo" in line:
                    stereo = False
        now = time.monotonic()
        if n and now - last >= 0.5:
            msg = {"rf": 1, "khz": KHZ, "stereo": stereo,
                   "snr": round(acc["mpxsnr"] / n, 1),
                   "pilot": round(acc["pilot"] / n, 3),
                   "ppm": round(acc["ppm"] / n, 1),
                   "if": round(acc["IF"] / n, 1)}
            if "width" in last_opt:
                msg["width"] = round(last_opt["width"], 2)
                msg["hicut"] = round(last_opt["hicut"])
            try:
                sock.sendto(json.dumps(msg).encode(), DEST)
            except OSError:
                pass
            acc = {k: 0.0 for k in acc}
            n, last = 0, now


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
