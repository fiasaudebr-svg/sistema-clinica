#!/bin/sh
# Comando de partida do servidor em produção (Render e Docker).
set -e
python manage.py migrate --noinput
python manage.py configurar_grupos
# Só no ambiente de teste: usuários, unidade Vicente Pires e agenda da Dra. Rachel Soares
if [ "${AMBIENTE_TESTE:-0}" = "1" ]; then
  python manage.py ambiente_teste
fi
# Guias de autorização: reenvia o que falhou e acompanha pedidos "em análise" a cada 10 min
# (as outras rotinas precisam de agendador externo, veja o README)
python manage.py rotinas --so solicitacoes --repetir 10 &
exec gunicorn config.wsgi:application --bind "0.0.0.0:${PORT:-8000}" \
  --workers "${WEB_CONCURRENCY:-2}" --timeout 60 --access-logfile -
