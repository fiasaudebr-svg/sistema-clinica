"""
Cópia de segurança do banco de dados + documentos dos pacientes em um único .zip.
Se BACKUP_CHAVE estiver no .env, o arquivo sai CRIPTOGRAFADO (.zip.cripto).

Uso:
    python manage.py backup                       # cria o backup em BACKUP_DIR (padrão: ./backups)
    python manage.py backup --manter 30           # apaga os mais antigos, mantém os 30 últimos
    python manage.py backup --gerar-chave         # mostra uma chave nova para colocar em BACKUP_CHAVE
    python manage.py backup --decifrar ARQ.zip.cripto   # volta a ser .zip (para restaurar)

Para restaurar num banco vazio:
    python manage.py migrate
    python manage.py loaddata dados.json      (o dados.json fica dentro do .zip)
e copie a pasta documentos_privados de dentro do .zip para o lugar dela.

GUARDE O BACKUP FORA DO SERVIDOR (outro disco, nuvem). Guarde a chave em local seguro:
sem ela o backup criptografado não abre.
"""
import io
import os
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


def _fernet():
    chave = os.environ.get("BACKUP_CHAVE", "").strip()
    if not chave:
        return None
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise CommandError("Para criptografar instale: pip install cryptography")
    return Fernet(chave.encode())


class Command(BaseCommand):
    help = "Faz backup do banco e dos documentos (criptografado se BACKUP_CHAVE estiver definida)"

    def add_arguments(self, parser):
        parser.add_argument("--manter", type=int, default=0, help="Quantos backups manter (0 = todos).")
        parser.add_argument("--gerar-chave", action="store_true")
        parser.add_argument("--decifrar", metavar="ARQUIVO")

    def handle(self, *args, **opts):
        if opts["gerar_chave"]:
            from cryptography.fernet import Fernet
            self.stdout.write(Fernet.generate_key().decode())
            return
        if opts["decifrar"]:
            return self._decifrar(Path(opts["decifrar"]))

        destino = Path(settings.BACKUP_DIR)
        destino.mkdir(parents=True, exist_ok=True)
        carimbo = timezone.localtime().strftime("%Y-%m-%d_%H%M")

        dados = io.StringIO()
        call_command("dumpdata", "--natural-foreign", "--natural-primary", "--indent", "1",
                     "-e", "contenttypes", "-e", "auth.permission", "-e", "sessions",
                     "-e", "admin.logentry", stdout=dados)

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("dados.json", dados.getvalue())
            docs = Path(settings.MEDIA_ROOT)
            if docs.exists():
                for arq in docs.rglob("*"):
                    if arq.is_file():
                        z.write(arq, Path("documentos_privados") / arq.relative_to(docs))

        conteudo = buffer.getvalue()
        f = _fernet()
        if f:
            arquivo = destino / f"backup_{carimbo}.zip.cripto"
            arquivo.write_bytes(f.encrypt(conteudo))
        else:
            arquivo = destino / f"backup_{carimbo}.zip"
            arquivo.write_bytes(conteudo)
            self.stdout.write(self.style.WARNING(
                "Backup SEM criptografia. Defina BACKUP_CHAVE no .env (gere com --gerar-chave)."
            ))
        self.stdout.write(self.style.SUCCESS(f"Backup criado: {arquivo} ({len(conteudo) // 1024} KB)"))

        if opts["manter"]:
            antigos = sorted(destino.glob("backup_*"), key=lambda p: p.stat().st_mtime, reverse=True)
            for velho in antigos[opts["manter"]:]:
                velho.unlink()

    def _decifrar(self, arquivo):
        f = _fernet()
        if not f:
            raise CommandError("Defina BACKUP_CHAVE (a mesma usada para criar o backup).")
        saida = arquivo.with_suffix("")  # tira o .cripto
        saida.write_bytes(f.decrypt(arquivo.read_bytes()))
        self.stdout.write(self.style.SUCCESS(f"Decifrado em {saida}"))
