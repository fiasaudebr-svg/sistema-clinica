# Imagem do sistema para produção (Railway, Render, DigitalOcean, VPS com Docker).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DJANGO_DEBUG=0
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# collectstatic precisa de uma chave qualquer só durante a construção da imagem
RUN DJANGO_SECRET_KEY=construcao python manage.py collectstatic --noinput

RUN useradd --create-home clinica && mkdir -p /dados/documentos /dados/backups && chown -R clinica /dados /app
USER clinica
ENV DOCUMENTOS_DIR=/dados/documentos BACKUP_DIR=/dados/backups

EXPOSE 8000
CMD ["sh", "iniciar-servidor.sh"]
