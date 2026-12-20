#!/bin/sh
# Comando de partida do servidor em produção (Render e Docker).
set -e
python manage.py migrate --noinput
python manage.py configurar_grupos
# Só no ambiente de teste: usuários, unidade Vicente Pires e agenda da Dra. Rachel Soares
if [ "${AMBIENTE_TESTE:-0}" = "1" ]; then
  python manage.py ambiente_teste
fi
exec gunicorn config.wsgi:application --bind "0.0.0.0:${PORT:-8000}" \
  --workers "${WEB_CONCURRENCY:-2}" --timeout 60 --access-logfile -
