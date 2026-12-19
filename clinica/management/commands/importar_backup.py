"""
Traz os dados do sistema anterior a partir de planilhas (.csv, .xlsx) ou de um .zip.

Uso:
    python manage.py importar_backup pasta_ou_arquivo [mais arquivos...]            # só SIMULA
    python manage.py importar_backup pasta_ou_arquivo --confirmar                   # grava
    python manage.py importar_backup agenda_2023.csv --tipo agenda --confirmar      # força o tipo

Tipos: convenios, profissionais, procedimentos, pacientes, autorizacoes, agenda, prontuario, guias.
Pode rodar várias vezes: o que já existe é atualizado, não duplicado.
Para arquivos muito grandes (anos de agenda/prontuário) prefira este comando à tela /importar/.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from clinica import importacao


class Command(BaseCommand):
    help = "Importa dados do sistema anterior (planilhas .csv/.xlsx ou .zip). Sem --confirmar, só simula."

    def add_arguments(self, parser):
        parser.add_argument("caminhos", nargs="+", help="Arquivos ou pastas")
        parser.add_argument("--confirmar", action="store_true", help="Grava de verdade (sem isso, só simula).")
        parser.add_argument("--tipo", choices=list(importacao.COLUNAS), help="Força o tipo de todas as planilhas.")

    def handle(self, *args, **opts):
        pacote = importacao.Pacote()
        arquivos = []
        for c in opts["caminhos"]:
            p = Path(c)
            if p.is_dir():
                docs = [d for d in p.rglob("*") if d.is_file() and any(
                    importacao.chave(parte) in ("documentos", "anexos", "arquivos") for parte in d.relative_to(p).parts[:-1])]
                for d in docs:
                    partes = d.relative_to(p).parts
                    i = next(i for i, parte in enumerate(partes) if importacao.chave(parte) in ("documentos", "anexos", "arquivos"))
                    if len(partes) > i + 2:
                        pacote.documentos.append((partes[i + 1], partes[-1], d.read_bytes()))
                arquivos += sorted(a for a in p.rglob("*") if a.is_file() and a not in docs
                                   and a.suffix.lower() in (".csv", ".tsv", ".xlsx", ".xlsm", ".xls", ".zip"))
            elif p.is_file():
                arquivos.append(p)
            else:
                raise CommandError(f"Não achei: {c}")
        for a in arquivos:
            try:
                importacao.ler_arquivo(a.name, a.read_bytes(), pacote)
            except importacao.ImportacaoErro as erro:
                pacote.avisos.append(str(erro))
        tipos = {t.nome: opts["tipo"] for t in pacote.tabelas} if opts["tipo"] else None
        rel = importacao.importar(pacote, simular=not opts["confirmar"], tipos=tipos)
        self.stdout.write(rel.texto())
        if not opts["confirmar"]:
            self.stdout.write(self.style.WARNING("\nNada foi gravado. Se estiver certo, rode de novo com --confirmar."))
        else:
            self.stdout.write(self.style.SUCCESS("\nDados gravados."))
