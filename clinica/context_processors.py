from django.conf import settings


def clinica(request):
    grupos = set()
    if request.user.is_authenticated:
        if request.user.is_superuser:
            grupos = {"Recepção", "Profissional", "Faturamento"}
        else:
            grupos = set(request.user.groups.values_list("name", flat=True))
    return {"CLINICA": settings.CLINICA, "meus_grupos": grupos}
