#!/usr/bin/env bash
# Inicia o sistema no computador (Mac ou Linux). Na primeira vez instala tudo sozinho.
set -e
cd "$(dirname "$0")"

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 ou mais novo não encontrado. Instale em https://www.python.org/downloads/ e rode de novo."
  read -r -p "Pressione Enter para sair..." _; exit 1
fi

if [ ! -d .venv ]; then
  echo ">> Primeira vez: preparando o ambiente (leva alguns minutos)..."
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
pip install -q --disable-pip-version-check -r requirements.txt

PRIMEIRA=0; [ -f db.sqlite3 ] || PRIMEIRA=1
python manage.py migrate --noinput -v0
if [ "$PRIMEIRA" = 1 ]; then
  echo ">> Criando usuários e dados de demonstração..."
  python manage.py dados_exemplo --demonstracao
fi

echo
echo "=============================================================="
echo "  Sistema rodando em:  http://localhost:8000/entrar/"
echo "  Página do paciente:  http://localhost:8000/agendar/"
echo "  Usuários de teste (senha clinica123):"
echo "     admin, recepcao, faturamento, ana.fisio, bruno.psi"
echo "  Para parar: feche esta janela ou aperte Ctrl+C"
echo "=============================================================="
( sleep 2; (open http://localhost:8000/entrar/ || xdg-open http://localhost:8000/entrar/) >/dev/null 2>&1 ) &
python manage.py runserver 8000
