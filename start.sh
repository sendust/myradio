#!/bin/bash
# mediamtx + 백엔드 실행 (수동 실행용; systemd 등록 전 테스트)
DIR="$(cd "$(dirname "$0")" && pwd)"; cd "$DIR"; mkdir -p run
if ! pgrep -f "mediamtx/mediamtx" >/dev/null; then
    setsid nohup ./mediamtx/mediamtx ./mediamtx.yml > run/mediamtx.log 2>&1 < /dev/null &
fi
if ! pgrep -f "python3 .*server.py" >/dev/null; then
    setsid nohup python3 ./server.py > run/server.log 2>&1 < /dev/null &
fi
sleep 1; pgrep -af "mediamtx/mediamtx|server.py"
