"""
Gráficos SVG gerados no servidor (sem JavaScript, sem biblioteca externa).

Regras seguidas: uma medida por gráfico (nunca dois eixos), barras finas com
ponta arredondada, cores das séries em ordem fixa, texto sempre na cor de texto,
dica ao passar o mouse (<title>) em cada barra/ponto/célula.
"""
from django.utils.html import escape
from django.utils.safestring import mark_safe

SERIES = ["#257de0", "#f47230", "#00b894"]           # 1ª, 2ª, 3ª série (ordem fixa)
RAMPA = ["#eef6ff", "#cce3fd", "#a3cbfa", "#74aff3", "#4a94ea", "#257de0", "#1a64bd", "#13509b", "#0e3d7e"]
TEXTO, TEXTO_2, GRADE = "#0f172a", "#64748b", "#e2e8f0"


def _curto(rotulo, i):
    mes, _, ano = rotulo.partition("/")
    return f"{mes}/{ano}" if (i == 0 or mes == "jan") and ano else mes


def _num(v):
    return float(v or 0)


def _fmt(v, formato):
    if v is None:
        return "—"
    if formato == "moeda":
        return "R$ " + f"{float(v):,.0f}".replace(",", ".")
    if formato == "pct":
        return f"{float(v):.1f}%".replace(".", ",")
    return f"{float(v):,.0f}".replace(",", ".")


def _teto(valor):
    """Arredonda o máximo do eixo para um número 'redondo'."""
    if valor <= 0:
        return 1
    import math
    ordem = 10 ** math.floor(math.log10(valor))
    for m in (1, 2, 2.5, 5, 10):
        if valor <= m * ordem:
            return m * ordem
    return 10 * ordem


def _barra(x, y, w, h, cor, dica, topo_arredondado=True):
    if h <= 0:
        return ""
    r = min(4, w / 2, h) if topo_arredondado else 0
    # caminho com cantos arredondados só em cima (a base fica presa ao eixo)
    d = (f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
         f"H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z")
    return f'<path d="{d}" fill="{cor}"><title>{escape(dica)}</title></path>'


def _eixo_y(teto, larg, alt, esq, topo, formato):
    partes = []
    for i in range(5):
        v = teto * i / 4
        y = topo + alt - alt * i / 4
        partes.append(f'<line x1="{esq}" x2="{esq + larg}" y1="{y:.1f}" y2="{y:.1f}" stroke="{GRADE}" '
                      f'stroke-width="1"/>')
        partes.append(f'<text x="{esq - 6}" y="{y + 4:.1f}" text-anchor="end" font-size="12" '
                      f'fill="{TEXTO_2}">{_fmt(v, formato)}</text>')
    return "".join(partes)


def barras(rotulos, series, titulo, formato="numero", altura=220):
    """Colunas por mês. `series` = [(nome, [valores])]; 2+ séries viram coluna empilhada com legenda."""
    largura, esq, dir_, topo, base = 520, 74, 6, 12, 28
    alt = altura - topo - base
    larg = largura - esq - dir_
    totais = [sum(_num(s[1][i]) for s in series) for i in range(len(rotulos))]
    teto = _teto(max(totais or [0]))
    passo = larg / max(len(rotulos), 1)
    w = min(28, passo * 0.6)
    partes = [_eixo_y(teto, larg, alt, esq, topo, formato)]
    for i, rot in enumerate(rotulos):
        x = esq + passo * i + (passo - w) / 2
        acumulado = 0.0
        for j, (nome, valores) in enumerate(series):
            v = _num(valores[i])
            h = alt * v / teto
            y = topo + alt - alt * acumulado / teto - h
            ultimo = all(_num(series[k][1][i]) == 0 for k in range(j + 1, len(series)))
            dica = f"{rot} · {nome}: {_fmt(v, formato)}"
            if len(series) > 1:
                dica += f" (total {_fmt(totais[i], formato)})"
            # 2px de espaço entre segmentos empilhados
            hh = h - (2 if not ultimo and h > 3 else 0)
            partes.append(_barra(x, y + (h - hh), w, hh, SERIES[j], dica, topo_arredondado=ultimo))
            acumulado += v
        partes.append(f'<text x="{x + w / 2:.1f}" y="{altura - 10}" text-anchor="middle" font-size="12" '
                      f'fill="{TEXTO_2}">{escape(_curto(rot, i))}</text>')
    partes.append(f'<line x1="{esq}" x2="{esq + larg}" y1="{topo + alt}" y2="{topo + alt}" stroke="{TEXTO_2}"/>')
    svg = (f'<svg viewBox="0 0 {largura} {altura}" role="img" aria-label="{escape(titulo)}" '
           f'class="grafico">{"".join(partes)}</svg>')
    return mark_safe(_legenda(series) + svg)


