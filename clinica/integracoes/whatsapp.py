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


def enviar_resposta(telefone, mensagem):
    """Envia uma mensagem da conversa (clinica/conversa.py): texto, botões ou lista."""
    para = telefone_internacional(telefone)
    if mensagem["tipo"] == "texto":
        return enviar_texto(telefone, mensagem["texto"])
    if mensagem["tipo"] == "botoes":
        interativo = {"type": "button", "body": {"text": mensagem["texto"][:1024]}, "action": {"buttons": [
            {"type": "reply", "reply": {"id": o["id"], "title": o["titulo"][:20]}} for o in mensagem["opcoes"][:3]]}}
    else:
        interativo = {"type": "list", "body": {"text": mensagem["texto"][:1024]}, "action": {
            "button": mensagem.get("botao", "Ver opções")[:20],
            "sections": [{"title": "Opções", "rows": [
                {"id": o["id"], "title": o["titulo"][:24], **({"description": o["descricao"][:72]}
                                                               if o.get("descricao") else {})}
                for o in mensagem["opcoes"][:10]]}]}}
    return _post({"messaging_product": "whatsapp", "to": para, "type": "interactive", "interactive": interativo})


def baixar_midia(media_id):
    """Baixa a foto/PDF que o paciente mandou. Devolve (conteúdo, tipo)."""
    w = _cfg()
    cabecalho = {"Authorization": f"Bearer {w['token']}"}
    try:
        req = urllib.request.Request(f"https://graph.facebook.com/{w['versao_api']}/{media_id}", headers=cabecalho)
        with urllib.request.urlopen(req, timeout=20) as resp:
            info = json.loads(resp.read() or b"{}")
        with urllib.request.urlopen(urllib.request.Request(info["url"], headers=cabecalho), timeout=60) as resp:
            return resp.read(), info.get("mime_type", "")
    except (urllib.error.URLError, KeyError, ValueError) as erro:
        raise WhatsAppErro(f"Não consegui baixar a mídia {media_id}: {erro}") from erro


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
    [{"telefone": "5561...", "tipo": "botao"|"texto"|"arquivo"|"outro", "valor": "..."}]
    No tipo "arquivo" (foto ou PDF), valor = id da mídia na Meta, e vêm também "mime" e "nome".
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
                elif tipo in ("image", "document"):
                    midia = msg.get(tipo, {})
                    mime = midia.get("mime_type", "")
                    nome = midia.get("filename") or ("whatsapp.pdf" if "pdf" in mime else "whatsapp.jpg")
                    saida.append({"telefone": tel, "tipo": "arquivo", "valor": midia.get("id", ""),
                                  "mime": mime, "nome": nome})
                elif tipo == "text":
                    saida.append({"telefone": tel, "tipo": "texto", "valor": msg.get("text", {}).get("body", "")})
                else:
                    saida.append({"telefone": tel, "tipo": "outro", "valor": tipo or ""})
    return saida
