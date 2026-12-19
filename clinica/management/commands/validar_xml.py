"""
Valida o XML de um lote contra o XSD oficial da ANS.
Uso:  python manage.py validar_xml <id_do_lote> <caminho/do/tissV4_xx_xx.xsd>
Baixe os arquivos XSD da versão usada no site da ANS (Padrão TISS > Componente de Comunicação)
e deixe todos os .xsd na mesma pasta. Requer: pip install lxml
"""
from django.core.management.base import BaseCommand, CommandError

from clinica.models import Lote
from clinica.servicos import validar_xml


class Command(BaseCommand):
    help = "Valida o XML de um lote com o XSD oficial"

    def add_arguments(self, parser):
        parser.add_argument("lote_id", type=int)
        parser.add_argument("xsd")

    def handle(self, lote_id, xsd, **opts):
        try:
            lote = Lote.objects.get(pk=lote_id)
        except Lote.DoesNotExist:
            raise CommandError("Lote não encontrado.")
        erros = validar_xml(lote.xml, xsd)
        if not erros:
            self.stdout.write(self.style.SUCCESS("XML válido."))
        for e in erros:
            self.stdout.write(self.style.ERROR(e))
