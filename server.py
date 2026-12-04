#!/usr/bin/env python3
"""myradio 백엔드 — 표준 라이브러리만 사용.

  GET  /                       프런트엔드 (web/index.html)
  GET  /api/events[?sys=0]     SSE: hello / sys(1초) / nics / rf / tuner / stations
                               sys=0 이면 서버 상태(sys, nics)는 보내지 않음
  GET  /api/history            최근 5분 시스템 샘플
  GET  /api/stations           방송국 목록
  POST /api/stations           {"name": "...", "mhz": 107.7}  추가(같은 주파수면 이름 변경)
  DELETE /api/stations/<kHz>   삭제
  POST /api/stations/reset     기본 목록으로 되돌리기
  GET  /api/tuner              현재 튜너 상태
  GET  /api/nics               lo 를 뺀 NIC 와 IPv4 주소
"""
import json
import os
import queue
import socket
import subprocess
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
RUN = os.path.join(BASE, "run")
WEB = os.path.join(BASE, "web")
STATIONS_FILE = os.path.join(BASE, "stations.json")
DEFAULTS_FILE = os.path.join(BASE, "stations.default.json")
PORT = int(os.environ.get("RADIO_PORT", "8080"))
LEVEL_PORT = 9101
MTX_API = "http://127.0.0.1:9997"
HISTORY_SEC = 300          # 5분

os.makedirs(RUN, exist_ok=True)


# ---------------------------------------------------------------- SSE hub
STATUS_EVENTS = frozenset({"sys", "nics"})   # 서버 상태 패널용. 패널을 접은 클라이언트에는 보내지 않는다


class Hub:
    def __init__(self):
        self.clients = {}          # queue -> 받지 않을 이벤트 이름 집합
        self.lock = threading.Lock()

    def add(self, exclude=frozenset()):
        q = queue.Queue(maxsize=256)
        with self.lock:
            self.clients[q] = exclude
        return q

    def remove(self, q):
        with self.lock:
            self.clients.pop(q, None)

    def publish(self, event, data):
        with self.lock:
            targets = [q for q, ex in self.clients.items() if event not in ex]
        if not targets:
            return
        payload = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"))
        msg = f"event: {event}\ndata: {payload}\n\n".encode()
        for q in targets:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass  # 느린 클라이언트는 건너뛴다


hub = Hub()
history = deque(maxlen=HISTORY_SEC)
hist_lock = threading.Lock()


# ---------------------------------------------------------------- 시스템 지표
def read_cpu():
    v = list(map(int, open("/proc/stat").readline().split()[1:9]))
    return v[3] + v[4], sum(v)          # idle+iowait, total


def read_mem():
    m = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, val = line.split(":", 1)
            m[k] = int(val.split()[0])
    return m["MemTotal"], m.get("MemAvailable", m["MemFree"])


def default_iface():
    try:
        with open("/proc/net/route") as f:
            for line in f.readlines()[1:]:
                p = line.split()
                if p[1] == "00000000":
                    return p[0]
    except OSError:
        pass
    return None


def read_net(iface):
    with open("/proc/net/dev") as f:
        for line in f.readlines()[2:]:
            name, rest = line.split(":", 1)
            if name.strip() == iface:
                p = rest.split()
                return int(p[0]), int(p[8])
    return 0, 0


def read_nics():
    """lo 를 뺀 NIC 목록과 IPv4 주소. [{name, state, ipv4: ["a.b.c.d/nn"], default: bool}]"""
    try:
        out = subprocess.run(["ip", "-j", "addr", "show"], capture_output=True, timeout=3, check=True).stdout
        items = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    dflt = default_iface()
    nics = []
    for it in items:
        name = it.get("ifname", "")
        if not name or name == "lo" or "LOOPBACK" in it.get("flags", []):
            continue
        ipv4 = [f'{a["local"]}/{a["prefixlen"]}' for a in it.get("addr_info", []) if a.get("family") == "inet"]
        nics.append({"name": name, "state": it.get("operstate", "UNKNOWN"), "ipv4": ipv4, "default": name == dflt})
    return nics


nics_state = []
nics_lock = threading.Lock()


def nics_loop():
    """네트워크가 바뀔 수 있으므로 10초마다 다시 읽고, 바뀌면 SSE 로 알린다."""
    global nics_state
    while True:
        cur = read_nics()
        with nics_lock:
            changed = cur != nics_state
            nics_state = cur
        if changed:
            hub.publish("nics", cur)
        time.sleep(10)


