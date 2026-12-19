from datetime import date, datetime, time, timedelta

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import servicos
from .models import (
    Agendamento, BloqueioAgenda, Convenio, Evolucao, Guia, Paciente, Procedimento, Profissional,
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
