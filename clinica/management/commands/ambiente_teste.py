"""
Prepara o sistema publicado na internet para testes: usuários de cada perfil,
as unidades, as agendas reais da clínica (clinica/dados/agendas_vivace.json,
convertidas da planilha AGENDAS.xlsx), os convênios atendidos
(clinica/dados/convenios_vivace.json) e o "Convênio Teste" com a operadora simulada (a guia anexada volta autorizada na hora).

Uso:  python manage.py ambiente_teste
A senha dos usuários vem da variável SENHA_TESTE (o Render gera uma sozinho).
Pode rodar quantas vezes quiser: não duplica nada e não troca senhas já criadas.
"""
import os
from datetime import date
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from clinica import agendas_planilha, convenios_planilha
from clinica.models import RecessoClinica, Convenio, Especialidade, Procedimento, Profissional, Unidade, ValorConvenio

from .configurar_grupos import configurar, criar_modelos_padrao


AGENDAS = Path(__file__).resolve().parents[2] / "dados" / "agendas_vivace.json"
CONVENIOS = Path(__file__).resolve().parents[2] / "dados" / "convenios_vivace.json"


class Command(BaseCommand):
    help = "Cria usuários de teste, as unidades e cadastra as agendas da planilha da clínica"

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

        # Agendas reais da clínica (planilha AGENDAS.xlsx já convertida em clinica/dados/agendas_vivace.json).
        # Os profissionais de teste criados antes viram as agendas reais correspondentes.
        apelidos = {
            "GUILHERME GARCIA GALETI": "Dr. Guilherme",
            "SAÚDE DO IDOSO - DRA RACHEL SOARES": "Dra. Rachel Soares",
        }
        plano = agendas_planilha.ler_json(AGENDAS)
        resumo = agendas_planilha.aplicar(plano, apelidos=apelidos)

        logins = {"guilherme": ("Guilherme", "GUILHERME GARCIA GALETI"),
                  "rachel.soares": ("Rachel", "SAÚDE DO IDOSO - DRA RACHEL SOARES")}
        for login, (primeiro, original) in logins.items():
            prof = Profissional.objects.get(codigo_origem=f"agenda:{agendas_planilha.chave(original)}"[:60])
            u = usuario(login, ["Profissional"], nome=primeiro)
            Profissional.objects.filter(usuario=u).exclude(pk=prof.pk).update(usuario=None)
            if prof.usuario_id != u.id:
                prof.usuario = u
                prof.save(update_fields=["usuario"])
        # A "Dra. Brunna" era só um teste e não está na planilha: sai da agenda (o histórico fica)
        Profissional.objects.filter(nome="Dra. Brunna").update(ativo=False, agendamento_online=False)

        # Recesso de fim de ano informado pela clínica: 21/12/2026 a 03/01/2027, volta em 04/01
        RecessoClinica.objects.get_or_create(inicio=date(2026, 12, 21), fim=date(2027, 1, 3),
                                             defaults={"motivo": "Recesso de fim de ano"})

        # Convênios atendidos, por especialidade (planilha de orientações de autorização, sem senhas).
        # O "Convênio Teste" não tem especialidade marcada: aparece em todas.
        conv = convenios_planilha.aplicar(convenios_planilha.ler_json(CONVENIOS))

        # Um procedimento de teste por especialidade, para a autorização automática funcionar no teste
        for esp in Especialidade.objects.filter(profissional__codigo_origem__startswith="agenda:").distinct():
            if Procedimento.objects.filter(especialidade=esp).exists():
                continue
            codigo = f"TESTE-{esp.id:03d}"
            proc, _ = Procedimento.objects.get_or_create(
                codigo=codigo,
                defaults=dict(descricao=f"{esp.nome} (código de teste: troque pelo TUSS)",
                              especialidade=esp, valor_particular=150),
            )
            ValorConvenio.objects.get_or_create(procedimento=proc, convenio=convenio, defaults={"valor": 80})

        self.stdout.write(self.style.SUCCESS(
            f"Ambiente de teste pronto: {len(plano)} agendas da planilha ({resumo['horarios']} faixas de horário), "
            f"{conv['criados'] + conv['atualizados']} convênios. "
            "Usuários: admin, recepcao, faturamento, gestao, guilherme, rachel.soares (senha = SENHA_TESTE)."
        ))
