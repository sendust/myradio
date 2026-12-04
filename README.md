# myradio

RTL-SDR 동글 하나로 만드는 개인 인터넷 FM 라디오. 모바일 웹에서 WebRTC 로 스테레오 청취.

- 청취자가 있을 때만 rtl-sdr 를 잡고(mediamtx `runOnDemand`), 없으면 5초 뒤 동글을 완전히 해제
- 잡음 줄이기: 스테레오 블렌드(약신호 시 스테레오 폭 자동 축소), 하이 블렌드(약신호 시 고음 자동 축소), 모노 강제 — 화면에서 켜고 끔
- 한국 FM 규격 디엠퍼시스 75 µs
- 스테레오 디지털 피크 레벨미터(브라우저에서 계산: dBFS 눈금, RMS/피크, 피크 홀드, CLIP), 수신 품질(MPX SNR), 모노 강제, 화면 꺼짐 재생 유지(Android)
- 서버 CPU / RAM / NIC 그래프와 NIC별 IPv4 (백엔드가 최근 5분 보관, 1분/5분 보기)
  - 서버 상태 패널을 접으면 그 화면에는 상태 데이터를 보내지 않음 (`/api/events?sys=0`)
- 녹음 (브라우저 MediaRecorder: 재연결돼도 한 파일, 방송을 바꾸면 파일 분할, WebM/Opus 또는 iOS MP4/AAC)
  - Chrome WebM 은 저장 전에 길이(Duration)·Cues·SeekHead 를 채워 플레이어에서 탐색 가능
- 수도권 FM 기본 목록, 방송국 추가/삭제

<img src="myradio_screenshot.png" alt="myradio 모바일 화면: 네잎클로버 재생 버튼, 93.9 MHz 스테레오·하이 블렌드 재생, dBFS 디지털 피크 레벨미터, 수신 품질 24.1 dB, 방송국 목록, 서버 상태 그래프" width="360">

## 구조

```
브라우저 ──WebRTC(WHEP :8889)──▶ mediamtx ── 경로 fm_<kHz>[m] 요청 시 run_radio.sh 실행
  run_radio.sh: rtl-sdr → ngsoftfm(288 kS/s, 스테레오 복조) → ffmpeg(Opus) → RTSP → mediamtx
                              └ stderr → sfmstat.py (수신 품질)
  sfmstat.py ──UDP :9101──▶ server.py(:8080) ──SSE──▶ 브라우저
  레벨미터: 브라우저가 받은 오디오를 Web Audio(AnalyserNode)로 직접 측정 — 서버 부하 없음
```

| 파일 | 역할 |
|---|---|
| `mediamtx.yml` | mediamtx 설정. 경로 `fm_<kHz>[m\|b][h]`: `fm_107700` = 107.7 MHz 스테레오, `m` = 강제 모노, `b` = 스테레오 블렌드, `h` = 하이 블렌드 (예: `fm_107700bh`) |
| `run_radio.sh` | 수신 파이프라인. 동글이 하나라 다른 경로가 요청되면 튜너를 넘겨줌 |
| `sfmstat.py` | ngsoftfm 통계에서 MPX SNR·파일럿을 2 Hz 로 전송, 이벤트 줄만 로그 |
| `server.py` | 백엔드(표준 라이브러리만): 웹, 방송국 API, SSE, 시스템 지표 |
| `web/index.html` | 모바일 프런트엔드 |
| `patches/ngsoftfm-myradio.patch` | ngsoftfm: RTL-SDR 전용 빌드, MPX 잡음 측정(`mpxsnr`), 디엠퍼시스 75 µs, 스테레오 블렌드(`-B`: SNR 30→15 dB 에서 스테레오→모노), 하이 블렌드(`-H`: SNR 22→10 dB 에서 16→5 kHz 저역통과) |
| `systemd/` | 서비스 파일 |

## 설치 (Ubuntu)

```sh
sudo apt install -y rtl-sdr librtlsdr-dev libusb-1.0-0-dev ffmpeg cmake make g++ \
                    libasound2-dev libboost-dev
# DVB 드라이버가 동글을 잡지 않게
printf 'blacklist dvb_usb_rtl28xxu\nblacklist rtl2832\nblacklist rtl2830\n' | sudo tee /etc/modprobe.d/blacklist-rtl.conf

cd ~/myradio
# mediamtx
mkdir -p mediamtx && curl -sL https://github.com/bluenviron/mediamtx/releases/download/v1.22.0/mediamtx_v1.22.0_linux_amd64.tar.gz | tar xz -C mediamtx
# ngsoftfm (패치 적용)
git clone https://github.com/f4exb/ngsoftfm.git softfm-src
(cd softfm-src && git apply ../patches/ngsoftfm-myradio.patch && mkdir -p build && cd build \
  && cmake .. -DCMAKE_BUILD_TYPE=Release -DCMAKE_POLICY_VERSION_MINIMUM=3.5 && make -j2)
mkdir -p bin && cp softfm-src/build/softfm bin/ngsoftfm

# 서비스 (경로와 사용자 sendust 는 환경에 맞게 수정)
sudo cp systemd/myradio-*.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now myradio-mediamtx myradio-web
```

접속: `http://<서버>:8080` — 포트 8080(웹), 8889/tcp(WHEP), 8189/udp(WebRTC). 인증이 없으니 LAN/Tailscale 안에서만 사용.

`run_radio.sh` 환경변수: `RADIO_GAIN`(기본 auto), `RADIO_SRATE`(288000), `RADIO_BITRATE`(128k), `RADIO_BITRATE_MONO`(64k).
