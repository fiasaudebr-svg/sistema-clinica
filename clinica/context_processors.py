import hashlib
from pathlib import Path

from django.conf import settings

_ESTILO = Path(__file__).resolve().parent / "static" / "clinica" / "estilo.css"
_versao = {"mtime": None, "valor": "1"}


def versao_estilo():
    """Muda sempre que o estilo.css muda, para o navegador não usar uma cópia velha guardada."""
    try:
        mtime = _ESTILO.stat().st_mtime
    except OSError:
        return _versao["valor"]
    if mtime != _versao["mtime"]:
        _versao["mtime"] = mtime
        _versao["valor"] = hashlib.md5(_ESTILO.read_bytes()).hexdigest()[:10]
    return _versao["valor"]


PASSOS_AGENDAR = [(1, "Unidade"), (2, "Especialidade"), (3, "Profissional"), (4, "Dia"), (5, "Horário"),
                  (6, "Seus dados")]


def clinica(request):
    grupos = set()
    if request.user.is_authenticated:
        if request.user.is_superuser:
            grupos = {"Recepção", "Profissional", "Faturamento"}
        else:
            grupos = set(request.user.groups.values_list("name", flat=True))
    return {"CLINICA": settings.CLINICA, "meus_grupos": grupos, "ESTILO_VERSAO": versao_estilo(),
            "passos_nomes": PASSOS_AGENDAR, "AVISO_RECESSO": _aviso_recesso()}


def _aviso_recesso():
    from .servicos import aviso_recesso
    try:
        return aviso_recesso()
    except Exception:  # banco ainda sem a tabela (antes do migrate): não derruba a página
        return ""
