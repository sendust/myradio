#!/bin/bash
# mediamtx runOnDemand 로 실행됨:  run_radio.sh <kHz> <mtx_path> [flags]
#   경로 fm_107700 = 스테레오, fm_107700m = 강제 모노(스테레오 복조 끔: 약한 신호에서 잡음 감소)
#   flags: m = 모노 강제 | b = 스테레오 블렌드 (둘 중 하나), h = 하이 블렌드   예: fm_93900bh
# rtl-sdr → ngsoftfm(스테레오 복조) → ffmpeg(Opus) → mediamtx   (레벨미터는 브라우저에서 계산)
set -u
KHZ="$1"
MTX_PATH="$2"
FLAGS="${3:-}"
[[ "$FLAGS" =~ ^(m|b)?h?$ ]] || { echo "[run_radio $KHZ] 잘못된 옵션: $FLAGS" >&2; exit 1; }
MONO=0;   [[ "$FLAGS" == *m* ]] && MONO=1
SBLEND=0; [[ "$FLAGS" == *b* ]] && SBLEND=1
HBLEND=0; [[ "$FLAGS" == *h* ]] && HBLEND=1
DIR="$(cd "$(dirname "$0")" && pwd)"
RUN="$DIR/run"
PIDFILE="$RUN/tuner.pid"
mkdir -p "$RUN"

log() { echo "[run_radio $KHZ] $*" >&2; }

# FM 방송 대역만 허용 (76.0 ~ 108.0 MHz)
if (( KHZ < 76000 || KHZ > 108000 )); then
    log "주파수 범위 밖: $KHZ kHz"
    exit 1
fi

# 동글은 하나뿐: 다른 주파수가 잡고 있으면 그 파이프라인을 끝내고 가져온다
if [[ -f "$PIDFILE" ]]; then
    OLD="$(cat "$PIDFILE" 2>/dev/null)"
    if [[ -n "$OLD" && "$OLD" != "$$" ]] && kill -0 "$OLD" 2>/dev/null; then
        log "튜너 인계: pid $OLD 종료 요청"
        kill -TERM "$OLD" 2>/dev/null
        for _ in $(seq 1 50); do kill -0 "$OLD" 2>/dev/null || break; sleep 0.1; done
        kill -0 "$OLD" 2>/dev/null && kill -KILL "$OLD" 2>/dev/null
    fi
fi
# 혹시 남은 고아 프로세스가 동글을 잡고 있으면 정리
pkill -TERM -x ngsoftfm 2>/dev/null && sleep 0.5

echo $$ > "$PIDFILE"
echo "$KHZ ${FLAGS:--}" > "$RUN/current"
: > "$RUN/softfm.log"

cleanup() {
    trap - INT TERM EXIT
    pkill -TERM -P $$ 2>/dev/null
    sleep 0.3
    pkill -KILL -P $$ 2>/dev/null
    if [[ "$(cat "$PIDFILE" 2>/dev/null)" == "$$" ]]; then
        rm -f "$PIDFILE" "$RUN/current"
    fi
    log "종료 — rtl-sdr 해제"
    exit 0
}
trap cleanup INT TERM EXIT

GAIN="${RADIO_GAIN:-auto}"      # 예: RADIO_GAIN=29.7
SRATE="${RADIO_SRATE:-288000}"  # rtl-sdr 샘플레이트 (225001~300000 또는 900001~). 288k: 스테레오 유지 + CPU 최소
if (( MONO )); then
    SFM_OPT=(-M); CH=1; BITRATE="${RADIO_BITRATE_MONO:-64k}"; MODE="모노"
else
    SFM_OPT=(); CH=2; BITRATE="${RADIO_BITRATE:-128k}"; MODE="스테레오"
fi
(( SBLEND )) && { SFM_OPT+=(-B); MODE+=" + 스테레오 블렌드"; }
(( HBLEND )) && { SFM_OPT+=(-H); MODE+=" + 하이 블렌드"; }

log "시작: $((KHZ/1000)).$(( (KHZ%1000)/100 )) MHz ($MODE) → $MTX_PATH"

"$DIR/bin/ngsoftfm" -t rtlsdr -c "freq=$((KHZ*1000)),srate=$SRATE,gain=$GAIN" -r 48000 -b 0.2 "${SFM_OPT[@]}" -R - \
        2> >(python3 "$DIR/sfmstat.py" "$KHZ" "$RUN/softfm.log") \
  | ffmpeg -hide_banner -nostats -loglevel warning \
        -probesize 32 -analyzeduration 0 -fflags nobuffer \
        -f s16le -ar 48000 -ac "$CH" -i - \
        -c:a libopus -b:a "$BITRATE" -application audio -frame_duration 20 \
        -f rtsp -rtsp_transport tcp "rtsp://127.0.0.1:8554/$MTX_PATH" &
wait $!
