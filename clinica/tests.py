from datetime import date, datetime, time, timedelta

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import servicos
from .models import (
    Agendamento, Autorizacao, BloqueioAgenda, Convenio, Evolucao, Guia, ListaEspera, Paciente,
    Procedimento, Profissional,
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
        })
        self.assertEqual(resp.status_code, 302, resp.content[:2000])
        p = Paciente.objects.get(cpf="11144477735")
        self.assertIsNotNone(p.consentimento_lgpd_em)
        self.assertEqual(p.documentos.count(), 1)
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
