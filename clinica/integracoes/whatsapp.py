"""
WhatsApp Business (Meta Cloud API).

- Mensagens que a clínica inicia precisam de um MODELO (template) aprovado na Meta.
- Respostas de texto livre só podem ser mandadas até 24h depois da última mensagem do paciente.
- As respostas dos pacientes chegam pelo webhook (views.webhook_whatsapp).
"""
import hashlib
import hmac
import json
import urllib.error
import urllib.request

from django.conf import settings


class WhatsAppErro(Exception):
    pass


def _cfg():
    return settings.WHATSAPP


def conta_configurada():
    w = _cfg()
    return bool(w["token"] and w["phone_number_id"])


def template_de(tipo):
    """Nome do modelo aprovado para cada tipo de mensagem ('' = não configurado)."""
    w = _cfg()
    if tipo == "lembrete":
        return w["template"]
    return w["templates"].get(tipo, "")


def so_numeros(texto):
    return "".join(c for c in (texto or "") if c.isdigit())


def telefone_internacional(telefone):
    telefone = so_numeros(telefone)
    if len(telefone) in (10, 11):
        telefone = "55" + telefone
    return telefone


def _post(corpo):
    w = _cfg()
    req = urllib.request.Request(
        f"https://graph.facebook.com/{w['versao_api']}/{w['phone_number_id']}/messages",
        data=json.dumps(corpo).encode(),
        headers={"Authorization": f"Bearer {w['token']}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as erro:
        raise WhatsAppErro(f"HTTP {erro.code}: {erro.read()[:300]!r}") from erro
    except urllib.error.URLError as erro:
        raise WhatsAppErro(str(erro)) from erro


def enviar_template(telefone, template, variaveis, botoes=None):
    """
    Envia um modelo aprovado. `variaveis` preenchem {{1}}, {{2}}... do corpo.
    `botoes` = lista de payloads para botões de resposta rápida (na ordem do modelo).
    """
    componentes = [{"type": "body", "parameters": [{"type": "text", "text": str(v)} for v in variaveis]}]
    for i, payload in enumerate(botoes or []):
        componentes.append({
            "type": "button", "sub_type": "quick_reply", "index": str(i),
            "parameters": [{"type": "payload", "payload": payload}],
        })
    return _post({
        "messaging_product": "whatsapp",
        "to": telefone_internacional(telefone),
        "type": "template",
        "template": {"name": template, "language": {"code": _cfg()["idioma"]}, "components": componentes},
    })


def enviar_texto(telefone, texto):
    """Texto livre: só funciona dentro da janela de 24h depois de o paciente escrever."""
    return _post({
        "messaging_product": "whatsapp",
        "to": telefone_internacional(telefone),
        "type": "text",
        "text": {"body": texto[:4000]},
    })


def assinatura_valida(corpo, cabecalho):
    """Confere o X-Hub-Signature-256 que a Meta manda em cada webhook."""
    segredo = _cfg()["app_secret"]
    if not segredo or not cabecalho or not cabecalho.startswith("sha256="):
        return False
    esperado = hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, cabecalho[len("sha256="):])


def extrair_mensagens(payload):
    """
    Transforma o JSON do webhook em uma lista simples:
    [{"telefone": "5561...", "tipo": "botao"|"texto"|"outro", "valor": "..."}]
    """
    saida = []
    for entrada in payload.get("entry", []):
        for mudanca in entrada.get("changes", []):
            for msg in mudanca.get("value", {}).get("messages", []) or []:
                tel = msg.get("from", "")
                tipo = msg.get("type")
                if tipo == "button":
                    saida.append({"telefone": tel, "tipo": "botao",
                                  "valor": msg.get("button", {}).get("payload") or msg.get("button", {}).get("text", "")})
                elif tipo == "interactive":
                    inter = msg.get("interactive", {})
                    resp = inter.get("button_reply") or inter.get("list_reply") or {}
                    saida.append({"telefone": tel, "tipo": "botao", "valor": resp.get("id", "")})
                elif tipo == "text":
                    saida.append({"telefone": tel, "tipo": "texto", "valor": msg.get("text", {}).get("body", "")})
                else:
                    saida.append({"telefone": tel, "tipo": "outro", "valor": tipo or ""})
    return saida