def metrics_loop():
    iface = default_iface() or "lo"
    idle0, tot0 = read_cpu()
    rx0, tx0 = read_net(iface)
    t0 = time.monotonic()
    next_t = time.time() // 1 + 1
    tick = 0
    while True:
        time.sleep(max(0.0, next_t - time.time()))
        next_t += 1
        tick += 1
        if tick % 10 == 0:                  # 기본 경로 NIC 가 바뀌면 그래프 대상도 바꾼다
            new_iface = default_iface() or "lo"
            if new_iface != iface:
                iface = new_iface
                rx0, tx0 = read_net(iface)
        idle1, tot1 = read_cpu()
        rx1, tx1 = read_net(iface)
        t1 = time.monotonic()
        dt = max(t1 - t0, 1e-3)
        dtot = tot1 - tot0
        cpu = 100.0 * (1 - (idle1 - idle0) / dtot) if dtot > 0 else 0.0
        mt, ma = read_mem()
        sample = {
            "t": int(time.time()),
            "cpu": round(cpu, 1),
            "mem": round(100.0 * (mt - ma) / mt, 1),
            "memUsed": (mt - ma) // 1024,
            "memTotal": mt // 1024,
            "rx": int((rx1 - rx0) * 8 / dt),    # bit/s
            "tx": int((tx1 - tx0) * 8 / dt),
            "iface": iface,
        }
        idle0, tot0, rx0, tx0, t0 = idle1, tot1, rx1, tx1, t1
        with hist_lock:
            history.append(sample)
        hub.publish("sys", sample)


# ---------------------------------------------------------------- 수신 품질 (UDP)
last_rf = {"at": 0.0, "data": None}   # 최근 수신 품질 (sfmstat.py, 0.5초 간격)


