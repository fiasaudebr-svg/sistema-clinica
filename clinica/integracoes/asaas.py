"""
Asaas (https://www.asaas.com): Pix para atendimentos particulares e nota fiscal de serviço (NFS-e).

Configuração no .env: ASAAS_API_KEY, ASAAS_URL (sandbox para testar), ASAAS_WEBHOOK_TOKEN.
No painel do Asaas, cadastre o webhook apontando para https://SEU_DOMINIO/webhooks/asaas/
com o mesmo token. Para NFS-e, configure antes no Asaas os dados fiscais da clínica (prefeitura).
"""
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.utils import timezone


class AsaasErro(Exception):
    pass


def configurado():
    return bool(settings.ASAAS["api_key"])


def _req(metodo, caminho, dados=None):
    url = settings.ASAAS["url"].rstrip("/") + caminho
    req = urllib.request.Request(
        url, method=metodo, data=json.dumps(dados).encode() if dados is not None else None,
        headers={"access_token": settings.ASAAS["api_key"], "Content-Type": "application/json",
                 "User-Agent": "sistema-clinica"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as erro:
        try:
            msg = "; ".join(e.get("description", "") for e in json.loads(erro.read()).get("errors", []))
        except Exception:  # noqa: BLE001
            msg = ""
        raise AsaasErro(f"Asaas HTTP {erro.code}: {msg}") from erro
    except urllib.error.URLError as erro:
        raise AsaasErro(f"Sem conexão com o Asaas: {erro}") from erro


def cliente_para(paciente, req=None):
    req = req or _req
    if not paciente.cpf:
        raise AsaasErro("Para gerar Pix, cadastre o CPF do paciente.")
    achados = req("GET", "/customers?" + urllib.parse.urlencode({"cpfCnpj": paciente.cpf})).get("data", [])
    if achados:
        return achados[0]["id"]
    novo = req("POST", "/customers", {
        "name": paciente.nome, "cpfCnpj": paciente.cpf, "mobilePhone": paciente.telefone,
        "email": paciente.email or None, "externalReference": f"paciente:{paciente.pk}",
        "notificationDisabled": True,
    })
    return novo["id"]


def criar_pix(cobranca, req=None):
    req = req or _req
    """Cria a cobrança Pix no Asaas e guarda o QR code e o copia-e-cola."""
    cliente = cliente_para(cobranca.paciente, req=req)
    pagamento = req("POST", "/payments", {
        "customer": cliente, "billingType": "PIX", "value": float(cobranca.valor),
        "dueDate": (timezone.localdate() + timedelta(days=2)).isoformat(),
        "description": cobranca.descricao[:500], "externalReference": f"cobranca:{cobranca.pk}",
    })
    qr = req("GET", f"/payments/{pagamento['id']}/pixQrCode")
    cobranca.asaas_id = pagamento["id"]
    cobranca.pix_copia_cola = qr.get("payload", "")
    cobranca.pix_qrcode = qr.get("encodedImage", "")
    cobranca.save(update_fields=["asaas_id", "pix_copia_cola", "pix_qrcode"])
    return cobranca


def cancelar(cobranca, req=None):
    req = req or _req
    if cobranca.asaas_id:
        req("DELETE", f"/payments/{cobranca.asaas_id}")


def emitir_nfse(cobranca, req=None):
    req = req or _req
    a = settings.ASAAS
    dados = {
        "payment": cobranca.asaas_id,
        "serviceDescription": a["nfse_servico"],
        "observations": cobranca.descricao[:250],
        "value": float(cobranca.valor),
        "deductions": 0,
        "effectiveDate": timezone.localdate().isoformat(),
        "municipalServiceCode": a["nfse_codigo_servico"] or None,
        "municipalServiceName": a["nfse_servico"],
        "taxes": {"retainIss": False, "iss": float(a["nfse_iss"] or 0), "cofins": 0, "csll": 0,
                  "inss": 0, "ir": 0, "pis": 0},
    }
    nota = req("POST", "/invoices", dados)
    cobranca.nf_id = nota.get("id", "")
    cobranca.nf_status = (nota.get("status") or "agendada").lower()
    cobranca.save(update_fields=["nf_id", "nf_status"])
    return nota


def processar_webhook(evento):
    """Eventos do Asaas: pagamento recebido e nota fiscal autorizada."""
    from ..models import Cobranca
    tipo = evento.get("event", "")
    if tipo in ("PAYMENT_RECEIVED", "PAYMENT_CONFIRMED"):
        pid = evento.get("payment", {}).get("id")
        cob = Cobranca.objects.filter(asaas_id=pid).first()
        if cob and cob.status != Cobranca.PAGA:
            cob.status = Cobranca.PAGA
            cob.forma = "pix"
            cob.pago_em = timezone.now()
            cob.save(update_fields=["status", "forma", "pago_em"])
            return "pago"
    if tipo.startswith("INVOICE_"):
        nota = evento.get("invoice", {})
        cob = Cobranca.objects.filter(nf_id=nota.get("id")).first()
        if cob:
            cob.nf_status = (nota.get("status") or tipo.replace("INVOICE_", "")).lower()
            cob.nf_numero = nota.get("number") or cob.nf_numero
            cob.nf_url = nota.get("pdfUrl") or cob.nf_url
            cob.save(update_fields=["nf_status", "nf_numero", "nf_url"])
            return "nota"
    return "ignorado"
