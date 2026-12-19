"""
Inteligência artificial com o Claude (Anthropic).

1. ler_documento(): lê a carteirinha, o documento e o pedido médico que o paciente enviou
   e devolve os dados em formato fixo (número da carteirinha, validade, CID, sessões...).
2. organizar_evolucao(): transforma o ditado do profissional em um rascunho organizado
   (Subjetivo / Objetivo / Avaliação / Plano) para ele revisar.

Ligada quando existe ANTHROPIC_API_KEY no .env. Modelo em IA_MODELO (padrão: claude-opus-5-5).
A IA só SUGERE: nada é gravado no cadastro ou no prontuário sem alguém conferir e confirmar.
"""
import base64
import json
from pathlib import Path

from django.conf import settings
from django.utils import timezone


class IAErro(Exception):
    pass


def ativa():
    return settings.IA["ativa"]


def _cliente():
    import anthropic
    return anthropic.Anthropic()


TIPOS_IMAGEM = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _chamar(conteudo, schema, effort="low", system=None, cliente=None):
    """Uma chamada ao Claude com saída em JSON garantida pelo schema."""
    import anthropic
    cliente = cliente or _cliente()
    params = dict(
        model=settings.IA["modelo"],
        max_tokens=16000,
        # Se o modelo principal recusar, a própria API tenta outro modelo na mesma chamada.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": conteudo}],
    )
    if system:
        params["system"] = system
    try:
        resposta = cliente.beta.messages.create(**params)
    except anthropic.AuthenticationError as erro:
        raise IAErro("Chave da Anthropic inválida (ANTHROPIC_API_KEY).") from erro
    except anthropic.RateLimitError as erro:
        raise IAErro("Limite de uso da IA atingido. Tente de novo em alguns minutos.") from erro
    except anthropic.APIStatusError as erro:
        raise IAErro(f"Erro da IA ({erro.status_code}): {erro.message}") from erro
    except anthropic.APIConnectionError as erro:
        raise IAErro("Sem conexão com a IA.") from erro
    if resposta.stop_reason == "refusal":
        raise IAErro("A IA não processou este conteúdo.")
    if resposta.stop_reason == "max_tokens":
        raise IAErro("Resposta da IA ficou incompleta.")
    texto = next((b.text for b in resposta.content if b.type == "text"), "")
    try:
        return json.loads(texto)
    except json.JSONDecodeError as erro:
        raise IAErro("A IA devolveu um formato inesperado.") from erro


# ---------------------------------------------------------------------------
# Leitura de documentos
# ---------------------------------------------------------------------------
SCHEMA_DOCUMENTO = {
    "type": "object",
    "properties": {
        "tipo_documento": {"type": "string", "enum": ["carteirinha", "identidade", "pedido_medico", "outro", "ilegivel"]},
        "nome_paciente": {"type": "string"},
        "cpf": {"type": "string"},
        "operadora": {"type": "string"},
        "numero_carteirinha": {"type": "string"},
        "validade_carteirinha": {"type": "string", "description": "AAAA-MM-DD ou vazio"},
        "data_pedido": {"type": "string", "description": "AAAA-MM-DD ou vazio"},
        "medico_solicitante": {"type": "string"},
        "crm": {"type": "string"},
        "cid": {"type": "string"},
        "procedimento_solicitado": {"type": "string"},
        "quantidade_sessoes": {"type": "integer", "description": "0 se não informado"},
        "observacoes": {"type": "string"},
    },
    "required": ["tipo_documento", "nome_paciente", "cpf", "operadora", "numero_carteirinha",
                 "validade_carteirinha", "data_pedido", "medico_solicitante", "crm", "cid",
                 "procedimento_solicitado", "quantidade_sessoes", "observacoes"],
    "additionalProperties": False,
}

PROMPT_DOCUMENTO = (
    "Este arquivo foi enviado por um paciente ao marcar um atendimento numa clínica brasileira "
    "(fisioterapia, psicologia e outras especialidades). Identifique o tipo de documento e copie os "
    "dados exatamente como aparecem. Regras: não invente nada; campo que não aparece ou que você não "
    "consegue ler fica vazio (ou 0 para quantidade_sessoes); datas no formato AAAA-MM-DD; CPF e número da "
    "carteirinha só com os caracteres que aparecem no documento; em observacoes, diga o que estiver "
    "ilegível ou duvidoso. Se a imagem não for legível, use tipo_documento \"ilegivel\"."
)


def conteudo_do_arquivo(caminho, nome):
    extensao = Path(nome or caminho).suffix.lower()
    dados = base64.standard_b64encode(Path(caminho).read_bytes()).decode()
    if extensao == ".pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": dados}}
    if extensao in TIPOS_IMAGEM:
        return {"type": "image", "source": {"type": "base64", "media_type": TIPOS_IMAGEM[extensao], "data": dados}}
    raise IAErro(f"Formato {extensao or '?'} não é lido pela IA (envie JPG, PNG ou PDF).")


def ler_documento(doc, cliente=None):
    """Lê o documento, grava as sugestões em doc.dados_extraidos e devolve o dicionário."""
    bloco = conteudo_do_arquivo(doc.arquivo.path, doc.nome_original or doc.arquivo.name)
    dados = _chamar([bloco, {"type": "text", "text": PROMPT_DOCUMENTO}], SCHEMA_DOCUMENTO, effort="low",
                    cliente=cliente)
    doc.dados_extraidos = dados
    doc.extraido_em = timezone.now()
    doc.save(update_fields=["dados_extraidos", "extraido_em"])
    return dados


# ---------------------------------------------------------------------------
# Ditado → evolução organizada
# ---------------------------------------------------------------------------
SCHEMA_EVOLUCAO = {
    "type": "object",
    "properties": {
        "texto": {"type": "string", "description": "Evolução organizada, pronta para revisão"},
        "pontos_a_completar": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["texto", "pontos_a_completar"],
    "additionalProperties": False,
}

SYSTEM_EVOLUCAO = (
    "Você ajuda profissionais de saúde de uma clínica brasileira a passar a limpo a evolução de um "
    "atendimento a partir de um ditado ou de anotações soltas. O texto final vai para o prontuário "
    "depois que o próprio profissional revisar."
)


def organizar_evolucao(ditado, especialidade="", cliente=None):
    if not ditado.strip():
        raise IAErro("Não há texto para organizar.")
    pedido = (
        f"Especialidade: {especialidade or 'não informada'}.\n\n"
        "Organize as anotações abaixo em uma evolução clara, em português do Brasil, com as seções "
        "Subjetivo, Objetivo, Avaliação e Plano (use só as seções que tiverem conteúdo). Corrija "
        "erros de ditado e de digitação, use linguagem técnica da especialidade e mantenha números, "
        "escalas e medidas exatamente como ditados. Não acrescente achados, diagnósticos ou condutas "
        "que não estejam nas anotações; onde faltar algo importante, escreva [completar] no texto e "
        "liste em pontos_a_completar.\n\n"
        f"<anotacoes>\n{ditado}\n</anotacoes>"
    )
    return _chamar([{"type": "text", "text": pedido}], SCHEMA_EVOLUCAO, effort="medium",
                   system=SYSTEM_EVOLUCAO, cliente=cliente)
