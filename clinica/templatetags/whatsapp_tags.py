import re

from django import template
from django.utils.html import escape, urlize
from django.utils.safestring import mark_safe

register = template.Library()


@register.filter
def formato_whatsapp(texto):
    """*negrito* do WhatsApp, quebras de linha e links clicáveis (o resto é escapado)."""
    html = urlize(escape(texto or ""), nofollow=True)
    html = re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", html)
    return mark_safe(html.replace("\n", "<br>"))
