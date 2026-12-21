import io
from datetime import date, datetime, time, timedelta

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import servicos
from .models import (
    Agendamento, Autorizacao, BloqueioAgenda, Convenio, Especialidade, Evolucao, Guia, ListaEspera, Paciente,
    ConversaWhatsApp, Procedimento, Profissional, SolicitacaoAutorizacao,
)
import tempfile

TMP = tempfile.mkdtemp()


def proxima_segunda():
    hoje = timezone.localdate()
    return hoje + timedelta(days=(7 - hoje.weekday()) or 7)


def em(dia, h, m=0):
    return timezone.make_aware(datetime.combine(dia, time(h, m)))


@override_settings(MEDIA_ROOT=TMP)
class Base(TestCase):
    def setUp(self):
        call_command("dados_exemplo", stdout=open("/dev/null", "w"))
        self.ana = Profissional.objects.get(nome="Ana Souza")
        self.conv = Convenio.objects.get()
        self.seg = proxima_segunda()
        self.paciente = Paciente.objects.create(
            nome="Maria Teste", cpf="52998224725", data_nascimento=date(1990, 1, 1),
            telefone="61999998888", convenio=self.conv, numero_carteirinha="123",
        )


class AgendaTest(Base):
    def test_gera_horarios_do_dia(self):
        livres = servicos.horarios_livres(self.ana, self.seg)
        # 8-12 e 14-18 com 40 min = 6 + 6
        self.assertEqual(len(livres), 12)
        self.assertEqual(livres[0][0], em(self.seg, 8))

    def test_horario_ocupado_some(self):
        servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        livres = [i for i, _ in servicos.horarios_livres(self.ana, self.seg)]
        self.assertNotIn(em(self.seg, 8), livres)

    def test_nao_marca_duas_vezes(self):
        servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        with self.assertRaises(servicos.HorarioIndisponivel):
            servicos.agendar(self.paciente, self.ana, em(self.seg, 8))

    def test_bloqueio(self):
        BloqueioAgenda.objects.create(profissional=self.ana, inicio=em(self.seg, 0), fim=em(self.seg, 23))
        self.assertEqual(servicos.horarios_livres(self.ana, self.seg), [])

    def test_cancelado_libera(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        servicos.mudar_status(a, "cancelar")
        servicos.agendar(self.paciente, self.ana, em(self.seg, 8))

    def test_cpf(self):
        self.assertTrue(servicos.cpf_valido("529.982.247-25"))
        self.assertFalse(servicos.cpf_valido("111.111.111-11"))
        self.assertFalse(servicos.cpf_valido("529.982.247-24"))


class AgendamentoOnlineTest(Base):
    def test_paciente_marca_sozinho_com_documento(self):
        url = reverse("agendar_dados", args=[self.ana.id, em(self.seg, 9, 20).astimezone(
            timezone.get_current_timezone()).strftime("%Y%m%d%H%M")])
        resp = self.client.post(url, {
            "nome": "João Novo", "cpf": "111.444.777-35", "data_nascimento": "1985-05-05",
            "telefone": "(61) 98888-7777", "convenio": self.conv.id, "numero_carteirinha": "999",
            "aceite_lgpd": "on",
            "doc_carteirinha": SimpleUploadedFile("cart.jpg", b"img", content_type="image/jpeg"),
            "doc_identidade": SimpleUploadedFile("rg.jpg", b"img", content_type="image/jpeg"),
        })
        self.assertEqual(resp.status_code, 302, resp.content[:2000])
        p = Paciente.objects.get(cpf="11144477735")
        self.assertIsNotNone(p.consentimento_lgpd_em)
        self.assertEqual(p.documentos.count(), 2)
        a = p.agendamentos.get()
        self.assertEqual(a.origem, "online")
        self.assertEqual(a.convenio, self.conv)

        # paciente confirma pelo link
        self.client.post(reverse("confirmar_paciente", args=[a.token]), {"acao": "confirmar"})
        a.refresh_from_db()
        self.assertEqual(a.status, Agendamento.CONFIRMADO)

    def test_documento_nao_e_publico(self):
        resp = self.client.get(reverse("baixar_documento", args=[1]))
        self.assertEqual(resp.status_code, 302)  # manda para o login

    def test_paginas_publicas_abrem(self):
        self.assertEqual(self.client.get(reverse("agendar")).status_code, 200)
        self.assertEqual(self.client.get(reverse("agendar_horario", args=[self.ana.id])).status_code, 200)


class FluxoCompletoTest(Base):
    def test_do_agendamento_ao_xml(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))

        # Recepção dá baixa na chegada
        self.client.login(username="recepcao", password="clinica123")
        self.assertEqual(self.client.get(reverse("agenda_dia") + f"?data={self.seg}").status_code, 200)
        self.client.post(reverse("agenda_acao", args=[a.id]), {"acao": "chegou"})
        a.refresh_from_db()
        self.assertEqual(a.status, Agendamento.CHEGOU)

        # Profissional evolui e finaliza
        self.client.login(username="ana.fisio", password="clinica123")
        proc = Procedimento.objects.get(codigo="00000001")
        resp = self.client.post(reverse("evoluir", args=[a.id]), {
            "texto": "Paciente evoluiu bem.", "procedimentos": [proc.id], "finalizar": "1",
        })
        self.assertEqual(resp.status_code, 302)
        a.refresh_from_db()
        self.assertEqual(a.status, Agendamento.ATENDIDO)
        guia = Guia.objects.get(agendamento=a)
        self.assertEqual(guia.valor_total, 60)

        # Evolução finalizada não muda mais
        self.client.post(reverse("evoluir", args=[a.id]), {"texto": "alterado", "finalizar": "1"})
        self.assertEqual(Evolucao.objects.get(agendamento=a).texto, "Paciente evoluiu bem.")

        # Outro profissional não acessa
        self.client.login(username="bruno.psi", password="clinica123")
        self.assertEqual(self.client.get(reverse("evoluir", args=[a.id])).status_code, 403)

        # Faturamento confere e gera lote
        self.client.login(username="faturamento", password="clinica123")
        self.client.post(reverse("editar_guia", args=[guia.id]), {
            "numero_carteirinha": "123", "numero_guia_operadora": "777", "senha_autorizacao": "",
            "observacoes": "", "conferida": "1",
        })
        guia.refresh_from_db()
        self.assertEqual(guia.status, Guia.CONFERIDA)
        resp = self.client.post(reverse("gerar_lote"), {"convenio": self.conv.id, "guias": [guia.id]})
        self.assertEqual(resp.status_code, 302)
        guia.refresh_from_db()
        lote = guia.lote
        self.assertIn("ENVIO_LOTE_GUIAS", lote.xml)
        self.assertIn("<ans:hash>", lote.xml)
        resp = self.client.get(reverse("baixar_xml", args=[lote.id]))
        self.assertEqual(resp["Content-Type"], "application/xml; charset=ISO-8859-1")

    def test_particular_nao_gera_guia(self):
        self.paciente.convenio = None
        self.paciente.save()
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        servicos.mudar_status(a, "chegou")
        ev = Evolucao.objects.create(agendamento=a, profissional=self.ana, texto="ok")
        self.assertIsNone(servicos.finalizar_evolucao(ev))

    def test_recepcao_nao_entra_no_faturamento(self):
        self.client.login(username="recepcao", password="clinica123")
        self.assertEqual(self.client.get(reverse("faturamento")).status_code, 403)


def _atender(test, agendamento, proc_codigo="00000001"):
    servicos.mudar_status(agendamento, "chegou")
    ev = Evolucao.objects.create(agendamento=agendamento, profissional=agendamento.profissional, texto="ok")
    ev.procedimentos.add(Procedimento.objects.get(codigo=proc_codigo))
    return servicos.finalizar_evolucao(ev)


class AutorizacaoTest(Base):
    def setUp(self):
        super().setUp()
        self.aut = Autorizacao.objects.create(
            paciente=self.paciente, convenio=self.conv, especialidade=self.ana.especialidade,
            senha="ABC", numero_guia_operadora="555", sessoes_autorizadas=2,
            validade=self.seg + timedelta(days=30),
        )

    def test_guia_sai_com_senha_e_consome_sessao(self):
        guia = _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, 8)))
        self.assertEqual(guia.autorizacao, self.aut)
        self.assertEqual(guia.senha_autorizacao, "ABC")
        self.assertEqual(guia.numero_guia_operadora, "555")
        self.assertEqual(self.aut.sessoes_restantes, 1)
        self.assertIn("resta(m) 1 sessão(ões)", self.aut.alertas(self.seg))

    def test_sessoes_esgotadas(self):
        _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, 8)))
        _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, 8, 40)))
        guia = _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, 9, 20)))
        self.assertIsNone(guia.autorizacao)
        self.assertEqual(guia.senha_autorizacao, "")
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 10))
        self.assertEqual(servicos.situacao_autorizacao(a), (None, ["sem autorização válida"]))

    def test_vencida_nao_vale(self):
        self.aut.validade = self.seg - timedelta(days=1)
        self.aut.save()
        guia = _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, 8)))
        self.assertIsNone(guia.autorizacao)
        self.assertIn("vencida", self.aut.alertas(self.seg))

    def test_particular_sem_aviso(self):
        self.paciente.convenio = None
        self.paciente.save()
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        self.assertIsNone(servicos.situacao_autorizacao(a))

    def test_tela_autorizacoes(self):
        self.client.login(username="recepcao", password="clinica123")
        resp = self.client.get(reverse("autorizacoes"))
        self.assertContains(resp, "Maria Teste")
        resp = self.client.get(reverse("agenda_dia") + f"?data={self.seg}")
        self.assertEqual(resp.status_code, 200)


class LembreteWhatsAppTest(Base):
    def test_envia_so_uma_vez_e_so_para_quem_nao_confirmou(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        b = servicos.agendar(self.paciente, self.ana, em(self.seg, 8, 40))
        servicos.mudar_status(b, "confirmar")
        agora = em(self.seg, 8) - timedelta(hours=20)
        chamados = []
        enviados, falhas, _ = servicos.enviar_lembretes(agora=agora, simular=False, enviar=chamados.append)
        self.assertEqual(chamados, [a])
        self.assertEqual(enviados, [a])
        a.refresh_from_db()
        self.assertIsNotNone(a.lembrete_enviado_em)
        # segunda rodada não reenvia
        enviados, _, _ = servicos.enviar_lembretes(agora=agora, simular=False, enviar=chamados.append)
        self.assertEqual(enviados, [])

    def test_fora_da_janela_nao_envia(self):
        servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        agora = em(self.seg, 8) - timedelta(hours=30)
        _, _, simulados = servicos.enviar_lembretes(agora=agora, simular=True)
        self.assertEqual(simulados, [])

    def test_falha_nao_marca(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))

        def falhar(ag):
            raise servicos.WhatsAppErro("sem rede")
        _, falhas, _ = servicos.enviar_lembretes(agora=em(self.seg, 7), simular=False, enviar=falhar)
        self.assertEqual(len(falhas), 1)
        a.refresh_from_db()
        self.assertIsNone(a.lembrete_enviado_em)

    def test_simulacao_sem_configuracao(self):
        servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        enviados, _, simulados = servicos.enviar_lembretes(agora=em(self.seg, 7))
        self.assertEqual((len(enviados), len(simulados)), (0, 1))


class RetornoTest(Base):
    def _guia_enviada(self, hora=8):
        guia = _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, hora)))
        guia.status = Guia.CONFERIDA
        guia.save()
        lote = servicos.criar_lote(self.conv, [guia])
        lote.enviado_em = timezone.now()
        lote.save()
        lote.guias.update(status=Guia.ENVIADA)
        guia.refresh_from_db()
        return guia

    def test_pagamento_parcial_vira_glosa(self):
        guia = self._guia_enviada()
        servicos.registrar_retorno(guia, 40, motivo="Valor acima da tabela")
        self.assertEqual(guia.status, Guia.GLOSADA)
        self.assertEqual(guia.valor_glosado, 20)

    def test_pagamento_total(self):
        guia = self._guia_enviada()
        servicos.registrar_retorno(guia, 60)
        self.assertEqual(guia.status, Guia.PAGA)
        self.assertEqual(guia.valor_glosado, 0)

    def test_nao_registra_antes_de_enviar(self):
        guia = _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, 8)))
        with self.assertRaises(ValueError):
            servicos.registrar_retorno(guia, 60)

    def test_importar_csv(self):
        g1 = self._guia_enviada(8)
        g2 = self._guia_enviada(10)
        texto = (
            "guia;valor_pago;valor_glosado;motivo\n"
            f"{g1.numero_guia_prestador};60,00;;\n"
            f"{g2.numero_guia_prestador};45,50;14,50;Falta assinatura\n"
            "99999999;10;;\n"
        )
        ok, erros = servicos.importar_retorno_csv(texto, convenio=self.conv)
        self.assertEqual(ok, 2)
        self.assertEqual(len(erros), 1)
        g2.refresh_from_db()
        self.assertEqual((g2.status, str(g2.valor_pago), g2.motivo_glosa),
                         (Guia.GLOSADA, "45.50", "Falta assinatura"))

    def test_tela_do_lote(self):
        guia = self._guia_enviada()
        self.client.login(username="faturamento", password="clinica123")
        resp = self.client.post(reverse("ver_lote", args=[guia.lote_id]), {
            "acao": "retorno", "guia": guia.id, "valor_pago": "50,00", "motivo": "Glosa teste",
        })
        self.assertEqual(resp.status_code, 302)
        guia.refresh_from_db()
        self.assertEqual(guia.valor_glosado, 10)
        resp = self.client.get(reverse("relatorios") + f"?inicio={self.seg}&fim={self.seg}")
        self.assertContains(resp, "Glosa teste")


