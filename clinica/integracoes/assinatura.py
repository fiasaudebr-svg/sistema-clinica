"""
Assinatura digital do prontuário com certificado ICP-Brasil (A1, arquivo .pfx).

Na finalização, o conteúdo da evolução (paciente, profissional, data, procedimentos e texto)
é assinado em formato CMS/PKCS#7 destacado (.p7s), com SHA-256. A assinatura e o conteúdo
podem ser baixados e conferidos no verificador oficial do ITI (https://validar.iti.gov.br).

A senha do certificado NÃO é guardada: o profissional digita a cada finalização.
"""
import base64

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7, pkcs12
from django.utils import timezone


class AssinaturaErro(Exception):
    pass


def conteudo_canonico(evolucao, finalizada_em):
    ag = evolucao.agendamento
    prof = evolucao.profissional
    procs = ", ".join(f"{p.codigo} {p.descricao}" for p in evolucao.procedimentos.all()) or "-"
    return (
        "PRONTUÁRIO - EVOLUÇÃO\n"
        f"Paciente: {ag.paciente.nome} (CPF {ag.paciente.cpf_formatado})\n"
        f"Profissional: {prof.nome} - {prof.conselho} {prof.numero_conselho}/{prof.uf_conselho}\n"
        f"Atendimento: {timezone.localtime(ag.inicio):%d/%m/%Y %H:%M}\n"
        f"Finalizada em: {timezone.localtime(finalizada_em):%d/%m/%Y %H:%M:%S}\n"
        f"Procedimentos: {procs}\n\n"
        f"{evolucao.texto.strip()}\n"
    )


def _nome(cert):
    try:
        return cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value
    except IndexError:
        return cert.subject.rfc4514_string()


def assinar(conteudo, pfx_bytes, senha):
    """Devolve (assinatura_p7s_base64, nome_do_titular)."""
    try:
        chave, cert, extras = pkcs12.load_key_and_certificates(pfx_bytes, (senha or "").encode())
    except ValueError as erro:
        raise AssinaturaErro("Senha do certificado incorreta ou arquivo inválido.") from erro
    if chave is None or cert is None:
        raise AssinaturaErro("O arquivo não tem a chave privada do certificado.")
    agora = timezone.now()
    if not (cert.not_valid_before_utc <= agora <= cert.not_valid_after_utc):
        raise AssinaturaErro(f"Certificado vencido ou ainda não válido (validade: "
                             f"{cert.not_valid_after_utc:%d/%m/%Y}).")
    construtor = pkcs7.PKCS7SignatureBuilder().set_data(conteudo.encode("utf-8")).add_signer(
        cert, chave, hashes.SHA256())
    for extra in extras or []:
        construtor = construtor.add_certificate(extra)
    der = construtor.sign(Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary])
    return base64.b64encode(der).decode(), _nome(cert)
