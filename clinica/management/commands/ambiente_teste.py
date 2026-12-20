"""
Prepara o sistema publicado na internet para testes: usuários de cada perfil,
as unidades e as agendas de teste:
  Big Center -> Fisioterapia -> Dra. Brunna
  Albany -> Endoscopia -> Dr. Guilherme
  Vicente Pires -> Geriatria -> Dra. Rachel Soares
e o "Convênio Teste" com a operadora simulada (a guia anexada volta autorizada na hora).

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
    help = "Cria usuários de teste, as unidades e as agendas de teste (Brunna, Guilherme, Rachel)"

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
        convenio, _ = Convenio.objects.get_or_create(
            nome="Convênio Teste",
            defaults={"registro_ans": "000000", "codigo_prestador": "12345", "versao_tiss": "4.01.00"},
        )
        if not convenio.autorizacao_simulada:
            # Operadora simulada: a guia anexada volta autorizada na hora (só com AMBIENTE_TESTE=1)
            convenio.autorizacao_simulada = True
            convenio.save(update_fields=["autorizacao_simulada"])

        # Agendas de teste: unidade -> especialidade -> profissional
        agendas = [
            dict(unidade="Águas Claras · Big Center", especialidade="Fisioterapia", nome="Dra. Brunna",
                 login="brunna", primeiro="Brunna", conselho="CREFITO", cbo="223605", sala="Sala 301",
                 duracao=40, procedimento=("TESTE-FISIO", "Sessão de fisioterapia (código de teste: troque pelo TUSS)", 120, 60)),
            dict(unidade="Águas Claras · Albany", especialidade="Endoscopia", nome="Dr. Guilherme",
                 login="guilherme", primeiro="Guilherme", conselho="CRM", cbo="225165", sala="Sala de exames",
                 duracao=30, procedimento=("TESTE-EDA", "Endoscopia digestiva alta (código de teste: troque pelo TUSS)", 450, 250)),
            dict(unidade="Vicente Pires", especialidade="Geriatria", nome="Dra. Rachel Soares",
                 login="rachel.soares", primeiro="Rachel", conselho="CRM", cbo="225180", sala="Consultório 1",
                 duracao=30, procedimento=("10101012", "Consulta em consultório", 250, 120)),
        ]
        for a in agendas:
            unidade = Unidade.objects.get(nome=a["unidade"])
            especialidade, _ = Especialidade.objects.get_or_create(nome=a["especialidade"])
            login = usuario(a["login"], ["Profissional"], nome=a["primeiro"])
            prof = Profissional.objects.filter(nome=a["nome"]).first()
            if prof is None:
                prof = Profissional.objects.create(
                    nome=a["nome"], usuario=login, especialidade=especialidade, conselho=a["conselho"],
                    numero_conselho="a preencher", uf_conselho="DF", cbo=a["cbo"], sala=a["sala"],
                )
            elif prof.especialidade_id != especialidade.id and prof.especialidade.nome == "Clínica Médica":
                # A Dra. Rachel foi criada antes como Clínica Médica; no teste ela é Geriatria
                prof.especialidade, prof.cbo = especialidade, a["cbo"]
                prof.save(update_fields=["especialidade", "cbo"])
            if not prof.horarios.exists():
                for dia in range(0, 5):  # segunda a sexta
                    for ini, fim in [(time(8), time(12)), (time(14), time(18))]:
                        HorarioAtendimento.objects.create(
                            profissional=prof, unidade=unidade, dia_semana=dia,
                            inicio=ini, fim=fim, duracao_minutos=a["duracao"],
                        )
            codigo, descricao, particular, valor_conv = a["procedimento"]
            proc, _ = Procedimento.objects.get_or_create(
                codigo=codigo,
                defaults=dict(descricao=descricao, especialidade=especialidade, valor_particular=particular),
            )
            if proc.especialidade_id != especialidade.id:
                proc.especialidade = especialidade
                proc.save(update_fields=["especialidade"])
            ValorConvenio.objects.get_or_create(procedimento=proc, convenio=convenio, defaults={"valor": valor_conv})

        self.stdout.write(self.style.SUCCESS(
            "Ambiente de teste pronto: Big Center/Fisioterapia/Dra. Brunna, Albany/Endoscopia/Dr. Guilherme, "
            "Vicente Pires/Geriatria/Dra. Rachel Soares (seg a sex, 8h-12h e 14h-18h). "
            "Usuários: admin, recepcao, faturamento, gestao, brunna, guilherme, rachel.soares (senha = SENHA_TESTE)."
        ))
