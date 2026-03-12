#!/bin/bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
echo "╔══════════════════════════════════════╗"
echo "║      OpenX NetOps — Iniciando        ║"
echo "╚══════════════════════════════════════╝"
python3 --version || { echo "[ERR] Python3 não encontrado"; exit 1; }
[ -f venv/bin/activate ] || python3 -m venv venv
source venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt
python3 -c "import pexpect; print('[✓] pexpect', pexpect.__version__)" || echo "[WARN] pexpect falhou"
which ssh && echo "[✓] openssh: $(which ssh)" || echo "[WARN] ssh não encontrado"
mkdir -p data
HOST="${NETOPS_HOST:-0.0.0.0}"
PORT="${NETOPS_PORT:-8080}"
echo "→ http://localhost:$PORT"
python3 main.py --host "$HOST" --port "$PORT" "$@"