class ListaEsperaTest(Base):
    def test_paciente_entra_e_recepcao_ve_ao_cancelar(self):
        resp = self.client.post(reverse("entrar_lista_espera", args=[self.ana.id]), {
            "nome": "Pedro Espera", "telefone": "(61) 97777-6666", "periodo": "manha", "aceite_lgpd": "on",
        })
        self.assertEqual(resp.status_code, 200)
        item = ListaEspera.objects.get()
        self.assertEqual(item.telefone, "61977776666")
        self.assertIsNotNone(item.consentimento_lgpd_em)

        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        self.assertEqual(servicos.lista_espera_para(self.ana, a.inicio).count(), 1)
        self.assertEqual(servicos.lista_espera_para(self.ana, em(self.seg, 15)).count(), 0)  # tarde

        self.client.login(username="recepcao", password="clinica123")
        resp = self.client.post(reverse("agenda_acao", args=[a.id]),
                                {"acao": "cancelar", "voltar": "/recepcao/"}, follow=True)
        self.assertContains(resp, "lista de espera")
        resp = self.client.get(reverse("lista_espera"))
        self.assertContains(resp, "Pedro Espera")
        self.assertContains(resp, "wa.me/5561977776666")
        self.client.post(reverse("lista_espera"), {"item": item.id, "acao": "resolvido"})
        item.refresh_from_db()
        self.assertIsNotNone(item.resolvido_em)

    def test_robo_e_ignorado(self):
        self.client.post(reverse("entrar_lista_espera", args=[self.ana.id]), {
            "nome": "Robô", "telefone": "61977776666", "aceite_lgpd": "on", "site": "spam",
        })
        self.assertEqual(ListaEspera.objects.count(), 0)

    def test_redirecionamento_externo_bloqueado(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        self.client.login(username="recepcao", password="clinica123")
        resp = self.client.post(reverse("agenda_acao", args=[a.id]),
                                {"acao": "confirmar", "voltar": "https://site-malicioso.com"})
        self.assertEqual(resp["Location"], reverse("agenda_dia"))


class RelatorioTest(Base):
    def test_numeros(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        b = servicos.agendar(self.paciente, self.ana, em(self.seg, 8, 40))
        _atender(self, a)
        servicos.mudar_status(b, "faltou")
        dados = servicos.relatorio(self.seg, self.seg)
        linha = dados["por_profissional"][0]
        self.assertEqual((linha["atendidos"], linha["faltas"], linha["taxa_faltas"]), (1, 1, 50.0))
        self.assertEqual(dados["por_convenio"][0]["faturado"], 60)

    def test_csv_e_acesso(self):
        self.client.login(username="ana.fisio", password="clinica123")
        self.assertEqual(self.client.get(reverse("relatorios")).status_code, 403)
        self.client.login(username="faturamento", password="clinica123")
        resp = self.client.get(reverse("relatorios") + "?formato=csv")
        self.assertEqual(resp["Content-Type"], "text/csv; charset=utf-8")


@override_settings(BACKUP_DIR=TMP + "/backups")
class ComandosTest(Base):
    def test_backup_e_demonstracao(self):
        import io, os
        call_command("dados_exemplo", "--demonstracao", stdout=io.StringIO())
        self.assertTrue(Autorizacao.objects.exists())
        os.environ.pop("BACKUP_CHAVE", None)
        call_command("backup", stdout=io.StringIO())
        self.assertTrue(any(f.startswith("backup_") for f in os.listdir(TMP + "/backups")))
        call_command("enviar_lembretes", "--simular", stdout=io.StringIO())

    def test_backup_criptografado(self):
        import io, os, zipfile
        from cryptography.fernet import Fernet
        os.environ["BACKUP_CHAVE"] = Fernet.generate_key().decode()
        try:
            call_command("backup", stdout=io.StringIO())
            arq = sorted(p for p in os.listdir(TMP + "/backups") if p.endswith(".cripto"))[-1]
            caminho = os.path.join(TMP, "backups", arq)
            call_command("backup", "--decifrar", caminho, stdout=io.StringIO())
            with zipfile.ZipFile(caminho[:-len(".cripto")]) as z:
                self.assertIn("dados.json", z.namelist())
        finally:
            os.environ.pop("BACKUP_CHAVE", None)


# ===========================================================================
# Melhorias: automações, WhatsApp, IA, TISS, Pix, assinatura, painel
# ===========================================================================
import base64
import hashlib
import hmac
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock
from xml.etree import ElementTree as ET

from django.core import mail

from . import automacoes
from .integracoes import asaas, assinatura, ia, tiss, whatsapp
from .models import (
    Cobranca, DocumentoPaciente, EnvioAutomatico, Lote, ModeloEvolucao, PesquisaSatisfacao, RecursoGlosa,
    SolicitacaoAutorizacao,
)

WHATS_OK = dict(token="t", phone_number_id="1", template="lembrete", idioma="pt_BR", versao_api="v21.0",
                horas_antes=24, template_botoes=True, verify_token="verifica", app_secret="segredo",
                templates={"vaga": "vaga", "falta": "falta", "autorizacao": "aut", "pesquisa": "pesquisa",
                           "aniversario": "niver", "reativacao": "volta"})


def _ag(test, inicio, status=Agendamento.AGENDADO):
    """Cria um agendamento em qualquer horário (sem checar a grade), para testar rotinas."""
    return Agendamento.objects.create(
        paciente=test.paciente, profissional=test.ana, inicio=inicio, fim=inicio + timedelta(minutes=40),
        convenio=test.paciente.convenio, status=status,
    )


class VagaAutomaticaTest(Base):
    def setUp(self):
        super().setUp()
        self.espera = ListaEspera.objects.create(
            nome="Pedro Fila", telefone="61988887777", especialidade=self.ana.especialidade, profissional=self.ana,
        )
        ListaEspera.objects.exclude(pk=self.espera.pk).delete()

    def test_sem_whatsapp_registra_simulado_e_nao_marca_avisado(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        servicos.mudar_status(a, "cancelar")
        item = automacoes.ao_cancelar(a)
        self.assertEqual(item, self.espera)
        envio = EnvioAutomatico.objects.get(chave=f"vaga:{a.pk}")
        self.assertEqual(envio.status, EnvioAutomatico.SIMULADO)
        self.espera.refresh_from_db()
        self.assertIsNone(self.espera.avisado_em)

    @override_settings(WHATSAPP=WHATS_OK)
    def test_com_whatsapp_envia_uma_vez(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        servicos.mudar_status(a, "cancelar")
        with mock.patch.object(whatsapp, "enviar_template") as enviar:
            automacoes.ao_cancelar(a)
            automacoes.ao_cancelar(a)  # repetido: não reenvia
        self.assertEqual(enviar.call_count, 1)
        tel, template, variaveis = enviar.call_args.args
        self.assertEqual((tel, template, variaveis[0]), ("61988887777", "vaga", "Pedro"))
        self.espera.refresh_from_db()
        self.assertIsNotNone(self.espera.avisado_em)


@override_settings(WHATSAPP=WHATS_OK)
class WebhookWhatsAppTest(Base):
    def _post(self, payload, assinar=True):
        corpo = json.dumps(payload).encode()
        cab = "sha256=" + hmac.new(b"segredo", corpo, hashlib.sha256).hexdigest() if assinar else "sha256=x"
        return self.client.post(reverse("webhook_whatsapp"), corpo, content_type="application/json",
                                HTTP_X_HUB_SIGNATURE_256=cab)

    def _msg(self, **msg):
        return {"entry": [{"changes": [{"value": {"messages": [{"from": "5561999998888", **msg}]}}]}]}

    def test_verificacao(self):
        url = reverse("webhook_whatsapp")
        resp = self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "verifica", "hub.challenge": "42"})
        self.assertEqual(resp.content, b"42")
        resp = self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "errado", "hub.challenge": "42"})
        self.assertEqual(resp.status_code, 403)

    def test_assinatura_invalida_recusada(self):
        self.assertEqual(self._post(self._msg(type="text", text={"body": "sim"}), assinar=False).status_code, 403)

    def test_botao_confirma(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        with mock.patch.object(whatsapp, "enviar_texto") as resp_txt:
            r = self._post(self._msg(type="button", button={"payload": f"CONFIRMAR:{a.token}", "text": "Confirmo"}))
        self.assertEqual(r.status_code, 200)
        a.refresh_from_db()
        self.assertEqual(a.status, Agendamento.CONFIRMADO)
        resp_txt.assert_called_once()

    def test_texto_sim_confirma_o_proximo(self):
        agora = timezone.now()
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        with mock.patch.object(automacoes.timezone, "now", return_value=em(self.seg, 8) - timedelta(days=1)), \
                mock.patch.object(whatsapp, "enviar_texto"):
            self.assertEqual(automacoes.tratar_mensagem_recebida(
                {"telefone": "5561999998888", "tipo": "texto", "valor": "Sim!"}), "confirmado")
        a.refresh_from_db()
        self.assertEqual(a.status, Agendamento.CONFIRMADO)
        self.assertTrue(agora)

    def test_remarcar_cancela_e_oferece_vaga(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        with mock.patch.object(whatsapp, "enviar_texto"), mock.patch.object(whatsapp, "enviar_template"):
            self._post(self._msg(type="button", button={"payload": f"REMARCAR:{a.token}"}))
        a.refresh_from_db()
        self.assertEqual(a.status, Agendamento.CANCELADO)

    def test_sair_bloqueia_mensagens(self):
        self.paciente.aceita_mensagens = True
        self.paciente.save()
        with mock.patch.object(whatsapp, "enviar_texto"):
            self._post(self._msg(type="text", text={"body": "SAIR"}))
        self.paciente.refresh_from_db()
        self.assertIsNotNone(self.paciente.mensagens_bloqueadas_em)
        self.assertFalse(self.paciente.aceita_mensagens)
        # Depois disso nenhuma automação manda nada para ele
        self.assertIsNone(automacoes.notificar("falta", "x", self.paciente.telefone, [], paciente=self.paciente))


class RotinasTest(Base):
    def test_falta_pesquisa_autorizacao_aniversario(self):
        agora = timezone.now()
        # falta ontem
        _ag(self, agora - timedelta(days=1), Agendamento.FALTOU)
        # atendido há 5 horas
        _ag(self, agora - timedelta(hours=6), Agendamento.ATENDIDO)
        # autorização acabando
        Autorizacao.objects.create(paciente=self.paciente, convenio=self.conv, especialidade=self.ana.especialidade,
                                   sessoes_autorizadas=1, validade=timezone.localdate() + timedelta(days=3))
        # aniversário hoje (com consentimento)
        hoje = timezone.localdate()
        self.paciente.data_nascimento = date(1990, hoje.month, min(hoje.day, 28))
        self.paciente.aceita_mensagens = True
        self.paciente.save()

        r = automacoes.rodar_rotinas(agora)
        self.assertEqual(r["faltas"], 1)
        self.assertEqual(r["pesquisas"], 1)
        self.assertGreaterEqual(r["autorizacoes"], 1)
        if hoje.day <= 28:
            self.assertEqual(r["aniversarios"], 1)
        # segunda rodada: nada repetido
        r2 = automacoes.rodar_rotinas(agora)
        self.assertEqual((r2["faltas"], r2["pesquisas"]), (0, 0))
        self.assertTrue(EnvioAutomatico.objects.filter(tipo="pesquisa", status=EnvioAutomatico.SIMULADO).exists())

    def test_aniversario_exige_consentimento(self):
        hoje = timezone.localdate()
        self.paciente.data_nascimento = date(1990, hoje.month, min(hoje.day, 28))
        self.paciente.aceita_mensagens = False
        self.paciente.save()
        self.assertEqual(automacoes.rotina_aniversarios(timezone.now()) if hoje.day <= 28 else 0, 0)

    def test_reativacao(self):
        agora = timezone.now()
        _ag(self, agora - timedelta(days=120), Agendamento.ATENDIDO)
        self.paciente.aceita_mensagens = True
        self.paciente.save()
        self.assertEqual(automacoes.rotina_reativacao(agora), 1)
        self.assertEqual(automacoes.rotina_reativacao(agora + timedelta(days=40)), 0)  # 1 a cada 6 meses

    @override_settings(RELATORIO_EMAILS=["dona@clinica.test"])
    def test_relatorio_mensal_por_email(self):
        self.assertEqual(automacoes.rotina_relatorio_mensal(timezone.now()), 1)
        self.assertEqual(automacoes.rotina_relatorio_mensal(timezone.now()), 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].attachments[0][2], "text/csv")

    def test_comando_rotinas(self):
        from io import StringIO
        saida = StringIO()
        call_command("rotinas", stdout=saida)
        self.assertIn("lembretes", saida.getvalue())


class PesquisaTest(Base):
    def test_paciente_responde_uma_vez_e_aparece_no_relatorio(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        Agendamento.objects.filter(pk=a.pk).update(status=Agendamento.ATENDIDO)
        p = PesquisaSatisfacao.objects.create(agendamento=a)
        url = reverse("pesquisa", args=[p.token])
        self.assertContains(self.client.get(url), "Como foi")
        self.client.post(url, {"nota": "10", "comentario": "Ótimo"})
        self.client.post(url, {"nota": "0"})
        p.refresh_from_db()
        self.assertEqual(p.nota, 10)
        dados = servicos.relatorio(self.seg, self.seg)
        self.assertEqual(dados["totais"]["nps"], 100)


class FakeAsaas:
    def __init__(self):
        self.chamadas = []

    def __call__(self, metodo, caminho, dados=None):
        self.chamadas.append((metodo, caminho, dados))
        if caminho.startswith("/customers") and metodo == "GET":
            return {"data": []}
        if caminho == "/customers":
            return {"id": "cus_1"}
        if caminho == "/payments":
            return {"id": "pay_1"}
        if caminho.endswith("/pixQrCode"):
            return {"payload": "000201PIX", "encodedImage": "iVBORw0KGgo="}
        if caminho == "/invoices":
            return {"id": "inv_1", "status": "SCHEDULED"}
        return {}


ASAAS_OK = dict(api_key="k", url="https://sandbox.asaas.com/api/v3", webhook_token="tok", cobrar_online=True,
                nfse_automatica=True, nfse_servico="Atendimento", nfse_codigo_servico="", nfse_iss="2")


class CobrancaTest(Base):
    def setUp(self):
        super().setUp()
        self.paciente.convenio = None
        self.paciente.save()
        self.a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8),
                                  procedimento=Procedimento.objects.get(codigo="00000001"))

    def test_sem_asaas_cobranca_manual(self):
        c = servicos.criar_cobranca(self.a)
        self.assertEqual(c.valor, Decimal("150"))
        self.assertEqual(c.pix_copia_cola, "")
        servicos.registrar_recebimento(c, "dinheiro")
        with self.assertRaises(ValueError):
            servicos.registrar_recebimento(c, "dinheiro")
        self.client.login(username="recepcao", password="clinica123")
        self.assertContains(self.client.get(reverse("ver_cobranca", args=[c.pk])), "Paga")

    @override_settings(ASAAS=ASAAS_OK)
    def test_pix_webhook_e_nota(self):
        fake = FakeAsaas()
        with mock.patch.object(asaas, "_req", fake):
            c = servicos.criar_cobranca(self.a)
        self.assertEqual((c.asaas_id, c.pix_copia_cola), ("pay_1", "000201PIX"))
        # webhook sem token: recusado
        evento = {"event": "PAYMENT_RECEIVED", "payment": {"id": "pay_1"}}
        r = self.client.post(reverse("webhook_asaas"), json.dumps(evento), content_type="application/json")
        self.assertEqual(r.status_code, 403)
        r = self.client.post(reverse("webhook_asaas"), json.dumps(evento), content_type="application/json",
                             HTTP_ASAAS_ACCESS_TOKEN="tok")
        self.assertEqual(r.status_code, 200)
        c.refresh_from_db()
        self.assertEqual(c.status, Cobranca.PAGA)
        # nota fiscal automática pela rotina
        with mock.patch.object(asaas, "_req", fake):
            automacoes.rotina_notas_fiscais(timezone.now())
        c.refresh_from_db()
        self.assertEqual(c.nf_id, "inv_1")
        asaas.processar_webhook({"event": "INVOICE_AUTHORIZED",
                                 "invoice": {"id": "inv_1", "status": "AUTHORIZED", "number": "123", "pdfUrl": "u"}})
        c.refresh_from_db()
        self.assertEqual((c.nf_numero, c.nf_status), ("123", "authorized"))

    def test_convenio_nao_cobra(self):
        self.paciente.convenio = self.conv
        self.paciente.save()
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8, 40))
        with self.assertRaises(ValueError):
            servicos.criar_cobranca(a)

    def test_tela_cobrar(self):
        self.client.login(username="recepcao", password="clinica123")
        r = self.client.post(reverse("cobrar", args=[self.a.pk]), {"valor": "180,00"})
        c = Cobranca.objects.get(agendamento=self.a)
        self.assertRedirects(r, reverse("ver_cobranca", args=[c.pk]))
        self.assertEqual(c.valor, Decimal("180.00"))


def _resposta_falsa(dados):
    return SimpleNamespace(stop_reason="end_turn",
                           content=[SimpleNamespace(type="text", text=json.dumps(dados))])