def rf_loop():
    """sfmstat.py 가 보내는 수신 품질(UDP, 2Hz)을 SSE 로 중계. (오디오 레벨미터는 브라우저에서 계산)"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", LEVEL_PORT))
    while True:
        data, _ = s.recvfrom(2048)
        text = data.decode("utf-8", "replace")
        if text.startswith('{"rf"'):
            last_rf["at"], last_rf["data"] = time.time(), text
            hub.publish("rf", text)


# ---------------------------------------------------------------- 튜너 상태
tuner_state = {"khz": None, "mono": False, "flags": "", "path": None, "listeners": 0, "ready": False, "stereo": False}
tuner_lock = threading.Lock()


def read_tuner():
    khz, flags = None, ""
    try:
        pid = int(open(os.path.join(RUN, "tuner.pid")).read().strip())
        os.kill(pid, 0)
        parts = open(os.path.join(RUN, "current")).read().split()
        khz = int(parts[0])
        flags = parts[1] if len(parts) > 1 and parts[1] != "-" else ""   # m|b + h (run_radio.sh)
    except (OSError, ValueError, IndexError):
        pass
    mono = "m" in flags
    path = f"fm_{khz}{flags}" if khz else None
    listeners, ready = 0, False
    if khz:
        try:
            with urllib.request.urlopen(f"{MTX_API}/v3/paths/get/{path}", timeout=1) as r:
                p = json.load(r)
            ready = bool(p.get("ready"))
            listeners = len(p.get("readers") or [])
        except Exception:
            pass
    stereo = False
    if khz and not mono:
        try:
            with open(os.path.join(RUN, "softfm.log")) as f:
                for line in f:
                    if "got stereo" in line:
                        stereo = True
                    elif "lost stereo" in line:
                        stereo = False
        except OSError:
            pass
    return {"khz": khz, "mono": mono, "flags": flags, "path": path, "listeners": listeners, "ready": ready, "stereo": stereo}


def tuner_loop():
    global tuner_state
    last_pub = 0
    while True:
        st = read_tuner()
        with tuner_lock:
            changed = st != tuner_state
            tuner_state = st
        if changed or time.time() - last_pub > 10:
            hub.publish("tuner", st)
            last_pub = time.time()
        time.sleep(1)


# ---------------------------------------------------------------- 방송국 목록
st_lock = threading.Lock()


def load_stations():
    for path in (STATIONS_FILE, DEFAULTS_FILE):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            continue
    return []


def save_stations(lst):
    lst.sort(key=lambda s: s["khz"])
    tmp = STATIONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(lst, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATIONS_FILE)
    hub.publish("stations", lst)
    return lst


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "myradio/1.0"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 10000:
            return {}
        return json.loads(self.rfile.read(n))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self.send_file(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")
        if path == "/keepalive.mp4":
            return self.send_file(os.path.join(WEB, "keepalive.mp4"), "video/mp4", cache=True)
        if path == "/api/events":
            # ?sys=0 : 서버 상태(sys, nics)를 받지 않음 — 화면에서 서버 상태 패널을 접은 경우
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            want_status = "sys=0" not in query.split("&")
            return self.sse(want_status)
        if path == "/api/history":
            with hist_lock:
                return self.send_json(list(history))
        if path == "/api/stations":
            with st_lock:
                return self.send_json(load_stations())
        if path == "/api/nics":
            with nics_lock:
                return self.send_json(nics_state)
        if path == "/api/tuner":
            with tuner_lock:
                return self.send_json(tuner_state)
        self.send_error(404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/stations":
            try:
                d = self.read_json()
                name = str(d.get("name", "")).strip()[:40]
                khz = int(round(float(d["mhz"]) * 1000 / 10) * 10)
            except (KeyError, ValueError, TypeError):
                return self.send_json({"error": "이름과 주파수(MHz)를 확인하세요"}, 400)
            if not 76000 <= khz <= 108000:
                return self.send_json({"error": "FM 대역(76.0~108.0 MHz)만 가능합니다"}, 400)
            if not name:
                name = f"{khz / 1000:.1f} MHz"
            with st_lock:
                lst = [s for s in load_stations() if s["khz"] != khz]
                lst.append({"name": name, "khz": khz})
                return self.send_json(save_stations(lst))
        if path == "/api/stations/reset":
            with st_lock:
                try:
                    os.remove(STATIONS_FILE)
                except OSError:
                    pass
                return self.send_json(save_stations(load_stations()))
        self.send_error(404)

    def do_DELETE(self):
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/stations/"):
            try:
                khz = int(path.rsplit("/", 1)[1])
            except ValueError:
                return self.send_error(400)
            with st_lock:
                lst = [s for s in load_stations() if s["khz"] != khz]
                return self.send_json(save_stations(lst))
        self.send_error(404)

    def send_file(self, fpath, ctype, cache=False):
        """작은 정적 파일. 미디어 요소가 쓰는 Range 요청(206)도 처리한다."""
        try:
            with open(fpath, "rb") as f:
                body = f.read()
        except OSError:
            return self.send_error(404)
        total, start, end = len(body), 0, len(body) - 1
        rng = self.headers.get("Range", "")
        partial = rng.startswith("bytes=") and total > 0
        if partial:
            try:
                a, b = rng[6:].split(",")[0].split("-")
                if a:
                    start, end = int(a), (int(b) if b else total - 1)
                else:
                    start = max(0, total - int(b))
                end = min(end, total - 1)
                if start > end:
                    raise ValueError
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.end_headers()
                return
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-cache")
        self.end_headers()
        self.wfile.write(body[start:end + 1])

    def sse(self, want_status=True):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        q = hub.add(frozenset() if want_status else STATUS_EVENTS)
        try:
            hist = None
            if want_status:
                with hist_lock:
                    hist = list(history)
            with st_lock:
                stations = load_stations()
            with tuner_lock:
                tuner = dict(tuner_state)
            rf = json.loads(last_rf["data"]) if last_rf["data"] and time.time() - last_rf["at"] < 3 else None
            nics = None
            if want_status:
                with nics_lock:
                    nics = list(nics_state)
            hello = json.dumps({"now": time.time(), "status": want_status,
                                "history": hist, "stations": stations, "tuner": tuner, "rf": rf, "nics": nics,
                                "historySec": HISTORY_SEC}, ensure_ascii=False)
            self.wfile.write(f"retry: 3000\nevent: hello\ndata: {hello}\n\n".encode())
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    msg = b": ping\n\n"
                self.wfile.write(msg)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            hub.remove(q)


def main():
    global nics_state
    nics_state = read_nics()
    for fn in (metrics_loop, rf_loop, tuner_loop, nics_loop):
        threading.Thread(target=fn, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"myradio backend on :{PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
