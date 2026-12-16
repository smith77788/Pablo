#!/usr/bin/env bash
# Run both bots in one Railway container:
#   - tg-manager  : primary customer bot
#   - assistant   : personal Claude bot, background, self-supervising
#
# The assistant lives in its own venv (/app/pablo/.venv) and its own code tree
# (/app/pablo), so it can NEVER interfere with tg-manager's deps or runtime.
#
# ОСТАНОВКА. Платформа шлёт SIGTERM только главному процессу контейнера.
# Раньше им был `exec python main.py`, а цикл ассистента сигнала не получал
# вовсе: его добивал SIGKILL, а `while true` успевал поднять ассистента заново
# посреди остановки. Теперь главный процесс — этот скрипт: SIGTERM/SIGINT
# пересылаются и tg-manager (его уборка — core/runtime/shutdown.py), и
# ассистенту, перезапуски прекращаются, а код выхода остаётся кодом выхода
# tg-manager — политика перезапуска Railway видит то же, что и раньше.
set -u

STOPPING=0
ASSISTANT_LOOP_PID=""
MAIN_PID=""
ASSISTANT_DIR="${ASSISTANT_DIR:-/app/pablo}"
ASSISTANT_PYTHON="${ASSISTANT_PYTHON:-/app/pablo/.venv/bin/python}"
APP_DIR="${APP_DIR:-/app}"
MAIN_CMD="${MAIN_CMD:-python main.py}"
RESTART_DELAY="${ASSISTANT_RESTART_DELAY:-5}"

# --- personal assistant bot (background, isolated, never fatal) --------------
assistant_loop() {
  cd "$ASSISTANT_DIR" 2>/dev/null || { echo "[start-all] $ASSISTANT_DIR missing, assistant skipped"; exit 0; }
  local child="" stop=0
  trap 'stop=1; [ -n "$child" ] && kill -TERM "$child" 2>/dev/null' TERM INT
  while [ "$stop" = 0 ]; do
    "$ASSISTANT_PYTHON" -u -m assistant &
    child=$!
    wait "$child" 2>/dev/null
    # wait прерывается сигналом раньше, чем ребёнок завершился: дождаться его.
    while kill -0 "$child" 2>/dev/null; do wait "$child" 2>/dev/null; done
    child=""
    [ "$stop" = 0 ] || break
    echo "[start-all] assistant process returned — restarting in ${RESTART_DELAY}s"
    sleep "$RESTART_DELAY" &
    wait $! 2>/dev/null
  done
  echo "[start-all] assistant stopped"
}

forward_stop() {
  STOPPING=1
  echo "[start-all] получен сигнал остановки — передаю tg-manager и ассистенту"
  [ -n "$MAIN_PID" ] && kill -TERM "$MAIN_PID" 2>/dev/null
  [ -n "$ASSISTANT_LOOP_PID" ] && kill -TERM "$ASSISTANT_LOOP_PID" 2>/dev/null
}
trap forward_stop TERM INT

assistant_loop &
ASSISTANT_LOOP_PID=$!

# --- primary: tg-manager customer bot --------------------------------------
cd "$APP_DIR" || exit 1
$MAIN_CMD &
MAIN_PID=$!

# wait возвращается и на сигнале — тогда ждём tg-manager до конца его уборки.
wait "$MAIN_PID"
rc=$?
while kill -0 "$MAIN_PID" 2>/dev/null; do
  wait "$MAIN_PID"
  rc=$?
done

# tg-manager завершился сам (упал) — ассистента тоже останавливаем: Railway
# перезапустит контейнер целиком, и двух копий ассистента быть не должно.
if [ "$STOPPING" = 0 ]; then
  kill -TERM "$ASSISTANT_LOOP_PID" 2>/dev/null
fi
wait "$ASSISTANT_LOOP_PID" 2>/dev/null
exit "$rc"