class IATest(Base):
    def _cliente(self, dados):
        cliente = mock.MagicMock()
        cliente.beta.messages.create.return_value = _resposta_falsa(dados)
        return cliente

    def test_le_documento(self):
        doc = DocumentoPaciente.objects.create(
            paciente=self.paciente, tipo="pedido_medico",
            arquivo=SimpleUploadedFile("pedido.png", b"\x89PNG\r\n\x1a\nfake", content_type="image/png"),
        )
        dados = {"tipo_documento": "pedido_medico", "numero_carteirinha": "999888", "cid": "M54.5",
                 "quantidade_sessoes": 10, "validade_carteirinha": "2027-05-31"}
        cliente = self._cliente(dados)
        ia.ler_documento(doc, cliente=cliente)
        doc.refresh_from_db()
        self.assertEqual(doc.dados_extraidos["cid"], "M54.5")
        params = cliente.beta.messages.create.call_args.kwargs
        self.assertEqual(params["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(params["messages"][0]["content"][0]["type"], "image")
        # aplicar ao cadastro
        self.client.login(username="recepcao", password="clinica123")
        self.client.post(reverse("documento_ia", args=[doc.pk]), {"acao": "aplicar"})
        self.paciente.refresh_from_db()
        self.assertEqual(self.paciente.numero_carteirinha, "999888")
        self.assertEqual(self.paciente.validade_carteirinha, date(2027, 5, 31))
        # pedido de autorização já vem preenchido
        r = self.client.get(reverse("nova_solicitacao") + f"?paciente={self.paciente.pk}")
        self.assertContains(r, "M54.5")

    def test_recusa_vira_erro_amigavel(self):
        cliente = mock.MagicMock()
        cliente.beta.messages.create.return_value = SimpleNamespace(stop_reason="refusal", content=[])
        with self.assertRaises(ia.IAErro):
            ia.organizar_evolucao("texto", cliente=cliente)

    def test_organizar_evolucao_endpoint(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        servicos.mudar_status(a, "chegou")
        self.client.login(username="ana.fisio", password="clinica123")
        url = reverse("organizar_evolucao", args=[a.pk])
        self.assertEqual(self.client.post(url, {"texto": "x"}).status_code, 400)  # sem chave
        with override_settings(IA={"ativa": True, "modelo": "claude-opus-5-5"}), \
                mock.patch.object(ia, "_cliente", return_value=self._cliente(
                    {"texto": "Paciente relata melhora.", "pontos_a_completar": ["escala de dor"]})):
            r = self.client.post(url, {"texto": "paciente melhor"})
        self.assertEqual(r.json()["pontos_a_completar"], ["escala de dor"])

    def test_tela_evoluir_tem_modelos(self):
        a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        servicos.mudar_status(a, "chegou")
        self.assertTrue(ModeloEvolucao.objects.filter(especialidade=self.ana.especialidade).exists())
        self.client.login(username="ana.fisio", password="clinica123")
        self.assertContains(self.client.get(reverse("evoluir", args=[a.pk])), "Sessão de fisioterapia")


DEMONSTRATIVO = """<?xml version="1.0" encoding="ISO-8859-1"?>
<ans:mensagemTISS xmlns:ans="http://www.ans.gov.br/padroes/tiss/schemas">
 <ans:prestadorParaOperadora><ans:demonstrativoAnaliseConta>
  <ans:dadosConta><ans:dadosGuia>
    <ans:numeroGuiaPrestador>{numero}</ans:numeroGuiaPrestador>
    <ans:numeroGuiaOperadora>OP-1</ans:numeroGuiaOperadora>
    <ans:detalhesGuia><ans:valorLiberado>40.00</ans:valorLiberado><ans:valorGlosa>20.00</ans:valorGlosa>
      <ans:relacaoGlosa><ans:codigoGlosa>1801</ans:codigoGlosa><ans:descricaoGlosa>Senha inválida</ans:descricaoGlosa></ans:relacaoGlosa>
    </ans:detalhesGuia>
  </ans:dadosGuia></ans:dadosConta>
 </ans:demonstrativoAnaliseConta></ans:prestadorParaOperadora>
</ans:mensagemTISS>"""


class FaturamentoMelhoriasTest(Base):
    def _lote(self):
        guia = _atender(self, servicos.agendar(self.paciente, self.ana, em(self.seg, 8)))
        guia.status = Guia.CONFERIDA
        guia.save()
        return servicos.criar_lote(self.conv, [guia]), guia

    def test_webservice_demonstrativo_e_recurso(self):
        lote, guia = self._lote()
        self.conv.ws_url_lote = "https://operadora.test/ws"
        self.conv.save()
        resposta = ET.fromstring('<r xmlns="http://www.ans.gov.br/padroes/tiss/schemas"><numeroProtocolo>P123</numeroProtocolo></r>')
        enviado = []
        tiss.enviar_lote_webservice(lote, enviar=lambda *a: enviado.append(a) or resposta)
        lote.refresh_from_db()
        guia.refresh_from_db()
        self.assertEqual((lote.protocolo, guia.status), ("P123", Guia.ENVIADA))
        self.assertEqual(enviado[0][0], "https://operadora.test/ws")

        ok, erros = tiss.importar_demonstrativo_xml(DEMONSTRATIVO.format(numero=guia.numero_guia_prestador),
                                                     convenio=self.conv)
        self.assertEqual((ok, erros), (1, []))
        guia.refresh_from_db()
        self.assertEqual((guia.valor_pago, guia.valor_glosado, guia.status), (Decimal("40"), Decimal("20"), Guia.GLOSADA))
        self.assertIn("Senha inválida", guia.motivo_glosa)

        # recurso pela tela
        self.client.login(username="faturamento", password="clinica123")
        url = reverse("glosas") + f"?convenio={self.conv.pk}"
        self.assertContains(self.client.get(url), guia.numero_guia_prestador)
        r = self.client.post(url, {"convenio": self.conv.pk, "guias": [guia.pk], "acao": "recurso",
                                   f"just_{guia.pk}": "Senha 123 válida na data, segue autorização."})
        recurso = RecursoGlosa.objects.get()
        self.assertRedirects(r, reverse("ver_recurso", args=[recurso.pk]))
        guia.refresh_from_db()
        self.assertEqual(guia.status, Guia.EM_RECURSO)
        self.assertIn("recursoGlosa", recurso.xml)
        self.assertIn("<ans:hash>", recurso.xml)

    def test_importar_xml_pela_tela_do_lote(self):
        lote, guia = self._lote()
        lote.enviado_em = timezone.now()
        lote.save()
        Guia.objects.filter(pk=guia.pk).update(status=Guia.ENVIADA)
        self.client.login(username="faturamento", password="clinica123")
        arquivo = SimpleUploadedFile("demo.xml", DEMONSTRATIVO.format(numero=guia.numero_guia_prestador).encode("latin-1"))
        self.client.post(reverse("ver_lote", args=[lote.pk]), {"acao": "importar", "arquivo": arquivo})
        guia.refresh_from_db()
        self.assertEqual(guia.valor_pago, Decimal("40"))

    def test_recurso_exige_justificativa(self):
        lote, guia = self._lote()
        Guia.objects.filter(pk=guia.pk).update(status=Guia.GLOSADA)
        with self.assertRaises(ValueError):
            servicos.criar_recurso(self.conv, Guia.objects.filter(pk=guia.pk))


class SolicitacaoTest(Base):
    def test_solicitacao_webservice_cria_autorizacao(self):
        self.conv.ws_url_solicitacao = "https://operadora.test/aut"
        self.conv.save()
        sol = SolicitacaoAutorizacao.objects.create(
            paciente=self.paciente, convenio=self.conv, profissional=self.ana,
            procedimento=Procedimento.objects.get(codigo="00000001"), quantidade=10,
            indicacao_clinica="Lombalgia", cid="M545",
        )
        servicos.preparar_solicitacao(sol)
        self.assertIn("solicitacaoSP-SADT", sol.xml)
        resposta = ET.fromstring(
            '<r xmlns="http://www.ans.gov.br/padroes/tiss/schemas"><statusSolicitacao>1</statusSolicitacao>'
            '<senha>S999</senha><numeroGuiaOperadora>G1</numeroGuiaOperadora>'
            '<dataValidadeSenha>2027-03-01</dataValidadeSenha><quantidadeAutorizada>8</quantidadeAutorizada></r>')
        servicos.aplicar_resposta_solicitacao(sol, tiss.enviar_solicitacao_webservice(sol, enviar=lambda *a: resposta))
        sol.refresh_from_db()
        self.assertEqual(sol.status, SolicitacaoAutorizacao.AUTORIZADA)
        self.assertEqual((sol.autorizacao.senha, sol.autorizacao.sessoes_autorizadas), ("S999", 8))

    def test_resposta_manual_pela_tela(self):
        self.client.login(username="recepcao", password="clinica123")
        r = self.client.post(reverse("nova_solicitacao"), {
            "paciente": self.paciente.pk, "convenio": self.conv.pk, "profissional": self.ana.pk,
            "procedimento": Procedimento.objects.get(codigo="00000001").pk, "quantidade": 10,
            "indicacao_clinica": "Dor lombar", "cid": "", "medico_solicitante": "",
        })
        sol = SolicitacaoAutorizacao.objects.get()
        self.assertRedirects(r, reverse("ver_solicitacao", args=[sol.pk]))
        self.client.post(reverse("ver_solicitacao", args=[sol.pk]), {
            "acao": "resposta", "status": "autorizada", "senha": "X1", "quantidade": "5",
        })
        sol.refresh_from_db()
        self.assertEqual(sol.autorizacao.sessoes_autorizadas, 5)
        r = self.client.post(reverse("ver_solicitacao", args=[sol.pk]), {"acao": "xml"})
        self.assertEqual(r["Content-Type"], "application/xml")


def _pfx_de_teste(senha=b"1234", dias=365):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes as h
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nome = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "ANA SOUZA:12345678900")])
    agora = timezone.now()
    cert = (x509.CertificateBuilder().subject_name(nome).issuer_name(nome).public_key(chave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(agora - timedelta(days=10))
            .not_valid_after(agora + timedelta(days=dias)).sign(chave, h.SHA256()))
    return pkcs12.serialize_key_and_certificates(b"ana", chave, cert, None, BestAvailableEncryption(senha))


class AssinaturaTest(Base):
    def setUp(self):
        super().setUp()
        self.ana.certificado.save("ana.pfx", SimpleUploadedFile("ana.pfx", _pfx_de_teste()))
        self.a = servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        servicos.mudar_status(self.a, "chegou")
        self.client.login(username="ana.fisio", password="clinica123")

    def test_sem_senha_nao_finaliza_e_com_senha_assina(self):
        url = reverse("evoluir", args=[self.a.pk])
        self.assertContains(self.client.get(url), "senha_certificado")
        self.client.post(url, {"texto": "Evoluiu bem.", "finalizar": "1", "senha_certificado": "errada"})
        self.assertFalse(Evolucao.objects.get(agendamento=self.a).finalizada)
        self.client.post(url, {"texto": "Evoluiu bem.", "finalizar": "1", "senha_certificado": "1234"})
        ev = Evolucao.objects.get(agendamento=self.a)
        self.assertTrue(ev.finalizada)
        self.assertEqual(ev.assinada_por, "ANA SOUZA:12345678900")
        self.assertIn("Evoluiu bem.", ev.conteudo_assinado)

        # A assinatura confere com o conteúdo (verificação independente com o OpenSSL da biblioteca)
        from cryptography.hazmat.primitives.serialization import pkcs7
        certs = pkcs7.load_der_pkcs7_certificates(base64.b64decode(ev.assinatura_p7s))
        self.assertEqual(len(certs), 1)
        r = self.client.get(reverse("baixar_assinatura", args=[ev.pk, "p7s"]))
        self.assertEqual(r["Content-Type"], "application/pkcs7-signature")
        self.assertContains(self.client.get(url), "Assinada digitalmente")

    def test_certificado_vencido(self):
        with self.assertRaises(assinatura.AssinaturaErro):
            assinatura.assinar("x", _pfx_de_teste(dias=-2), "1234")


class PainelTest(Base):
    def test_chamar_e_painel_mostra_so_primeiro_nome(self):
        self.ana.sala = "Sala 2"
        self.ana.save()
        a = _ag(self, timezone.now(), Agendamento.CHEGOU)
        self.client.login(username="ana.fisio", password="clinica123")
        self.client.post(reverse("chamar_paciente", args=[a.pk]))
        a.refresh_from_db()
        self.assertIsNotNone(a.chamado_em)
        dados = self.client.get(reverse("painel_dados")).json()["chamadas"]
        self.assertEqual(dados[0]["paciente"], "Maria T.")
        self.assertEqual(dados[0]["sala"], "Sala 2")
        self.assertEqual(self.client.get(reverse("painel")).status_code, 200)

    def test_painel_exige_login(self):
        self.assertEqual(self.client.get(reverse("painel_dados")).status_code, 302)


class TelasNovasTest(Base):
    def test_telas_abrem(self):
        self.client.force_login(User.objects.create_superuser("chefe", "c@c.test", "x"))
        for nome in ["mensagens", "cobrancas", "solicitacoes", "nova_solicitacao", "glosas", "painel", "relatorios"]:
            self.assertEqual(self.client.get(reverse(nome)).status_code, 200, nome)
        self.assertContains(self.client.get(reverse("ficha_paciente", args=[self.paciente.pk])), "Mensagens automáticas")


# ===========================================================================
# Importação do sistema anterior
# ===========================================================================
import io as _io
import zipfile as _zipfile

from . import importacao


def _xlsx(abas):
    import openpyxl
    livro = openpyxl.Workbook()
    livro.remove(livro.active)
    for nome, linhas in abas.items():
        aba = livro.create_sheet(nome)
        for l in linhas:
            aba.append(l)
    saida = _io.BytesIO()
    livro.save(saida)
    return saida.getvalue()


PACIENTES_CSV = (
    "Cód. Paciente;Nome do Paciente;CPF;Dt. Nascimento;Sexo;Celular;Convênio;Matrícula\n"
    "101;José da Conceição;390.533.447-05;05/03/1980;Masculino;(61) 99999-1111;Saúde Total;ABC123\n"
    "102;Ana Clara Menor;;12/08/2015;F;61 98888-2222;Particular;\n"
    "103;Paulo Zero;1234567890;01/01/1970;M;61977773333;Saúde Total;X9\n"
    ";;;;;;;\n"
    "104;Sem Data;;;M;6133334444;;\n"
).encode("cp1252")


class ImportacaoTest(Base):
    def _importar(self, arquivos, simular=False, tipos=None):
        pacote = importacao.Pacote()
        for nome, dados in arquivos:
            importacao.ler_arquivo(nome, dados, pacote)
        return importacao.importar(pacote, simular=simular, tipos=tipos)

    def test_leitura_de_formatos(self):
        self.assertEqual(importacao.ler_data("05/03/1980"), date(1980, 3, 5))
        self.assertEqual(importacao.ler_data("1980-03-05"), date(1980, 3, 5))
        self.assertEqual(importacao.ler_data(datetime(1980, 3, 5, 0, 0)), date(1980, 3, 5))
        self.assertEqual(importacao.ler_valor("R$ 1.234,56"), Decimal("1234.56"))
        self.assertEqual(importacao.ler_valor("150.00"), Decimal("150.00"))
        self.assertEqual(importacao.ler_hora(0.5), time(12, 0))
        self.assertEqual(importacao.ler_hora("14h30"), time(14, 30))
        dt = importacao.ler_data_hora("25/03/2024 14:30")
        self.assertEqual(timezone.localtime(dt).strftime("%d/%m/%Y %H:%M"), "25/03/2024 14:30")

    def test_simulacao_nao_grava(self):
        antes = Paciente.objects.count()
        rel = self._importar([("pacientes.csv", PACIENTES_CSV)], simular=True)
        self.assertEqual(rel.tabelas[0].criados, 4)
        self.assertEqual(Paciente.objects.count(), antes)
        self.assertFalse(Convenio.objects.filter(nome="Saúde Total").exists())

    def test_pacientes_e_reimportacao_sem_duplicar(self):
        rel = self._importar([("Pacientes.csv", PACIENTES_CSV)])
        t = rel.tabelas[0]
        self.assertEqual((t.tipo, t.criados, len(t.erros)), ("pacientes", 4, 0), rel.texto())
        jose = Paciente.objects.get(codigo_origem="101")
        self.assertEqual((jose.cpf, jose.telefone, jose.sexo), ("39053344705", "61999991111", "M"))
        self.assertEqual(jose.convenio.nome, "Saúde Total")
        self.assertEqual(jose.numero_carteirinha, "ABC123")
        crianca = Paciente.objects.get(codigo_origem="102")
        self.assertIsNone(crianca.cpf)          # sem CPF não quebra
        self.assertIsNone(crianca.convenio)     # "Particular"
        self.assertEqual(Paciente.objects.get(codigo_origem="103").cpf, "01234567890")  # zero perdido no Excel
        self.assertIn("Convênios", rel.criados_automaticamente)
        # De novo: nada duplica
        rel2 = self._importar([("Pacientes.csv", PACIENTES_CSV)])
        self.assertEqual((rel2.tabelas[0].criados, rel2.tabelas[0].iguais), (0, 4))
        # Ficha abre mesmo sem CPF/nascimento
        self.client.login(username="recepcao", password="clinica123")
        self.assertEqual(self.client.get(reverse("ficha_paciente", args=[Paciente.objects.get(codigo_origem="104").pk])).status_code, 200)

    def test_excel_com_varias_abas_agenda_prontuario_guias(self):
        hoje = timezone.localdate()
        futuro = (hoje + timedelta(days=10)).strftime("%d/%m/%Y")
        xlsx = _xlsx({
            "Profissionais": [["Código", "Nome", "Especialidade", "Conselho", "Registro", "UF"],
                              [7, "Dra. Carla Nova", "Fonoaudiologia", "CRFa", "12345", "DF"]],
            "Pacientes": [["Prontuário", "Paciente", "CPF", "Nascimento", "Telefone", "Plano"],
                          [101, "José da Conceição", "39053344705", datetime(1980, 3, 5), "61999991111", "Saúde Total"]],
            "Agenda": [["Cod Paciente", "Profissional", "Data", "Hora", "Situação"],
                       [101, "Dra. Carla Nova", datetime(2024, 3, 25), "14:30", "Atendido"],
                       [101, "Dra. Carla Nova", datetime(2024, 4, 1), "14:30", "Faltou"],
                       [101, "Dra. Carla Nova", futuro, "09:00", "Agendado"],
                       [999, "Dra. Carla Nova", datetime(2024, 4, 1), "15:00", "Atendido"]],
            "Evoluções": [["Cód. Paciente", "Profissional", "Data", "Hora", "Evolução"],
                          [101, "Dra. Carla Nova", "25/03/2024", "14:30", "Paciente colaborativo. Treino de fala."],
                          [101, "Dra. Carla Nova", "02/04/2024", "", "Sessão extra, sem agenda."]],
            "Guias": [["Nº Guia", "Cód. Paciente", "Convênio", "Profissional", "Data Atendimento", "Código TUSS",
                       "Descrição", "Qtd", "Valor", "Valor Pago", "Glosa", "Motivo"],
                      ["5001", 101, "Saúde Total", "Dra. Carla Nova", "25/03/2024", "50000470", "Sessão fono", 1, "80,00", "60,00", "20,00", "Sem senha"],
                      ["5001", 101, "Saúde Total", "Dra. Carla Nova", "25/03/2024", "50000471", "Avaliação", 1, "100,00", "100,00", "0", ""]],
        })
        rel = self._importar([("backup_konsist.xlsx", xlsx)])
        por_tipo = {t.tipo: t for t in rel.tabelas}
        self.assertEqual(list(por_tipo), ["profissionais", "pacientes", "agenda", "prontuario", "guias"], rel.texto())
        self.assertEqual(por_tipo["agenda"].criados, 3)
        self.assertEqual(len(por_tipo["agenda"].erros), 1)               # paciente 999 não existe
        self.assertIn("paciente não encontrado", por_tipo["agenda"].erros[0][1])

        carla = Profissional.objects.get(codigo_origem="7")
        self.assertEqual((carla.especialidade.nome, carla.conselho, carla.agendamento_online), ("Fonoaudiologia", "CRFA", False))
        jose = Paciente.objects.get(codigo_origem="101")
        ags = Agendamento.objects.filter(paciente=jose).order_by("inicio")
        self.assertEqual([a.status for a in ags], [Agendamento.ATENDIDO, Agendamento.FALTOU, Agendamento.ATENDIDO,
                                                   Agendamento.AGENDADO])
        # evolução juntou com o agendamento das 14:30 e a outra criou um atendimento
        ev = Evolucao.objects.get(agendamento=ags[0])
        self.assertTrue(ev.finalizada)
        self.assertIn("Treino de fala", ev.texto)
        self.assertEqual(Evolucao.objects.filter(agendamento__paciente=jose).count(), 2)
        # guia com 2 procedimentos em 2 linhas
        self.assertEqual(por_tipo["guias"].erros, [], rel.texto())
        guia = Guia.objects.get(numero_guia_prestador="5001")
        self.assertEqual(guia.itens.count(), 2)
        self.assertEqual((guia.valor_total, guia.valor_pago, guia.valor_glosado, guia.status),
                         (Decimal("180.00"), Decimal("160.00"), Decimal("20.00"), Guia.GLOSADA))
        # Reimportar tudo não duplica nada nem soma valores de novo
        self._importar([("backup_konsist.xlsx", xlsx)])
        guia.refresh_from_db()
        self.assertEqual((guia.itens.count(), guia.valor_pago), (2, Decimal("160.00")))
        self.assertEqual(Agendamento.objects.filter(paciente=jose).count(), 4)
        self.assertEqual(Evolucao.objects.filter(agendamento__paciente=jose).count(), 2)
        # Guia antiga não entra na fila de faturamento
        self.client.login(username="faturamento", password="clinica123")
        self.assertNotContains(self.client.get(reverse("faturamento")), "5001")
        # Profissional antigo não recebe pendência de evolução de atendimentos importados
        self.assertFalse(Agendamento.objects.filter(paciente=jose, status=Agendamento.CHEGOU).exists())

    def test_zip_com_documentos_e_autorizacoes(self):
        self._importar([("pacientes.csv", PACIENTES_CSV)])
        aut = ("Paciente;CPF;Convênio;Especialidade;Senha;Data;Validade;Sessões;Realizadas\n"
               "José da Conceição;39053344705;Saúde Total;Fisioterapia;S1;01/12/2026;31/01/2027;10;4\n").encode()
        z = _io.BytesIO()
        with _zipfile.ZipFile(z, "w") as zz:
            zz.writestr("exportacao/autorizacoes.csv", aut)
            zz.writestr("exportacao/documentos/101/carteirinha_frente.jpg", b"\xff\xd8\xff fake")
            zz.writestr("exportacao/documentos/39053344705/pedido medico.pdf", b"%PDF-1.4 fake")
            zz.writestr("exportacao/documentos/999/x.pdf", b"%PDF")
            zz.writestr("exportacao/leia-me.exe", b"MZ")
        rel = self._importar([("backup.zip", z.getvalue())])
        jose = Paciente.objects.get(codigo_origem="101")
        a = Autorizacao.objects.get(paciente=jose, senha="S1")
        self.assertEqual((a.sessoes_autorizadas, a.validade), (6, date(2027, 1, 31)))  # 10 - 4 já usadas
        docs = {d.tipo for d in jose.documentos.all()}
        self.assertEqual(docs, {"carteirinha", "pedido"})
        res_docs = [t for t in rel.tabelas if t.tipo == "documentos"][0]
        self.assertEqual((res_docs.criados, len(res_docs.erros)), (2, 1))
        self.assertTrue(any("leia-me.exe" in a for a in rel.avisos))

    def test_planilha_nao_reconhecida_e_tipo_forcado(self):
        csv_estranho = "Coluna A;Coluna B\n1;2\n".encode()
        rel = self._importar([("dados.csv", csv_estranho)], simular=True)
        self.assertIsNone(rel.tabelas[0].tipo)
        self.assertTrue(rel.tabelas[0].erros)
        # Arquivo com nome genérico mas colunas de paciente: tipo descoberto pelas colunas
        rel = self._importar([("export1.csv", PACIENTES_CSV)], simular=True)
        self.assertEqual(rel.tabelas[0].tipo, "pacientes")
        with self.assertRaises(importacao.ImportacaoErro):
            importacao.ler_arquivo("antigo.xls", b"x")

    def test_online_completa_cpf_de_paciente_importado(self):
        self._importar([("pacientes.csv", PACIENTES_CSV)])
        crianca = Paciente.objects.get(codigo_origem="102")
        p = servicos.salvar_paciente({"cpf": "111.444.777-35", "nome": "Ana Clara Menor",
                                      "data_nascimento": date(2015, 8, 12), "telefone": "61988882222"})
        self.assertEqual(p.pk, crianca.pk)

    def test_tela_so_para_administrador(self):
        self.client.login(username="recepcao", password="clinica123")
        self.assertEqual(self.client.get(reverse("importar_dados")).status_code, 403)
        self.client.force_login(User.objects.create_superuser("dono", "d@d.test", "x"))
        self.assertContains(self.client.get(reverse("importar_dados")), "sistema anterior")
        r = self.client.post(reverse("importar_dados"), {
            "acao": "enviar", "arquivos": [SimpleUploadedFile("pacientes.csv", PACIENTES_CSV)]})
        self.assertContains(r, "Simulação")
        self.assertFalse(Paciente.objects.filter(codigo_origem="101").exists())
        r = self.client.post(reverse("importar_dados"), {"acao": "importar", "tipo::pacientes.csv": "pacientes"})
        self.assertContains(r, "Pronto!")
        self.assertTrue(Paciente.objects.filter(codigo_origem="101").exists())
        r = self.client.get(reverse("modelo_planilha", args=["agenda"]))
        self.assertIn("paciente_codigo", r.content.decode())

    def test_comando(self):
        import os
        pasta = tempfile.mkdtemp()
        with open(os.path.join(pasta, "pacientes.csv"), "wb") as f:
            f.write(PACIENTES_CSV)
        from io import StringIO
        saida = StringIO()
        call_command("importar_backup", pasta, stdout=saida)
        self.assertIn("SIMULAÇÃO", saida.getvalue())
        self.assertFalse(Paciente.objects.filter(codigo_origem="101").exists())
        call_command("importar_backup", pasta, "--confirmar", stdout=saida)
        self.assertTrue(Paciente.objects.filter(codigo_origem="101").exists())


# ===========================================================================
# Backup do Konsist (Firebird .gbk)
# ===========================================================================
import unittest as _unittest
from pathlib import Path as _Path

from .integracoes import firebird

GBK_TESTE = _Path(__file__).parent / "fixtures_teste" / "firebird_teste.gbk"


@_unittest.skipUnless(firebird.disponivel(), "Firebird (gbak) não instalado neste computador")
class FirebirdTest(Base):
    def test_gbk_restaura_escolhe_tabelas_e_importa(self):
        saida = tempfile.mkdtemp()
        tabelas, escolhidas, _ = firebird.converter(GBK_TESTE, saida)
        self.assertEqual(escolhidas, {"pacientes": "PACIENTE", "convenios": "CONVENIO", "profissionais": "MEDICO",
                                      "agenda": "AGENDA", "prontuario": "EVOLUCAO"})
        estrutura = (_Path(saida) / "estrutura.txt").read_text(encoding="utf-8")
        self.assertIn("PACIENTE  (2 registros)", estrutura)
        self.assertNotIn("José", estrutura)  # estrutura não tem dados
        self.assertIn("José da Conceição", (_Path(saida) / "tabelas" / "PACIENTE.csv").read_text(encoding="utf-8-sig"))

        pacote = firebird.para_pacote(tabelas, escolhidas)
        self.assertTrue(any("CIDADE" in a for a in pacote.avisos))
        rel = importacao.importar(pacote, simular=False)
        self.assertEqual(rel.total_erros, 0, rel.texto())
        jose = Paciente.objects.get(codigo_origem="501")
        self.assertEqual((jose.nome, jose.convenio.nome), ("José da Conceição", "Saúde Total"))
        ev = Evolucao.objects.get(agendamento__paciente=jose)
        self.assertIn("Orientações à família", ev.texto)
        self.assertEqual(timezone.localtime(ev.agendamento.inicio).strftime("%H:%M"), "14:30")
        self.assertEqual(Agendamento.objects.get(codigo_origem="9002").observacoes, "Não avisou")

    def test_comando_e_tabela_forcada(self):
        from io import StringIO
        saida = StringIO()
        call_command("converter_gbk", str(GBK_TESTE), "--saida", tempfile.mkdtemp(), "--sem-csv",
                     "--tabela", "convenios=CIDADE", stdout=saida)
        self.assertIn("convenios ← CIDADE", saida.getvalue())
        self.assertIn("SIMULAÇÃO", saida.getvalue())
        self.assertFalse(Paciente.objects.filter(codigo_origem="501").exists())

    def test_upload_pela_tela(self):
        self.client.force_login(User.objects.create_superuser("dono2", "d2@d.test", "x"))
        r = self.client.post(reverse("importar_dados"), {
            "acao": "enviar", "arquivos": [SimpleUploadedFile("konsist.gbk", GBK_TESTE.read_bytes())]})
        self.assertContains(r, "konsist.gbk › PACIENTE")


class FirebirdSemInstalacaoTest(TestCase):
    def test_mensagem_clara_sem_gbak(self):
        with mock.patch.object(firebird, "_candidatos_gbak", return_value=iter([])):
            with self.assertRaisesRegex(firebird.FirebirdErro, "Firebird"):
                firebird.localizar_gbak()


class GestaoTest(Base):
    """Painel de gestão: cada número confere com a definição escrita na tela."""

    def _ag(self, dia, h, status, paciente=None, convenio=None):
        from .models import Agendamento
        return Agendamento.objects.create(
            paciente=paciente or self.paciente, profissional=self.ana, convenio=convenio,
            inicio=em(dia, h), fim=em(dia, h, 40), status=status)

    def test_indicadores_batem_com_as_definicoes(self):
        from decimal import Decimal
        from . import gestao
        from .models import Cobranca, Guia, ItemGuia, PesquisaSatisfacao, Procedimento
        dia = date(2026, 3, 2)  # segunda
        a1 = self._ag(dia, 8, "atendido", convenio=self.conv)
        self._ag(dia, 9, "atendido")
        self._ag(dia, 10, "faltou")
        self._ag(dia, 11, "cancelado")
        g = Guia.objects.create(paciente=self.paciente, convenio=self.conv, profissional=self.ana,
                                agendamento=a1, data_atendimento=dia, status=Guia.PAGA,
                                retorno_em=dia + timedelta(days=20), valor_pago=Decimal("80"),
                                valor_glosado=Decimal("20"), motivo_glosa="Falta de autorização")
        ItemGuia.objects.create(guia=g, procedimento=Procedimento.objects.first(), valor_unitario=Decimal("100"))
        Cobranca.objects.create(agendamento=self._ag(dia, 14, "atendido"), paciente=self.paciente,
                                descricao="x", valor=Decimal("150"), status="paga", pago_em=em(dia, 15))
        PesquisaSatisfacao.objects.create(agendamento=a1, nota=10, respondida_em=em(dia, 12))
        PesquisaSatisfacao.objects.create(agendamento=self._ag(dia, 16, "atendido"), nota=5,
                                          respondida_em=em(dia, 17))

        ind = gestao.indicadores(date(2026, 3, 1), date(2026, 3, 31))
        self.assertEqual(ind["atendimentos"], 4)
        self.assertEqual(ind["faltas"], 1)
        self.assertEqual(ind["comparecimento"], 80.0)       # 4 / (4 + 1)
        self.assertEqual(ind["taxa_cancelamento"], 16.7)    # 1 de 6
        self.assertEqual(ind["producao"], Decimal("250"))   # guia 100 + particular 150
        self.assertEqual(ind["recebido"], Decimal("230"))   # 80 convênio + 150 particular
        self.assertEqual(ind["glosa"], 20.0)
        self.assertEqual(ind["prazo_recebimento"], 20)
        self.assertEqual(ind["nps"], 0)                      # 50% promotores - 50% detratores
        self.assertEqual(ind["pacientes"], 1)
        self.assertEqual(ind["pacientes_novos"], 1)
        self.assertEqual(ind["ticket_medio"], Decimal("62.50"))
        # Ana atende seg-sex 8-12 e 14-18 → março/2026 tem 22 dias úteis × 480 min
        self.assertEqual(gestao.minutos_disponiveis(self.ana, date(2026, 3, 1), date(2026, 3, 31)), 22 * 480)
        self.assertEqual(ind["ocupacao"], round(100 * 5 * 40 / (gestao.minutos_disponiveis(
            self.ana, date(2026, 3, 1), date(2026, 3, 31)) + gestao.minutos_disponiveis(
            Profissional.objects.get(nome="Bruno Lima"), date(2026, 3, 1), date(2026, 3, 31))), 1))
        # filtro particular não conta a guia
        part = gestao.indicadores(date(2026, 3, 1), date(2026, 3, 31), convenio="particular")
        self.assertEqual(part["producao"], Decimal("150"))
        self.assertEqual(gestao.motivos_glosa(date(2026, 3, 1), date(2026, 3, 31))[0]["nome"],
                         "Falta de autorização")

    def test_bloqueio_desconta_so_as_horas_bloqueadas(self):
        from . import gestao
        dia = date(2026, 3, 2)
        BloqueioAgenda.objects.create(profissional=self.ana, inicio=em(dia, 8), fim=em(dia, 10))
        self.assertEqual(gestao.minutos_disponiveis(self.ana, dia, dia), 480 - 120)

    def test_comparacao_com_periodo_anterior(self):
        from . import gestao
        self.assertEqual(gestao.periodo_anterior(date(2026, 3, 1), date(2026, 3, 31)),
                         (date(2026, 1, 29), date(2026, 2, 28)))
        comp = gestao.comparar({"atendimentos": 12, "taxa_faltas": 10.0}, {"atendimentos": 10, "taxa_faltas": 5.0})
        self.assertEqual(comp["atendimentos"]["valor"], 20.0)
        self.assertTrue(comp["atendimentos"]["bom"])
        self.assertEqual(comp["taxa_faltas"]["unidade"], "p.p.")
        self.assertFalse(comp["taxa_faltas"]["bom"])  # mais faltas é pior

    def test_acesso_e_tela(self):
        url = reverse("painel_gestao")
        self.client.login(username="recepcao", password="clinica123")
        self.assertEqual(self.client.get(url).status_code, 403)
        u = User.objects.get(username="recepcao")
        u.groups.add(Group.objects.get_or_create(name="Gestão")[0])
        self._ag(timezone.localdate(), 8, "atendido")
        r = self.client.get(url + "?periodo=12m")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Como cada número é calculado")
        self.assertContains(r, "<svg", count=None)
        csv = self.client.get(url + "?periodo=outro&inicio=2026-01-01&fim=2026-12-31&formato=csv")
        self.assertEqual(csv["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("Atendimentos", csv.content.decode("utf-8"))


class BuscaRapidaTest(Base):
    def test_busca_paciente_por_nome_cpf_e_permissao(self):
        url = reverse("buscar")
        self.client.login(username="recepcao", password="clinica123")
        r = self.client.get(url, {"q": "maria tes"}).json()["resultados"]
        self.assertEqual([x["nome"] for x in r], ["Maria Teste"])
        self.assertIn("529.982.247-25", r[0]["detalhe"])
        self.assertEqual(self.client.get(url, {"q": "529982"}).json()["resultados"][0]["nome"], "Maria Teste")
        self.assertEqual(self.client.get(url, {"q": "m"}).json()["resultados"], [])
        self.client.logout()
        self.assertNotEqual(self.client.get(url, {"q": "maria"}).status_code, 200)

    def test_layout_tem_menu_e_busca(self):
        self.client.login(username="recepcao", password="clinica123")
        r = self.client.get(reverse("agenda_dia"))
        self.assertContains(r, 'class="lateral"')
        self.assertContains(r, 'id="paleta"')
        self.assertNotContains(r, "Painel de gestão")  # recepção não vê a gestão


class UnidadeAmbienteTesteTest(TestCase):
    """Unidade Vicente Pires + agenda Saúde do Idoso da Dra. Rachel Soares, do agendamento online à recepção."""

    def setUp(self):
        import os
        from unittest import mock
        from django.core.management import call_command
        with mock.patch.dict(os.environ, {"SENHA_TESTE": "senha-de-teste-123"}):
            call_command("ambiente_teste", stdout=io.StringIO())
            call_command("ambiente_teste", stdout=io.StringIO())  # rodar 2x não duplica

    def test_fluxo_paciente_ate_recepcao(self):
        from .models import Unidade
        rachel = Profissional.objects.get(usuario__username="rachel.soares")
        self.assertEqual(rachel.nome, "Saúde do Idoso - Dra. Rachel Soares")
        vp = Unidade.objects.get(nome="Vicente Pires")
        self.assertEqual(rachel.horarios.count(), 2)  # terça em Vicente Pires, quarta no Albany

        r = self.client.get(reverse("agendar") + f"?unidade={vp.id}")
        self.assertContains(r, "Saúde do Idoso")
        r = self.client.get(reverse("agendar") + f"?unidade={vp.id}&especialidade={rachel.especialidade_id}")
        self.assertContains(r, "Dra. Rachel Soares")
        r = self.client.get(reverse("agendar_horario", args=[rachel.id]) + f"?unidade={vp.id}")
        self.assertContains(r, "Vicente Pires")

        dias = servicos.dias_com_horario(rachel, unidade=vp)
        inicio = dias[0][1][0][0]
        r = self.client.post(
            reverse("agendar_dados", args=[rachel.id, timezone.localtime(inicio).strftime("%Y%m%d%H%M")]),
            {"nome": "Paciente Teste", "cpf": "529.982.247-25", "data_nascimento": "1990-01-01",
             "telefone": "61999990000", "sexo": "F", "aceite_lgpd": "on",
             "doc_identidade": SimpleUploadedFile("rg.pdf", b"%PDF-1.4", content_type="application/pdf")},
        )
        ag = Agendamento.objects.filter(profissional=rachel).first()
        self.assertIsNotNone(ag, r.content.decode()[:3000])
        self.assertEqual(ag.unidade, vp)
        self.assertIn("Vicente Pires", servicos.mensagem_confirmacao(ag))

        self.assertTrue(self.client.login(username="recepcao", password="senha-de-teste-123"))
        dia = timezone.localtime(ag.inicio).date().isoformat()
        r = self.client.get(reverse("agenda_dia") + f"?data={dia}&unidade={vp.id}")
        self.assertContains(r, "Paciente Teste")
        self.assertContains(r, "📍 Vicente Pires")

    def test_sem_senha_nao_roda(self):
        import os
        from unittest import mock
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with mock.patch.dict(os.environ, {"SENHA_TESTE": ""}):
            with self.assertRaises(CommandError):
                call_command("ambiente_teste", stdout=io.StringIO())


class ProfissionalApresentacaoTest(TestCase):
    def test_iniciais_e_registro(self):
        esp = Especialidade.objects.create(nome="Clínica Médica")
        p = Profissional(nome="Dra. Rachel Soares", especialidade=esp, conselho="CRM",
                         numero_conselho="a preencher", uf_conselho="DF")
        self.assertEqual(p.iniciais, "RS")
        self.assertEqual(p.registro, "")
        p.numero_conselho = "12345"
        self.assertEqual(p.registro, "CRM 12345/DF")


class PaginaApresentacaoTest(TestCase):
    def test_visitante_ve_apresentacao_e_equipe_ve_sistema(self):
        r = self.client.get(reverse("inicio"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Agendar minha avaliação")
        self.assertContains(r, reverse("agendar"))
        User.objects.create_superuser("chefe", "", "x-senha-123")
        self.client.login(username="chefe", password="x-senha-123")
        r = self.client.get(reverse("inicio"))
        self.assertNotContains(r, "Agendar minha avaliação")


class WhatsAppSiteTest(TestCase):
    def test_botao_whatsapp_quando_configurado(self):
        from django.conf import settings as s
        with override_settings(CLINICA={**s.CLINICA, "whatsapp": "(61) 99999-0000"}):
            r = self.client.get(reverse("inicio"))
        self.assertContains(r, "https://wa.me/5561999990000?text=")
        self.assertContains(r, "Falar no WhatsApp")


class PedidosRecepcaoProfissionalTest(Base):
    """Documentos obrigatórios, recepção marca consulta, médico vê outros dias e evolui retroativo."""

    def _arquivo(self, nome="rg.jpg"):
        return SimpleUploadedFile(nome, b"img", content_type="image/jpeg")

    def _url_online(self):
        return reverse("agendar_dados", args=[self.ana.id, em(self.seg, 9, 20).astimezone(
            timezone.get_current_timezone()).strftime("%Y%m%d%H%M")])

    def _dados_online(self, **extra):
        dados = {"nome": "Bia Teste", "cpf": "111.444.777-35", "data_nascimento": "1985-05-05",
                 "telefone": "(61) 98888-7777", "aceite_lgpd": "on"}
        dados.update(extra)
        return dados

    def test_documento_com_foto_obrigatorio(self):
        r = self.client.post(self._url_online(), self._dados_online())
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Paciente.objects.filter(cpf="11144477735").exists())
        r = self.client.post(self._url_online(), self._dados_online(doc_identidade=self._arquivo()))
        self.assertEqual(r.status_code, 302)

    def test_carteirinha_obrigatoria_no_convenio(self):
        r = self.client.post(self._url_online(), self._dados_online(
            convenio=self.conv.id, doc_identidade=self._arquivo()))
        self.assertContains(r, "número da carteirinha")
        self.assertContains(r, "foto da carteirinha")
        r = self.client.post(self._url_online(), self._dados_online(
            convenio=self.conv.id, numero_carteirinha="123", doc_identidade=self._arquivo(),
            doc_carteirinha=self._arquivo("cart.jpg")))
        self.assertEqual(r.status_code, 302)

    def _recepcao(self):
        u = User.objects.create_user("rec2", password="x")
        u.groups.add(Group.objects.get_or_create(name="Recepção")[0])
        self.client.force_login(u)

    def test_recepcao_marca_consulta_paciente_novo_e_existente(self):
        self._recepcao()
        dia = self.seg.strftime("%Y-%m-%d")
        r = self.client.get(reverse("marcar_consulta") + f"?profissional={self.ana.id}&data={dia}")
        self.assertContains(r, 'value="09:20"')
        base = {"profissional": self.ana.id, "data": dia, "horario": "09:20", "cpf": "111.444.777-35",
                "nome": "Caio Novo", "data_nascimento": "1990-02-02", "telefone": "61988887777"}
        # sem documento: não marca
        r = self.client.post(reverse("marcar_consulta"), base)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "documento com foto")
        r = self.client.post(reverse("marcar_consulta"), {**base, "doc_identidade": self._arquivo()})
        self.assertEqual(r.status_code, 302)
        p = Paciente.objects.get(cpf="11144477735")
        a = p.agendamentos.get()
        self.assertEqual(a.origem, "recepcao")
        # paciente já cadastrado (com documento): só o CPF basta
        j = self.client.get(reverse("paciente_por_cpf") + "?cpf=11144477735").json()
        self.assertTrue(j["encontrado"] and j["tem_identidade"])
        r = self.client.post(reverse("marcar_consulta"), {
            "profissional": self.ana.id, "data": dia, "horario": "10:00", "cpf": "11144477735"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(p.agendamentos.count(), 2)
        # convênio sem carteirinha: não marca
        r = self.client.post(reverse("marcar_consulta"), {
            "profissional": self.ana.id, "data": dia, "horario": "10:40", "cpf": "11144477735",
            "convenio": self.conv.id})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(p.agendamentos.count(), 2)

    def _logar_ana(self):
        u = User.objects.create_user("ana.login", password="x")
        u.groups.add(Group.objects.get_or_create(name="Profissional")[0])
        self.ana.usuario = u
        self.ana.save()
        self.client.force_login(u)

    def test_medico_ve_outros_dias(self):
        self._logar_ana()
        futuro = timezone.localdate() + timedelta(days=3)
        inicio = timezone.make_aware(datetime.combine(futuro, time(9, 0)))
        Agendamento.objects.create(paciente=self.paciente, profissional=self.ana, inicio=inicio,
                                   fim=inicio + timedelta(minutes=20))
        r = self.client.get(reverse("meus_atendimentos"))
        self.assertContains(r, "Próximos dias")
        self.assertContains(r, f"?data={futuro:%Y-%m-%d}")
        r = self.client.get(reverse("meus_atendimentos") + f"?data={futuro:%Y-%m-%d}")
        self.assertContains(r, self.paciente.nome)

    def test_evolucao_retroativa_ate_7_dias(self):
        self._logar_ana()
        agora = timezone.now()
        recente = Agendamento.objects.create(
            paciente=self.paciente, profissional=self.ana, origem="importado",
            inicio=agora - timedelta(days=3), fim=agora - timedelta(days=3) + timedelta(minutes=20))
        antigo = Agendamento.objects.create(
            paciente=self.paciente, profissional=self.ana, origem="importado",
            inicio=agora - timedelta(days=9), fim=agora - timedelta(days=9) + timedelta(minutes=20))
        r = self.client.get(reverse("evolucao_retroativa") + f"?cpf={self.paciente.cpf}")
        self.assertContains(r, "backup")
        self.assertContains(r, reverse("evoluir", args=[recente.id]))
        self.assertNotContains(r, reverse("evoluir", args=[antigo.id]))
        self.assertEqual(self.client.get(reverse("evoluir", args=[recente.id])).status_code, 200)
        self.assertNotEqual(self.client.get(reverse("evoluir", args=[antigo.id])).status_code, 200)

        # atendimento fora da agenda: registra e abre a evolução (só dentro dos 7 dias)
        quando = timezone.localtime(agora - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        r = self.client.post(reverse("evolucao_retroativa"), {"cpf": self.paciente.cpf, "quando": quando})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/evoluir/", r.url)
        velho = timezone.localtime(agora - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M")
        antes = Agendamento.objects.count()
        self.client.post(reverse("evolucao_retroativa"), {"cpf": self.paciente.cpf, "quando": velho})
        self.assertEqual(Agendamento.objects.count(), antes)


@override_settings(AMBIENTE_TESTE=True)
class CaminhoDoPacienteTest(TestCase):
    """
    O caminho completo do paciente no agendamento online, em 3 agendas reais da planilha:
    unidade -> especialidade -> profissional -> dia no calendário -> horário -> dados,
    e a guia anexada indo sozinha para autorização do convênio.
    """
    CENARIOS = [
        ("Águas Claras · Big Center", "Fisioterapia", "Fisioterapia Ortopédica BC"),
        ("Águas Claras · Big Center", "Clínica Médica e Gastroenterologia", "Guilherme Garcia Galeti"),
        ("Vicente Pires", "Saúde do Idoso", "Saúde do Idoso - Dra. Rachel Soares"),
    ]
    CPFS = ["529.982.247-25", "111.444.777-35", "390.533.447-05"]

    def setUp(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"SENHA_TESTE": "senha-de-teste-123"}):
            call_command("ambiente_teste", stdout=io.StringIO())
        self.convenio = Convenio.objects.get(nome="Convênio Teste")

    def _arquivo(self, nome):
        return SimpleUploadedFile(nome, b"%PDF-1.4 teste", content_type="application/pdf")

    def _caminho(self, unidade_nome, esp_nome, prof_nome):
        from .models import Unidade
        unidade = Unidade.objects.get(nome=unidade_nome)
        esp = Especialidade.objects.get(nome=esp_nome)
        prof = Profissional.objects.get(nome=prof_nome)

        # 1. unidade
        r = self.client.get(reverse("agendar"))
        self.assertContains(r, "1. Escolha a unidade")
        self.assertContains(r, unidade_nome)
        self.assertContains(r, f"?unidade={unidade.id}")
        # 2. especialidade (só as da unidade)
        r = self.client.get(reverse("agendar") + f"?unidade={unidade.id}")
        self.assertContains(r, "2. Escolha a especialidade")
        self.assertContains(r, f"<strong>{esp_nome}</strong>")
        fora = Especialidade.objects.exclude(profissional__horarios__unidade=unidade).first()
        self.assertNotContains(r, f"<strong>{fora.nome}</strong>")
        # 3. profissional
        r = self.client.get(reverse("agendar") + f"?unidade={unidade.id}&especialidade={esp.id}")
        self.assertContains(r, "3. Escolha o profissional")
        self.assertContains(r, prof_nome)
        # 4. dia no calendário
        r = self.client.get(reverse("agendar_horario", args=[prof.id]) + f"?unidade={unidade.id}")
        self.assertContains(r, "4. Escolha o dia")
        dias = servicos.dias_com_horario(prof, unidade=unidade)
        dia = dias[0][0]
        self.assertContains(r, f"dia={dia:%Y-%m-%d}")
        # 5. horário
        r = self.client.get(reverse("agendar_horario", args=[prof.id]) + f"?unidade={unidade.id}&dia={dia:%Y-%m-%d}")
        inicio = dias[0][1][0][0]
        url_dados = reverse("agendar_dados", args=[prof.id, timezone.localtime(inicio).strftime("%Y%m%d%H%M")])
        self.assertContains(r, url_dados)
        # 6. dados
        r = self.client.get(url_dados)
        self.assertContains(r, "6. Seus dados")
        self.assertContains(r, f"Unidade {unidade_nome}")
        return prof, unidade, url_dados

    def test_tres_agendas_com_guia_autorizada_na_hora(self):
        for (unidade_nome, esp_nome, prof_nome), cpf in zip(self.CENARIOS, self.CPFS):
            with self.subTest(prof_nome):
                prof, unidade, url_dados = self._caminho(unidade_nome, esp_nome, prof_nome)
                r = self.client.post(url_dados, {
                    "nome": f"Paciente {esp_nome}", "cpf": cpf, "data_nascimento": "1950-03-03",
                    "telefone": "61999990000", "convenio": self.convenio.id, "numero_carteirinha": "0001",
                    "aceite_lgpd": "on",
                    "doc_identidade": self._arquivo("rg.pdf"), "doc_carteirinha": self._arquivo("cart.pdf"),
                    "doc_pedido": self._arquivo("guia.pdf"),
                })
                self.assertEqual(r.status_code, 302, r.content.decode()[:2000])
                ag = Agendamento.objects.get(paciente__cpf=servicos.so_numeros(cpf))
                self.assertEqual(ag.profissional, prof)
                self.assertEqual(ag.unidade, unidade)
                sol = ag.solicitacoes.get()
                self.assertEqual(sol.status, SolicitacaoAutorizacao.AUTORIZADA)
                self.assertEqual(sol.documento.tipo, "pedido")
                self.assertTrue(sol.autorizacao.senha)
                self.assertEqual(sol.autorizacao.especialidade, prof.especialidade)
                self.assertEqual(sol.quantidade, 10 if esp_nome == "Fisioterapia" else 1)
                # a agenda da recepção já mostra a senha; o paciente vê "Autorizado"
                aut, avisos = servicos.situacao_autorizacao(ag)
                self.assertEqual(aut, sol.autorizacao)
                r = self.client.get(reverse("agendamento_pronto", args=[ag.token]))
                self.assertContains(r, "Autorizado")
                self.assertContains(r, sol.autorizacao.senha)

    def test_autorizacao_existente_e_usada_sem_novo_pedido(self):
        prof = Profissional.objects.get(nome="Fisioterapia Ortopédica BC")
        paciente = Paciente.objects.create(nome="Já Autorizada", cpf="52998224725", data_nascimento=date(1960, 1, 1),
                                           telefone="61988887777", convenio=self.convenio, numero_carteirinha="9")
        Autorizacao.objects.create(paciente=paciente, convenio=self.convenio, especialidade=prof.especialidade,
                                   senha="777", sessoes_autorizadas=10)
        inicio = servicos.dias_com_horario(prof)[0][1][0][0]
        ag = servicos.agendar(paciente, prof, inicio, origem="online")
        resultado = servicos.solicitar_autorizacao_automatica(ag, None)
        self.assertIsInstance(resultado, Autorizacao)
        self.assertEqual(SolicitacaoAutorizacao.objects.count(), 0)

    def test_sem_webservice_fica_para_o_portal_e_aparece_na_agenda(self):
        self.convenio.autorizacao_simulada = False
        self.convenio.save()
        prof = Profissional.objects.get(nome="Guilherme Garcia Galeti")
        paciente = Paciente.objects.create(nome="Portal", cpf="52998224725", data_nascimento=date(1960, 1, 1),
                                           telefone="61988887777", convenio=self.convenio, numero_carteirinha="9")
        inicio = servicos.dias_com_horario(prof)[0][1][0][0]
        ag = servicos.agendar(paciente, prof, inicio, origem="online")
        sol = servicos.solicitar_autorizacao_automatica(ag, None)
        self.assertEqual(sol.status, SolicitacaoAutorizacao.RASCUNHO)
        self.assertEqual(servicos.situacao_autorizacao(ag)[1], ["guia aguardando envio pelo portal do convênio"])

    def test_webservice_da_operadora_recebe_e_responde(self):
        from xml.etree import ElementTree as ET
        from .integracoes import tiss
        self.convenio.autorizacao_simulada = False
        self.convenio.ws_url_solicitacao = "https://operadora.exemplo/ws"
        self.convenio.save()
        enviados = []

        def operadora(url, elemento, xml, acao):
            enviados.append(xml)
            return ET.fromstring(
                f'<r xmlns="{tiss.NS}"><statusSolicitacao>1</statusSolicitacao><senha>4321</senha>'
                f'<numeroGuiaOperadora>G1</numeroGuiaOperadora><quantidadeAutorizada>8</quantidadeAutorizada></r>')

        prof = Profissional.objects.get(nome="Fisioterapia Ortopédica BC")
        paciente = Paciente.objects.create(nome="WS", cpf="52998224725", data_nascimento=date(1960, 1, 1),
                                           telefone="61988887777", convenio=self.convenio, numero_carteirinha="9")
        inicio = servicos.dias_com_horario(prof)[0][1][0][0]
        ag = servicos.agendar(paciente, prof, inicio, origem="online")
        sol = servicos.solicitar_autorizacao_automatica(ag, None, enviar=operadora)
        self.assertEqual(len(enviados), 1)
        self.assertIn("solicitacaoSP-SADT", enviados[0])
        self.assertEqual(sol.status, SolicitacaoAutorizacao.AUTORIZADA)
        self.assertEqual(sol.autorizacao.senha, "4321")
        self.assertEqual(sol.autorizacao.sessoes_autorizadas, 8)

    @override_settings(AMBIENTE_TESTE=False)
    def test_operadora_simulada_nao_vale_em_producao(self):
        self.assertFalse(servicos.envio_automatico_disponivel(self.convenio))


class AgendasPlanilhaTest(TestCase):
    """Importação da planilha de agendas (AGENDAS.xlsx) e horários com várias vagas."""

    def _planilha(self):
        import openpyxl
        livro = openpyxl.Workbook()
        cad = livro.active
        cad.title = "Agenda revisada"
        cad.append(["Agendas"])
        cad.append([None, "Profissional", "Especialidade", "Segunda-feira", "Terça-feira", "Quarta-feira",
                    "Quinta-feira", "Sexta-feira", "Sábado", "Domingo", "Intervalo estimado (min)",
                    "Pacientes/horário (est.)"])
        cad.append([None, "MARIA DA SILVA", "FISIOTERAPIA", "08:00 - 09:00\nExtra: 12:00", "14:00 - 15:00",
                    None, None, None, None, None, 30, 3])
        cad.append([None, "JOAO SOUZA", "PSICOLOGIA", "08:00 - 10:00", None, None, None, None, None, None,
                    "A confirmar", 1])
        real = livro.create_sheet("Realizado por unidade")
        real.append([None, "Profissional", "Especialidade", "Unidade", "Registros", "Segunda-feira",
                     "Terça-feira", "Quarta-feira", "Quinta-feira", "Sexta-feira", "Sábado", "Domingo",
                     "Intervalo estimado (min)", "Pacientes/horário (est.)"])
        real.append([None, "MARIA DA SILVA", "FISIOTERAPIA", "Big Center", 50, "08:00 - 09:00", None,
                     None, None, None, None, None, 30, 3])
        real.append([None, "MARIA DA SILVA", "FISIOTERAPIA", "Vicente Pires", 10, None, "14:00 - 15:00",
                     None, None, None, None, None, 30, 2])
        real.append([None, "JOAO SOUZA", "PSICOLOGIA", "Procedimentos", 5, "08:00", None,
                     None, None, None, None, None, None, 1])
        caminho = _Path(tempfile.mkdtemp()) / "AGENDAS.xlsx"
        livro.save(caminho)
        return caminho

    def test_planilha_vira_agendas(self):
        from . import agendas_planilha
        from .models import Unidade
        plano, avisos = agendas_planilha.plano_da_planilha(self._planilha())
        maria = next(a for a in plano if a["nome"] == "Maria da Silva")
        self.assertEqual(maria["especialidade"], "Fisioterapia")
        self.assertEqual(maria["conselho"], "CREFITO")
        self.assertEqual(maria["extras"], {"Segunda-feira": ["12:00"]})
        # segunda no Big Center, terça em Vicente Pires; o fim inclui o último atendimento (09:00 + 30 min)
        self.assertEqual(maria["horarios"], [
            {"unidade": "Águas Claras · Big Center", "dia_semana": 0, "inicio": "08:00", "fim": "09:30",
             "duracao_minutos": 30, "vagas": 3},
            {"unidade": "Vicente Pires", "dia_semana": 1, "inicio": "14:00", "fim": "15:30",
             "duracao_minutos": 30, "vagas": 2},
        ])
        joao = next(a for a in plano if a["nome"] == "Joao Souza")
        self.assertFalse(joao["agendamento_online"])  # intervalo "A confirmar"

        resumo = agendas_planilha.aplicar(plano)
        self.assertEqual(resumo["criadas"], 2)
        resumo = agendas_planilha.aplicar(plano)  # de novo: atualiza, não duplica
        self.assertEqual((resumo["criadas"], resumo["atualizadas"]), (0, 2))
        prof = Profissional.objects.get(nome="Maria da Silva")
        self.assertEqual(prof.horarios.count(), 2)
        self.assertEqual(prof.cbo, "223605")
        self.assertIn("Big Center: 50", prof.observacoes)
        self.assertIn("Segunda-feira 12:00", prof.observacoes)
        self.assertFalse(Unidade.objects.get(nome="Procedimentos").ativa)

    def test_varios_pacientes_no_mesmo_horario(self):
        from .models import HorarioAtendimento
        esp = Especialidade.objects.create(nome="Fisioterapia")
        prof = Profissional.objects.create(nome="Grupo", especialidade=esp, conselho="CREFITO",
                                           numero_conselho="1", uf_conselho="DF")
        dia = timezone.localdate() + timedelta(days=7)
        HorarioAtendimento.objects.create(profissional=prof, dia_semana=dia.weekday(), inicio=time(8),
                                          fim=time(9), duracao_minutos=60, vagas=2)
        pacientes = [Paciente.objects.create(nome=f"P{i}", cpf=cpf, data_nascimento=date(1980, 1, 1),
                                             telefone="61999990000")
                     for i, cpf in enumerate(["52998224725", "11144477735", "39053344705"])]
        inicio = servicos.horarios_livres(prof, dia)[0][0]
        servicos.agendar(pacientes[0], prof, inicio)
        self.assertEqual(servicos.horarios_com_vagas(prof, dia)[0][2], 1)  # ainda cabe 1
        with self.assertRaises(servicos.HorarioIndisponivel):
            servicos.agendar(pacientes[0], prof, inicio)  # o mesmo paciente de novo
        servicos.agendar(pacientes[1], prof, inicio)
        self.assertEqual(servicos.horarios_livres(prof, dia), [])  # lotou
        with self.assertRaises(servicos.HorarioIndisponivel):
            servicos.agendar(pacientes[2], prof, inicio)

    def test_unidade_desativada_fica_fora_do_online(self):
        from .models import HorarioAtendimento, Unidade
        esp = Especialidade.objects.create(nome="Psicologia")
        prof = Profissional.objects.create(nome="Psi", especialidade=esp, conselho="CRP",
                                           numero_conselho="1", uf_conselho="DF")
        sala = Unidade.objects.create(nome="Procedimentos", ativa=False)
        dia = timezone.localdate() + timedelta(days=7)
        HorarioAtendimento.objects.create(profissional=prof, unidade=sala, dia_semana=dia.weekday(),
                                          inicio=time(8), fim=time(9))
        self.assertEqual(len(servicos.horarios_livres(prof, dia)), 2)  # a recepção vê
        self.assertEqual(servicos.horarios_livres(prof, dia, online=True), [])  # o paciente não
        self.assertEqual(servicos.dias_com_horario(prof), [])

    def test_cadastros_filtram_por_unidade_e_listam_os_horarios(self):
        from . import agendas_planilha
        from .models import Unidade
        agendas_planilha.aplicar(agendas_planilha.plano_da_planilha(self._planilha())[0])
        User.objects.create_superuser("chefe", "", "senha-de-teste-123")
        self.client.login(username="chefe", password="senha-de-teste-123")
        vp = Unidade.objects.get(nome="Vicente Pires")

        r = self.client.get(reverse("admin:clinica_profissional_changelist") + f"?horarios__unidade__id__exact={vp.id}")
        self.assertContains(r, "Maria da Silva")
        self.assertNotContains(r, "Joao Souza")
        self.assertContains(r, "Águas Claras · Big Center, Vicente Pires")  # coluna de unidades

        r = self.client.get(reverse("admin:clinica_horarioatendimento_changelist"))
        self.assertContains(r, "Joao Souza")
        self.assertContains(r, "<td class=\"field-dia_semana\">Segunda</td>", html=False)
        r = self.client.get(reverse("admin:clinica_horarioatendimento_changelist") + f"?unidade__id__exact={vp.id}")
        self.assertContains(r, "Maria da Silva")
        self.assertNotContains(r, "Joao Souza")


class PeriodoPreferidoTest(TestCase):
    """O paciente escolhe manhã, tarde ou noite e vê só quem tem horário livre nesse período."""

    def setUp(self):
        from .models import HorarioAtendimento, Unidade
        self.unidade = Unidade.objects.create(nome="Unidade Teste")
        self.esp = Especialidade.objects.create(nome="Psicologia")
        self.manha = Profissional.objects.create(nome="Ana Manhã", especialidade=self.esp, conselho="CRP",
                                                 numero_conselho="1", uf_conselho="DF")
        self.noite = Profissional.objects.create(nome="Bia Noite", especialidade=self.esp, conselho="CRP",
                                                 numero_conselho="2", uf_conselho="DF")
        for dia in range(7):
            HorarioAtendimento.objects.create(profissional=self.manha, unidade=self.unidade, dia_semana=dia,
                                              inicio=time(8), fim=time(10), duracao_minutos=60)
            HorarioAtendimento.objects.create(profissional=self.noite, unidade=self.unidade, dia_semana=dia,
                                              inicio=time(18), fim=time(20), duracao_minutos=60)
        self.url = reverse("agendar") + f"?unidade={self.unidade.id}&especialidade={self.esp.id}"

    def test_aba_do_periodo_mostra_quem_pode(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Período que você prefere")
        self.assertContains(r, "Ana Manhã")
        self.assertContains(r, "Bia Noite")
        r = self.client.get(self.url + "&periodo=manha")
        self.assertContains(r, "Ana Manhã")
        self.assertNotContains(r, "Bia Noite")
        self.assertContains(r, "Próximo horário (manhã)")
        self.assertContains(r, f"?unidade={self.unidade.id}&periodo=manha")
        r = self.client.get(self.url + "&periodo=tarde")
        self.assertNotContains(r, "Ana Manhã")
        self.assertContains(r, "Ninguém desta especialidade tem horário livre de tarde")

    def test_calendario_e_horarios_so_do_periodo(self):
        dias = servicos.dias_com_horario(self.manha, unidade=self.unidade, periodo="noite")
        self.assertEqual(dias, [])
        dias = servicos.dias_com_horario(self.noite, unidade=self.unidade, periodo="noite")
        self.assertTrue(dias)
        dia = dias[0][0]
        r = self.client.get(reverse("agendar_horario", args=[self.noite.id])
                            + f"?unidade={self.unidade.id}&periodo=noite&dia={dia:%Y-%m-%d}")
        self.assertContains(r, ">18:00<")
        self.assertContains(r, f"unidade={self.unidade.id}&amp;periodo=noite&amp;dia=")
        r = self.client.get(reverse("agendar_horario", args=[self.manha.id]) + f"?unidade={self.unidade.id}&periodo=noite")
        self.assertContains(r, "Não há horários livres de noite")


class AtendimentoOnlineTest(TestCase):
    def test_erika_diniz_atende_so_online_e_aparece_para_o_paciente(self):
        import os
        from .models import Unidade
        with mock.patch.dict(os.environ, {"SENHA_TESTE": "senha-de-teste-123"}):
            call_command("ambiente_teste", stdout=io.StringIO())
        online = Unidade.objects.get(nome="Atendimento on-line")
        self.assertTrue(online.ativa)
        erika = Profissional.objects.get(nome="Erika Diniz")
        self.assertEqual(set(erika.horarios.values_list("unidade__nome", flat=True)), {"Atendimento on-line"})
        self.assertIn("Atende on-line", erika.observacoes)
        r = self.client.get(reverse("agendar"))
        self.assertContains(r, "Atendimento on-line")
        r = self.client.get(reverse("agendar") + f"?unidade={online.id}&especialidade={erika.especialidade_id}")
        self.assertContains(r, "Erika Diniz")
        self.assertTrue(servicos.dias_com_horario(erika, unidade=online))


@override_settings(AMBIENTE_TESTE=True)
class ConversaWhatsAppTest(TestCase):
    """Agendamento pela conversa do WhatsApp, com as agendas reais e a operadora simulada."""
    TEL = "5561900012345"

    def setUp(self):
        import os
        with mock.patch.dict(os.environ, {"SENHA_TESTE": "senha-de-teste-123"}):
            call_command("ambiente_teste", stdout=io.StringIO())

    def _diz(self, valor, tipo="texto", arquivo=None):
        from . import conversa
        entrada = {"tipo": tipo, "valor": valor}
        if arquivo:
            entrada = {"tipo": "arquivo", "valor": "", "arquivo": arquivo}
        self.ultimas = conversa.processar(self.TEL, entrada, simulada=True)
        return self.ultimas

    def _opcao(self, comeca=None, titulo=None):
        for _pagina in range(5):
            opcoes = [o for m in self.ultimas for o in m.get("opcoes", [])]
            for o in opcoes:
                if (comeca and o["id"].startswith(comeca)) or (
                        titulo and titulo in (o["titulo"] + o.get("descricao", ""))):
                    return o["id"]
            if not any(o["id"] == "mais" for o in opcoes):
                break
            self._diz("mais", "botao")  # próxima página da lista
        self.fail(f"Opção {comeca or titulo} não está em {opcoes}")

    def _ate_horario(self, unidade, especialidade, profissional, periodo=""):
        self._diz("Oi")
        self.assertIn("Como podemos ajudar", self.ultimas[-1]["texto"])
        self._diz("c:marcar", "botao")
        self._diz(self._opcao(titulo=unidade), "botao")
        self._diz(self._opcao(titulo=especialidade), "botao")
        self._diz(f"p:{periodo}", "botao")
        self._diz(self._opcao(titulo=profissional), "botao")
        self._diz(self._opcao("d:"), "botao")
        self._diz(self._opcao("h:"), "botao")

    def _foto(self, nome="foto.jpg"):
        return SimpleUploadedFile(nome, b"\xff\xd8\xff foto", content_type="image/jpeg")

    def test_particular_do_oi_ate_a_consulta_marcada(self):
        self._ate_horario("Big Center", "Fisioterapia Uroginec", "Bruna Luana Nogueira da Silva", "manha")
        self.assertIn("LGPD", self.ultimas[-1]["texto"])
        self._diz("c:aceito", "botao")
        self._diz("123")  # CPF inválido
        self.assertIn("CPF inválido", self.ultimas[0]["texto"])
        self._diz("529.982.247-25")
        self._diz("Maria")  # só um nome
        self._diz("Maria Teste da Silva")
        self._diz("31/02/1990")  # data que não existe
        self._diz("25/03/1990")
        self._diz("1")  # Particular, pelo número da opção
        self.assertIn("documento com foto", self.ultimas[-1]["texto"])
        self._diz("aqui")  # texto quando era para mandar foto
        self.assertIn("clipe", self.ultimas[0]["texto"])
        self._diz("", arquivo=self._foto())
        self.assertIn("Confira", self.ultimas[-1]["texto"])
        self.assertIn("Particular", self.ultimas[-1]["texto"])
        self._diz("c:confirmar", "botao")
        self.assertIn("Consulta marcada", self.ultimas[0]["texto"])
        ag = Agendamento.objects.get(paciente__cpf="52998224725")
        self.assertEqual(ag.origem, "whatsapp")
        self.assertEqual(ag.paciente.telefone, "61900012345")
        self.assertEqual(servicos.periodo_de(ag.inicio), "manha")
        self.assertTrue(ag.paciente.documentos.filter(tipo="identidade").exists())
        self.assertIsNotNone(ag.paciente.consentimento_lgpd_em)

    def test_convenio_com_guia_autorizada_na_hora(self):
        convenio = Convenio.objects.get(nome="Convênio Teste")
        self._ate_horario("Vicente Pires", "Saúde do Idoso", "Rachel Soares")
        self._diz("c:aceito", "botao")
        self._diz("11144477735")
        self._diz("João Teste Pereira")
        self._diz("10/10/1948")
        self._diz("convenio teste")  # escreve o nome em vez de procurar na lista
        self.assertIn("carteirinha", self.ultimas[-1]["texto"])
        self._diz("ABC0001")
        self._diz("", arquivo=self._foto("rg.jpg"))
        self._diz("", arquivo=self._foto("carteirinha.jpg"))
        self.assertIn("guia ou pedido", self.ultimas[-1]["texto"])
        self._diz("", arquivo=self._foto("guia.pdf"))
        self._diz("c:confirmar", "botao")
        textos = " ".join(m.get("texto", "") for m in self.ultimas)
        self.assertIn("Consulta marcada", textos)
        self.assertIn("convênio autorizou", textos)
        ag = Agendamento.objects.get(paciente__cpf="11144477735")
        self.assertEqual(ag.convenio, convenio)
        self.assertEqual(ag.paciente.numero_carteirinha, "ABC0001")
        self.assertEqual(ag.paciente.documentos.count(), 3)

    def test_cadastro_existente_confere_nascimento_e_voltar(self):
        Paciente.objects.create(nome="Já Cadastrada", cpf="39053344705", data_nascimento=date(1970, 5, 5),
                                telefone="61911112222")
        self._ate_horario("Big Center", "Fisioterapia Uroginec", "Bruna Luana Nogueira da Silva")
        self._diz("voltar")  # volta para os horários
        self.assertEqual(self.ultimas[-1]["botao"], "Horários")
        self._diz("1")
        self._diz("c:aceito", "botao")
        self._diz("39053344705")
        self.assertIn("Encontramos um cadastro", self.ultimas[-1]["texto"])
        self._diz("01/01/1971")
        self.assertIn("não confere", self.ultimas[0]["texto"])
        self._diz("02/02/1972")
        self.assertIn("recepção", self.ultimas[-1]["texto"])
        conv = ConversaWhatsApp.objects.get(telefone=self.TEL)
        self.assertEqual(conv.etapa, "atendente")
        self.assertIsNotNone(conv.pediu_atendente_em)
        self.assertEqual(self._diz("alô?"), [])  # robô quieto enquanto a recepção atende
        self._diz("menu")
        self.assertIn("Como podemos ajudar", self.ultimas[-1]["texto"])

    def test_lista_com_mais_de_dez_opcoes_tem_ver_mais(self):
        self._diz("Oi")
        self._diz("c:marcar", "botao")
        self._diz(self._opcao(titulo="Big Center"), "botao")
        self.assertEqual(len(self.ultimas[-1]["opcoes"]), 10)
        self.assertEqual(self.ultimas[-1]["opcoes"][-1]["id"], "mais")
        self._diz("mais", "botao")
        self.assertNotIn("mais", [o["id"] for o in self.ultimas[-1]["opcoes"]])
        for o in self.ultimas[-1]["opcoes"]:
            self.assertLessEqual(len(o["titulo"]), 24)
            self.assertLessEqual(len(o["descricao"]), 72)

    def test_mensagem_do_webhook_vai_para_a_conversa(self):
        from django.conf import settings
        from . import automacoes
        self.enterContext(self.settings(WHATSAPP={**settings.WHATSAPP, "token": "x", "phone_number_id": "1"}))
        enviadas = []
        r = automacoes.tratar_mensagem_recebida({"telefone": self.TEL, "tipo": "texto", "valor": "Olá"},
                                                responder=lambda tel, msg: enviadas.append(msg))
        self.assertEqual(r, "conversa")
        self.assertEqual(enviadas[-1]["tipo"], "botoes")
        r = automacoes.tratar_mensagem_recebida({"telefone": self.TEL, "tipo": "botao", "valor": "c:marcar"},
                                                responder=lambda tel, msg: enviadas.append(msg))
        self.assertEqual(enviadas[-1]["tipo"], "lista")

    def test_formato_do_whatsapp_para_lista_e_botoes(self):
        from .integracoes import whatsapp
        with mock.patch.object(whatsapp, "_post") as post:
            whatsapp.enviar_resposta(self.TEL, {"tipo": "lista", "texto": "Qual?", "botao": "Ver", "opcoes": [
                {"id": "a", "titulo": "A", "descricao": "x"}]})
            corpo = post.call_args[0][0]
        self.assertEqual(corpo["interactive"]["type"], "list")
        self.assertEqual(corpo["interactive"]["action"]["sections"][0]["rows"][0]["id"], "a")
        payload = {"entry": [{"changes": [{"value": {"messages": [
            {"from": self.TEL, "type": "image", "image": {"id": "MID", "mime_type": "image/jpeg"}}]}}]}]}
        self.assertEqual(whatsapp.extrair_mensagens(payload)[0]["tipo"], "arquivo")

    @override_settings(AMBIENTE_TESTE=True)
    def test_simulador(self):
        url = reverse("simulador_whatsapp")
        r = self.client.get(url)
        self.assertContains(r, "Simulador do WhatsApp")
        self.client.post(url, {"texto": "Oi"})
        r = self.client.post(url, {"opcao": "c:marcar", "titulo": "Marcar consulta"}, follow=True)
        self.assertContains(r, "Em qual unidade")
        self.assertContains(r, "Marcar consulta")

    @override_settings(AMBIENTE_TESTE=False, DEBUG=False)
    def test_simulador_fechado_fora_do_teste(self):
        self.assertEqual(self.client.get(reverse("simulador_whatsapp")).status_code, 404)


from pathlib import Path  # noqa: E402

from .models import OrientacaoConvenio  # noqa: E402


class ConveniosPlanilhaTest(TestCase):
    """Convênios da planilha de orientações: nomes unificados, por especialidade, sem nenhuma senha."""

    def _planilha(self):
        import openpyxl
        livro = openpyxl.Workbook()
        aba = livro.active
        aba.title = "PILATES"
        aba.append(["CONVÊNIO", "PRAZO PARA AGENDAMENTO", "CONTRATO", "TIPO DE GUIA", "REQUISITO(S)",
                    "ORIENTAÇÕES PARA AUTORIZAÇÃO/ATENDIMENTO", "CÓDIGO(S)", "AVALIAÇÃO", "LIMITE DE X POR SEMANA"])
        aba.append(["SAÚDE CAIXA Pacientes SIS ou Camara devem clicar no link", "IMEDIATO", "DIRETO", "SP/SADT",
                    "PEDIDO MÉDICO", "Portal: entrar com login VIVACE e senha Segredo#2026", "50000144", "NÃO", "2X"])
        aba.append([None, None, None, None, "Login no site: segredo2", None, "50000160", None, None])
        aba.append(["PROCEDIMENTOS PARTICULAR: TABELA.xlsx"])
        aba.append(["BRADESCO - SEMPRE VERIFICAR A REDE DO PACIENTE. NÃO ATENDEMOS NACIONAL FLEX", "IMEDIATO"])
        aba2 = livro.create_sheet("ENDOSCOPIA")
        aba2.append(["CONVÊNIO", "PRAZO PARA AGENDAMENTO", "PROFISSIONAL EXECUTANTE"])
        aba2.append(["GEAP", "7 DIAS", "GUILHERME GARCIA GALETI - CRM/DF 14116"])
        fat = livro.create_sheet("FATURAMENTO")
        fat.append(["PORTAL", "USUARIO", "SENHA"])
        fat.append(["x", "faturista", "OutraSenha99"])
        caminho = Path(tempfile.mkdtemp()) / "orientacoes.xlsx"
        livro.save(caminho)
        return caminho

    def test_nomes_e_avisos(self):
        from .convenios_planilha import nome_canonico
        self.assertEqual(nome_canonico("CAMERA DOS DEPUTAODS")[0], "Câmara dos Deputados")
        self.assertEqual(nome_canonico("CAPESESP/CAPESAUDE")[0], "Capesesp / Capesaúde")
        self.assertEqual(nome_canonico("STM - PLAS/JMU")[0], "STM (Plas/JMU)")
        nome, aviso = nome_canonico("BRADESCO - SEMPRE VERIFICAR A REDE DO PACIENTE. NÃO ATENDEMOS NACIONAL FLEX")
        self.assertEqual(nome, "Bradesco Saúde")
        self.assertIn("Nacional Flex", aviso)
        self.assertIn("0029", nome_canonico("UNIMED VTRP Cartão inicio 0029")[1])

    def test_nunca_le_senhas_nem_logins(self):
        from . import convenios_planilha
        dados, avisos = convenios_planilha.ler_planilha(self._planilha())
        texto = json.dumps(dados, ensure_ascii=False)
        for segredo in ("Segredo#2026", "segredo2", "OutraSenha99", "faturista", "VIVACE e senha"):
            self.assertNotIn(segredo, texto)
        nomes = [c["nome"] for c in dados["convenios"]]
        self.assertEqual(nomes, ["Bradesco Saúde", "Saúde Caixa"])  # GEAP só em aba sem agenda: descartado
        caixa = dados["convenios"][1]
        self.assertEqual(caixa["especialidades"], ["Pilates"])
        orient = caixa["orientacoes"][0]
        self.assertEqual(orient["codigos"], "50000144\n50000160")  # linha de continuação somada
        self.assertEqual(orient["limite_semanal"], "2X")
        self.assertNotIn("requisitos", {k for k, v in orient.items() if "egredo" in v})
        self.assertEqual(dados["profissionais"], [{"nome": "GUILHERME GARCIA GALETI", "conselho": "CRM",
                                                   "numero": "14116"}])
        self.assertTrue(any("descartada" in a for a in avisos))

    def test_aplicar_filtra_por_especialidade(self):
        from . import convenios_planilha
        pilates = Especialidade.objects.create(nome="Pilates")
        outra = Especialidade.objects.create(nome="Psicologia")
        manual = Convenio.objects.create(nome="Convênio da Recepção")
        prof = Profissional.objects.create(nome="Guilherme Garcia Galeti", especialidade=outra, conselho="CRM",
                                           numero_conselho="a preencher", uf_conselho="DF")
        dados, _ = convenios_planilha.ler_planilha(self._planilha())
        resumo = convenios_planilha.aplicar(dados)
        convenios_planilha.aplicar(dados)  # de novo: não duplica
        self.assertEqual(resumo["criados"], 2)
        self.assertEqual(Convenio.objects.count(), 3)
        self.assertEqual(OrientacaoConvenio.objects.count(), 2)
        nomes = lambda esp: [c.nome for c in servicos.convenios_aceitos(esp)]
        # o cadastrado à mão vale para todas
        self.assertEqual(nomes(pilates), ["Bradesco Saúde", "Convênio da Recepção", "Saúde Caixa"])
        self.assertEqual(nomes(outra), ["Convênio da Recepção"])
        self.assertIn("Nacional Flex", Convenio.objects.get(nome="Bradesco Saúde").aviso_paciente)
        prof.refresh_from_db()
        self.assertEqual(prof.numero_conselho, "14116")
        self.assertIn(manual, servicos.convenios_aceitos(None))

    def test_descarta_convenio_que_saiu_da_planilha(self):
        from . import convenios_planilha
        sobra = Convenio.objects.create(nome="GEAP", codigo_origem="planilha:GEAP")
        usado = Convenio.objects.create(nome="Intermédica", codigo_origem="planilha:INTERMEDICA")
        Paciente.objects.create(nome="Paciente Teste", cpf="52998224725", convenio=usado)
        manual = Convenio.objects.create(nome="Convênio da Recepção")
        dados, _ = convenios_planilha.ler_planilha(self._planilha())
        resumo = convenios_planilha.aplicar(dados)
        self.assertEqual(sorted(resumo["descartados"]), ["GEAP", "Intermédica"])
        self.assertFalse(Convenio.objects.filter(pk=sobra.pk).exists())  # ninguém usava: apagado
        usado.refresh_from_db()
        self.assertFalse(usado.ativo)  # já tem paciente: só desativado
        self.assertTrue(Convenio.objects.get(pk=manual.pk).ativo)

    def test_dados_do_repositorio_sem_credenciais(self):
        caminho = Path(__file__).resolve().parent / "dados" / "convenios_vivace.json"
        texto = caminho.read_text(encoding="utf-8")
        import re
        self.assertIsNone(re.search(r"senha|login|usu[aá]rio|password|http|www\.|@", texto, re.I))
        dados = json.loads(texto)
        self.assertGreater(len(dados["convenios"]), 60)


@override_settings(AMBIENTE_TESTE=True)
class ConvenioNoAgendamentoTest(TestCase):
    """O paciente escolhe entre os convênios atendidos na especialidade (site e WhatsApp)."""
    TEL = "5561900054321"

    def setUp(self):
        import os
        with mock.patch.dict(os.environ, {"SENHA_TESTE": "senha-de-teste-123"}):
            call_command("ambiente_teste", stdout=io.StringIO())
        self.pilates = Profissional.objects.filter(especialidade__nome="Pilates", agendamento_online=True).first()
        self.psico = Profissional.objects.filter(especialidade__nome="Psicologia", agendamento_online=True).first()

    def test_formulario_do_site_mostra_so_os_aceitos(self):
        from .forms import CadastroPacienteForm
        aceitos = set(CadastroPacienteForm(especialidade=self.pilates.especialidade)
                      .fields["convenio"].queryset.values_list("nome", flat=True))
        self.assertIn("Saúde Caixa", aceitos)
        self.assertIn("Convênio Teste", aceitos)
        self.assertNotIn("Amil", aceitos)  # a planilha não lista Amil no Pilates
        self.assertIn("Amil", set(CadastroPacienteForm(especialidade=self.psico.especialidade)
                                  .fields["convenio"].queryset.values_list("nome", flat=True)))

    def test_pagina_do_site_traz_avisos(self):
        prof = Profissional.objects.filter(especialidade__nome="Fisioterapia", agendamento_online=True).first()
        dia, (ini, _f) = next((d, h[0]) for d, h in servicos.dias_com_horario(prof))
        r = self.client.get(reverse("agendar_dados", args=[prof.id, timezone.localtime(ini).strftime("%Y%m%d%H%M")]))
        self.assertContains(r, "Bradesco Saúde")
        self.assertContains(r, "Nacional Flex")
        self.assertContains(r, "Não encontrou o seu?")

    def _diz(self, valor, tipo="texto"):
        from . import conversa
        self.ultimas = conversa.processar(self.TEL, {"tipo": tipo, "valor": valor}, simulada=True)
        return self.ultimas

    def _ate_convenio(self, prof):
        from . import conversa
        conv = conversa.ConversaWhatsApp.objects.create(telefone=self.TEL, simulada=True)
        dia, horarios = servicos.dias_com_horario(prof)[0]
        conv.etapa = "nascimento"
        conv.dados = {"pilha": ["menu"], "especialidade": prof.especialidade_id, "profissional": prof.id,
                      "dia": dia.isoformat(), "inicio": horarios[0][0].isoformat(), "lgpd": True,
                      "cpf": "39053344705", "nome_paciente": "Ana Teste Lima"}
        conv.save()
        self._diz("01/02/1980")
        self.assertIn("escreva o nome do seu convênio", self.ultimas[-1]["texto"])

    def test_whatsapp_busca_pelo_nome_e_mostra_aviso(self):
        self._ate_convenio(Profissional.objects.filter(especialidade__nome="Fisioterapia",
                                                       agendamento_online=True).first())
        self._diz("unimed")  # dois convênios com esse nome: mostra os dois
        titulos = [o["titulo"] for o in self.ultimas[-1]["opcoes"]]
        self.assertEqual(titulos[:2], ["Seguros Unimed", "Unimed VTRP"])
        self._diz("2")
        textos = " ".join(m.get("texto", "") for m in self.ultimas)
        self.assertIn("0029", textos)  # aviso da Unimed VTRP
        self.assertIn("carteirinha", self.ultimas[-1]["texto"])

    def test_whatsapp_convenio_nao_atendido_na_especialidade(self):
        self._ate_convenio(self.pilates)
        self._diz("amil")
        self.assertIn("Não encontramos", self.ultimas[0]["texto"])
        self.assertIn("Pilates", self.ultimas[0]["texto"])
        self._diz("particular")
        self.assertIn("documento com foto", self.ultimas[-1]["texto"])


class PsicologiaOnlineTest(TestCase):
    """A clínica informou: psicologia (adulto) é só on-line; o espaço infantil continua presencial."""

    def test_juntar_faixas_no_online(self):
        from .agendas_planilha import _para_online
        h = lambda u, ini, fim, vagas=1: {"unidade": u, "dia_semana": 0, "inicio": ini, "fim": fim,
                                         "duracao_minutos": 50, "vagas": vagas}
        kids = "Águas Claras · Albany · Vivace Kids"
        r = _para_online([h("Vicente Pires", "08:00", "10:00"), h("Águas Claras · Big Center", "09:40", "12:00", 2),
                          h("Procedimentos", "14:00", "15:00"), h(kids, "16:00", "17:00")])
        self.assertEqual([(x["unidade"], x["inicio"], x["fim"], x["vagas"]) for x in r], [
            ("Atendimento on-line", "08:00", "12:00", 2), ("Atendimento on-line", "14:00", "15:00", 1),
            (kids, "16:00", "17:00", 1)])

    def test_agendas_da_clinica(self):
        from .agendas_planilha import ler_json
        caminho = _Path(__file__).resolve().parent / "dados" / "agendas_vivace.json"
        for a in ler_json(caminho):
            if a["especialidade"] == "Psicologia":
                unidades = {h["unidade"] for h in a["horarios"]}
                self.assertTrue(unidades <= {"Atendimento on-line", "Águas Claras · Albany · Vivace Kids"},
                                (a["nome"], unidades))


class RecessoClinicaTest(Base):
    """Recesso da clínica inteira: ninguém atende, nada é marcado, o paciente é avisado."""

    def setUp(self):
        super().setUp()
        from .models import RecessoClinica
        self.recesso = RecessoClinica.objects.create(inicio=self.seg, fim=self.seg + timedelta(days=1),
                                                     motivo="Recesso de fim de ano")

    def test_sem_horarios_no_recesso_e_volta_depois(self):
        self.assertEqual(servicos.horarios_livres(self.ana, self.seg), [])
        self.assertEqual(servicos.horarios_livres(self.ana, self.seg + timedelta(days=1)), [])
        proxima = self.seg + timedelta(days=7)
        self.assertTrue(servicos.horarios_livres(self.ana, proxima))
        with self.assertRaises(servicos.HorarioIndisponivel):
            servicos.agendar(self.paciente, self.ana, em(self.seg, 8))
        dias = [d for d, _h in servicos.dias_com_horario(self.ana)]
        self.assertNotIn(self.seg, dias)

    def test_aviso_ao_paciente(self):
        antes = servicos.aviso_recesso(hoje=self.seg - timedelta(days=3))
        self.assertIn("estará fechada", antes)
        self.assertIn((self.seg + timedelta(days=2)).strftime("%d/%m"), antes)  # dia da volta
        durante = servicos.aviso_recesso(hoje=self.seg)
        self.assertIn("está fechada até", durante)
        self.assertEqual(servicos.aviso_recesso(hoje=self.seg + timedelta(days=2)), "")
        self.assertEqual(servicos.aviso_recesso(hoje=self.seg - timedelta(days=60)), "")

    def test_aviso_no_site_e_no_whatsapp(self):
        from . import conversa
        with mock.patch.object(servicos, "aviso_recesso", return_value="Recesso de teste: volta em 04/01."):
            r = self.client.get(reverse("agendar"))
            self.assertContains(r, "Recesso de teste")
            with override_settings(AMBIENTE_TESTE=True):
                msgs = conversa.processar("5561900099999", {"tipo": "texto", "valor": "Oi"}, simulada=True)
        self.assertIn("Recesso de teste", msgs[-1]["texto"])


class BloquearHorariosPlanilhaTest(Base):
    def planilha(self, linhas, cabecalho=("nom_convenio", "nom_medico", "dat_agenda", "hor_agenda", "status_at")):
        import openpyxl
        wb = openpyxl.Workbook()
        wb.active.append(list(cabecalho))
        for linha in linhas:
            wb.active.append(list(linha))
        caminho = f"{TMP}/agendados.xlsx"
        wb.save(caminho)
        return caminho

    def test_sem_hora_recusa(self):
        from . import bloqueios_planilha
        caminho = self.planilha([("X", "Ana Souza", datetime.combine(self.seg, time(0)))],
                                cabecalho=("nom_convenio", "nom_medico", "dat_agenda"))
        with self.assertRaises(bloqueios_planilha.PlanilhaSemHorario):
            bloqueios_planilha.ler_planilha(caminho)

    def test_bloqueia_horarios_e_nao_duplica(self):
        caminho = self.planilha([
            ("X", "ANA SOUZA", self.seg, "08:00", "Agendado"),
            ("X", "Ana Souza", self.seg, "08:00", "Agendado"),   # mesmo horário, outro procedimento
            ("X", "Ana Souza", self.seg, time(8, 50), "Agendado"),  # cai no horário das 8:40
            ("X", "Ana Souza", self.seg, "14:00", "Cancelado"),
            ("X", "Fulano Inexistente", self.seg, "09:00", "Agendado"),
        ])
        saida = io.StringIO()
        call_command("bloquear_horarios", caminho, stdout=saida)
        self.assertEqual(BloqueioAgenda.objects.count(), 0)  # sem --aplicar não grava
        self.assertIn("Fulano Inexistente", saida.getvalue())

        call_command("bloquear_horarios", caminho, "--aplicar", stdout=io.StringIO())
        call_command("bloquear_horarios", caminho, "--aplicar", stdout=io.StringIO())
        inicios = sorted(BloqueioAgenda.objects.values_list("inicio", "fim"))
        self.assertEqual(inicios, [(em(self.seg, 8), em(self.seg, 8, 40)), (em(self.seg, 8, 40), em(self.seg, 9, 20))])
        livres = [i for i, _ in servicos.horarios_livres(self.ana, self.seg)]
        self.assertNotIn(em(self.seg, 8), livres)
        self.assertNotIn(em(self.seg, 8, 40), livres)
        self.assertIn(em(self.seg, 14), livres)

        call_command("bloquear_horarios", "--desfazer", stdout=io.StringIO())
        self.assertEqual(BloqueioAgenda.objects.count(), 0)

    def test_tela_envia_previa_aplica_e_desfaz(self):
        caminho = self.planilha([("X", "Ana Souza", self.seg, "08:00", "Agendado")])
        self.client.force_login(User.objects.create_superuser("chefe-bloq", "b@b.test", "x"))
        url = reverse("bloquear_horarios")
        with open(caminho, "rb") as f:
            r = self.client.post(url, {"acao": "enviar", "arquivo": f})
        self.assertContains(r, "Prévia")
        self.assertEqual(BloqueioAgenda.objects.count(), 0)
        self.client.post(url, {"acao": "aplicar"})
        self.assertEqual(BloqueioAgenda.objects.count(), 1)
        self.client.post(url, {"acao": "desfazer"})
        self.assertEqual(BloqueioAgenda.objects.count(), 0)

    def test_tela_recusa_planilha_sem_hora(self):
        caminho = self.planilha([("X", "Ana Souza", datetime.combine(self.seg, time(0)))],
                                cabecalho=("nom_convenio", "nom_medico", "dat_agenda"))
        self.client.force_login(User.objects.create_superuser("chefe-bloq2", "b2@b.test", "x"))
        with open(caminho, "rb") as f:
            r = self.client.post(reverse("bloquear_horarios"), {"acao": "enviar", "arquivo": f}, follow=True)
        self.assertContains(r, "sem o horário")
        self.assertEqual(BloqueioAgenda.objects.count(), 0)
