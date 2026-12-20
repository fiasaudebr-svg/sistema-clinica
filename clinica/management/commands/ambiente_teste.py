"""
Prepara o sistema publicado na internet para testes: usuários de cada perfil,
a unidade Vicente Pires e a agenda da Dra. Rachel Soares.

Uso:  python manage.py ambiente_teste
A senha dos usuários vem da variável SENHA_TESTE (o Render gera uma sozinho).
Pode rodar quantas vezes quiser: não duplica nada e não troca senhas já criadas.
"""
import os
from datetime import time

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from clinica.models import (
    Convenio, Especialidade, HorarioAtendimento, Procedimento, Profissional, Unidade, ValorConvenio,
)

from .configurar_grupos import configurar, criar_modelos_padrao


class Command(BaseCommand):
    help = "Cria usuários de teste, a unidade Vicente Pires e a agenda da Dra. Rachel Soares"

    def handle(self, *args, **opts):
        senha = os.environ.get("SENHA_TESTE", "")
        if len(senha) < 10:
            raise CommandError("Defina SENHA_TESTE (10 caracteres ou mais) antes de rodar.")

        grupos = configurar()
        criar_modelos_padrao()

        def usuario(login, grupos_do_usuario, staff=False, nome=""):
            u, criado = User.objects.get_or_create(username=login, defaults={"is_staff": staff, "first_name": nome})
            if criado:
                u.set_password(senha)
                u.save()
            for g in grupos_do_usuario:
                u.groups.add(grupos[g])
            return u

        if not User.objects.filter(username="admin").exists():
            User.objects.create_superuser("admin", "", senha)
        usuario("recepcao", ["Recepção"], staff=True, nome="Recepção")
        usuario("faturamento", ["Faturamento"], staff=True, nome="Faturamento")
        if "Gestão" in grupos:
            usuario("gestao", ["Gestão"], nome="Gestão")
        u_rachel = usuario("rachel.soares", ["Profissional"], nome="Rachel")

        # Unidades da Vivace (endereços públicos; confira e ajuste em Cadastros > Unidades)
        enderecos = {
            "Vicente Pires": "Rua 12, Quadra 312B, Lote 37A, 2º andar · Vicente Pires - DF",
            "Águas Claras · Albany": "Rua 5 Norte, Lote 3, 1º andar (Albany Medical Center) · Águas Claras - DF",
            "Águas Claras · Big Center": "Av. das Castanheiras, 820, 3º andar, salas 301 e 304 · Águas Claras - DF",
        }
        for nome, endereco in enderecos.items():
            u, criada = Unidade.objects.get_or_create(nome=nome, defaults={"endereco": endereco})
            if not criada and u.endereco in ("", "Vicente Pires - DF"):
                u.endereco = endereco
                u.save(update_fields=["endereco"])
        unidade = Unidade.objects.get(nome="Vicente Pires")
        especialidade, _ = Especialidade.objects.get_or_create(nome="Clínica Médica")
        rachel, _ = Profissional.objects.get_or_create(
            nome="Dra. Rachel Soares",
            defaults=dict(usuario=u_rachel, especialidade=especialidade, conselho="CRM",
                          numero_conselho="a preencher", uf_conselho="DF", cbo="225125",
                          sala="Consultório 1"),
        )
        if not rachel.horarios.exists():
            for dia in range(0, 5):  # segunda a sexta
                for ini, fim in [(time(8), time(12)), (time(14), time(18))]:
                    HorarioAtendimento.objects.create(
                        profissional=rachel, unidade=unidade, dia_semana=dia,
                        inicio=ini, fim=fim, duracao_minutos=30,
                    )

        convenio, _ = Convenio.objects.get_or_create(
            nome="Convênio Teste",
            defaults={"registro_ans": "000000", "codigo_prestador": "12345", "versao_tiss": "4.01.00"},
        )
        consulta, _ = Procedimento.objects.get_or_create(
            codigo="10101012",
            defaults=dict(descricao="Consulta em consultório", especialidade=especialidade, valor_particular=250),
        )
        ValorConvenio.objects.get_or_create(procedimento=consulta, convenio=convenio, defaults={"valor": 120})

        self.stdout.write(self.style.SUCCESS(
            "Ambiente de teste pronto: unidade Vicente Pires, agenda da Dra. Rachel Soares "
            "(seg a sex, 8h-12h e 14h-18h, 30 min). "
            "Usuários: admin, recepcao, faturamento, gestao, rachel.soares (senha = SENHA_TESTE)."
        ))
