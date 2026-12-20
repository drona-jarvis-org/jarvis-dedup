#!/usr/bin/env bash
# Start an Apache Tika Server with text extraction (and OCR, if available).
#
#   ./scripts/start_tika.sh            # foreground, auto-picks docker or jar
#   ./scripts/start_tika.sh -d         # background; waits until ready, then
#                                      # returns - so this works:
#                                      #   ./scripts/start_tika.sh -d && jarvis-dedup run
#   ./scripts/start_tika.sh stop       # stop a server this script started
#   ./scripts/start_tika.sh --mode jar # force jar (skip docker)
#
# Docker gives you OCR for free (the "-full" image bundles Tesseract). The jar
# needs a native `tesseract` binary on PATH for image OCR; without one, text
# formats still extract normally and images simply yield no text.
set -euo pipefail

TIKA_VERSION="${TIKA_VERSION:-3.0.0.0}"
BASE_VERSION="${TIKA_VERSION%.*}"
PORT="${TIKA_PORT:-9998}"
JAR_DIR="${JAR_DIR:-$HOME/.cache/jarvis-dedup}"
JAR="${JAR_DIR}/tika-server-standard-${BASE_VERSION}.jar"
MODE="auto"
BACKGROUND=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    -d|--background|bg) BACKGROUND=1; shift ;;
    --mode) MODE="$2"; shift 2 ;;
    docker|jar|auto) MODE="$1"; shift ;;          # positional, back-compat
    stop) MODE="stop"; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

is_up() { curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/version" >/dev/null 2>&1; }

# --- stop -----------------------------------------------------------------
if [[ "$MODE" == "stop" ]]; then
  docker rm -f jarvis-tika >/dev/null 2>&1 || true
  pkill -f "tika-server-standard-${BASE_VERSION}.jar" 2>/dev/null || true
  sleep 1
  is_up && { echo "something is STILL serving port ${PORT} (not started by us?)"; exit 1; }
  echo "tika stopped"
  exit 0
fi

# --- already running? -----------------------------------------------------
if is_up; then
  echo "tika already running on port ${PORT}: $(curl -fsS http://127.0.0.1:${PORT}/version)"
  echo "  stop it with: ./scripts/start_tika.sh stop"
  exit 0
fi

# --- choose a mode --------------------------------------------------------
if [[ "$MODE" == "auto" ]]; then
  if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
    MODE="docker"
  else
    echo "docker unavailable - falling back to the local JAR"
    MODE="jar"
  fi
fi

if [[ "$MODE" == "docker" ]]; then
  command -v docker >/dev/null || { echo "docker not found"; exit 1; }
  echo "starting apache/tika:${TIKA_VERSION}-full on port ${PORT} (OCR included)"
  if [[ $BACKGROUND -eq 1 ]]; then
    docker run -d --rm -p "${PORT}:9998" --name jarvis-tika \
      "apache/tika:${TIKA_VERSION}-full" >/dev/null
  else
    exec docker run --rm -p "${PORT}:9998" --name jarvis-tika \
      "apache/tika:${TIKA_VERSION}-full"
  fi
else
  command -v java >/dev/null || { echo "java 11+ required for jar mode"; exit 1; }

  if command -v tesseract >/dev/null; then
    OCR_STATUS="$(tesseract --version 2>&1 | head -1)"
  else
    # Not fatal: only images need Tesseract; text formats extract normally.
    OCR_STATUS="NOT INSTALLED - images will yield NO text (brew install tesseract)"
  fi

  mkdir -p "$JAR_DIR"
  if [[ ! -f "$JAR" ]]; then
    URL="https://repo1.maven.org/maven2/org/apache/tika/tika-server-standard/${BASE_VERSION}/tika-server-standard-${BASE_VERSION}.jar"
    echo "downloading ${URL}"
    curl -fsSL -o "$JAR" "$URL"
  fi

  echo "starting tika-server ${BASE_VERSION} on port ${PORT}"
  echo "  ocr: ${OCR_STATUS}"
  if [[ $BACKGROUND -eq 1 ]]; then
    nohup java -jar "$JAR" --port "$PORT" --host 127.0.0.1 \
      > "${JAR_DIR}/tika-server.log" 2>&1 &
    echo "  log: ${JAR_DIR}/tika-server.log"
  else
    exec java -jar "$JAR" --port "$PORT" --host 127.0.0.1
  fi
fi

# --- background: block until the server answers ---------------------------
printf "waiting for tika"
for _ in $(seq 1 60); do
  if is_up; then
    echo " - ready: $(curl -fsS http://127.0.0.1:${PORT}/version)"
    exit 0
  fi
  printf "."
  sleep 1
done
echo " - TIMED OUT after 60s"
exit 1