def linha(rotulos, valores, titulo, formato="pct", altura=180):
    largura, esq, dir_, topo, base = 520, 74, 6, 12, 28
    alt = altura - topo - base
    larg = largura - esq - dir_
    teto = _teto(max([_num(v) for v in valores if v is not None] or [0]))
    passo = larg / max(len(rotulos), 1)
    partes = [_eixo_y(teto, larg, alt, esq, topo, formato)]
    pontos = []
    for i, (rot, v) in enumerate(zip(rotulos, valores)):
        x = esq + passo * i + passo / 2
        partes.append(f'<text x="{x:.1f}" y="{altura - 10}" text-anchor="middle" font-size="12" '
                      f'fill="{TEXTO_2}">{escape(_curto(rot, i))}</text>')
        if v is None:
            if len(pontos) > 1:
                partes.append(_polilinha(pontos))
            pontos = []
            continue
        y = topo + alt - alt * _num(v) / teto
        pontos.append((x, y, f"{rot}: {_fmt(v, formato)}"))
    if len(pontos) > 1:
        partes.append(_polilinha(pontos))
    for i, (rot, v) in enumerate(zip(rotulos, valores)):
        if v is None:
            continue
        x = esq + passo * i + passo / 2
        y = topo + alt - alt * _num(v) / teto
        partes.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{SERIES[0]}" stroke="#fff" stroke-width="2">'
                      f'<title>{escape(rot)}: {_fmt(v, formato)}</title></circle>')
        # alvo maior que o ponto, para facilitar o mouse
        partes.append(f'<rect x="{x - passo / 2:.1f}" y="{topo}" width="{passo:.1f}" height="{alt}" '
                      f'fill="transparent"><title>{escape(rot)}: {_fmt(v, formato)}</title></rect>')
    partes.append(f'<line x1="{esq}" x2="{esq + larg}" y1="{topo + alt}" y2="{topo + alt}" stroke="{TEXTO_2}"/>')
    return mark_safe(f'<svg viewBox="0 0 {largura} {altura}" role="img" aria-label="{escape(titulo)}" '
                     f'class="grafico">{"".join(partes)}</svg>')


def _polilinha(pontos):
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pontos)
    return f'<polyline points="{pts}" fill="none" stroke="{SERIES[0]}" stroke-width="2" stroke-linejoin="round"/>'


def barras_horizontais(itens, titulo, formato="numero"):
    """itens = [(rótulo, valor, texto_extra)] — ranking (procedimentos, motivos de glosa, faixas)."""
    if not itens:
        return mark_safe('<p class="sub">Sem dados no período.</p>')
    linha_alt, esq, largura = 28, 190, 520
    altura = linha_alt * len(itens) + 6
    teto = max(_num(v) for _, v, _ in itens) or 1
    larg = largura - esq - 80
    partes = []
    for i, (rot, v, extra) in enumerate(itens):
        y = 4 + i * linha_alt
        w = larg * _num(v) / teto
        rotulo = rot if len(rot) <= 28 else rot[:27] + "…"
        partes.append(f'<text x="{esq - 8}" y="{y + 15}" text-anchor="end" font-size="13" fill="{TEXTO}">'
                      f'{escape(rotulo)}<title>{escape(rot)}</title></text>')
        if w > 0:
            r = min(4, w / 2)
            d = (f"M{esq},{y + 4} H{esq + w - r:.1f} Q{esq + w:.1f},{y + 4} {esq + w:.1f},{y + 4 + r:.1f} "
                 f"V{y + 18 - r:.1f} Q{esq + w:.1f},{y + 18} {esq + w - r:.1f},{y + 18} H{esq} Z")
            dica = f"{rot}: {_fmt(v, formato)}" + (f" · {extra}" if extra else "")
            partes.append(f'<path d="{d}" fill="{SERIES[0]}"><title>{escape(dica)}</title></path>')
        partes.append(f'<text x="{esq + w + 6:.1f}" y="{y + 15}" font-size="12" fill="{TEXTO_2}">'
                      f'{_fmt(v, formato)}</text>')
    return mark_safe(f'<svg viewBox="0 0 {largura} {altura}" role="img" aria-label="{escape(titulo)}" '
                     f'class="grafico">{"".join(partes)}</svg>')


DIAS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


def mapa_calor(mapa, titulo):
    """Dia da semana × hora; cor = quantidade (uma cor só, do claro ao escuro)."""
    if not mapa:
        return mark_safe('<p class="sub">Sem atendimentos no período.</p>')
    dias, horas, valores, maximo = mapa["dias"], mapa["horas"], mapa["valores"], mapa["maximo"]
    cel, esq, topo = 34, 44, 22
    largura = esq + cel * len(horas) + 4
    altura = topo + cel * len(dias) + 4
    partes = []
    for j, h in enumerate(horas):
        partes.append(f'<text x="{esq + j * cel + cel / 2}" y="14" text-anchor="middle" font-size="12" '
                      f'fill="{TEXTO_2}">{h}h</text>')
    for i, d in enumerate(dias):
        y = topo + i * cel
        partes.append(f'<text x="{esq - 8}" y="{y + cel / 2 + 4}" text-anchor="end" font-size="12" '
                      f'fill="{TEXTO_2}">{DIAS[d]}</text>')
        for j, h in enumerate(horas):
            v = valores.get((d, h), 0)
            nivel = 0 if not v else 1 + round((len(RAMPA) - 2) * v / maximo)
            cor = RAMPA[min(nivel, len(RAMPA) - 1)]
            cor_txt = "#ffffff" if nivel >= 5 else TEXTO
            partes.append(f'<rect x="{esq + j * cel + 1}" y="{y + 1}" width="{cel - 2}" height="{cel - 2}" rx="4" '
                          f'fill="{cor}"><title>{DIAS[d]} {h}h: {v} atendimento(s)</title></rect>')
            if v:
                partes.append(f'<text x="{esq + j * cel + cel / 2}" y="{y + cel / 2 + 4}" text-anchor="middle" '
                              f'font-size="12" fill="{cor_txt}" pointer-events="none">{v}</text>')
    return mark_safe(f'<svg viewBox="0 0 {largura} {altura}" role="img" aria-label="{escape(titulo)}" '
                     f'class="grafico" style="max-width:{largura}px">{"".join(partes)}</svg>')


def _legenda(series):
    if len(series) < 2:
        return ""
    itens = "".join(f'<span><i style="background:{SERIES[j]}"></i>{escape(nome)}</span>'
                    for j, (nome, _) in enumerate(series))
    return f'<div class="legenda">{itens}</div>'
