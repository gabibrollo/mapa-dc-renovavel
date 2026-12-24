"""Cruza OFERTA real (MW renovável, ANEEL SIGA) x DEMANDA ESTIMADA de data centers.

Uso: python mapa.py     gera mapa.html
"""
import json
import math
import statistics
import sys
from pathlib import Path

import folium
import requests
from branca.colormap import LinearColormap

from oferta import carregar_operacao, num, renovavel_por_uf

# ------------------------------------------------------ DEMANDA ESTIMADA ------
# valores APROXIMADOS para POC, calibrados por Cetic (SP e totais regionais) +
# Maravalley.
# Vêm de fonte: SP = 168 e os totais por região. A divisão entre os demais estados
# é uma ESTIMATIVA, não um dado publicado. Os números parciais da Maravalley
# (RJ 19, CE 9, DF 8, RS 5, PR 5) foram usados como piso.
DEMANDA = {
    "Sul + Sudeste": {            # ~71% de 535 = 380
        "SP": 168, "RJ": 55, "PR": 45, "RS": 45, "MG": 35, "SC": 24, "ES": 8},
    "Nordeste": {                 # ~17% de 535 = 91
        "CE": 32, "BA": 18, "PE": 17, "RN": 6, "PB": 6, "MA": 4, "PI": 3, "AL": 3,
        "SE": 2},
    "Norte + Centro-Oeste": {     # ~12% de 535 = 64
        "DF": 22, "GO": 14, "MT": 6, "AM": 6, "MS": 5, "PA": 5, "RO": 2, "TO": 1,
        "AC": 1, "AP": 1, "RR": 1},
}
TOTAL_CETIC = 535
PARCELA_CETIC = {"Sul + Sudeste": 0.71, "Nordeste": 0.17, "Norte + Centro-Oeste": 0.12}
# ------------------------------------------------------------------------------

PASTA = Path(__file__).parent
SAIDA = PASTA / "mapa.html"
MALHA = PASTA / "estados_ibge.geojson"  # cópia local da malha do IBGE
MALHA_URL = ("https://servicodados.ibge.gov.br/api/v3/malhas/paises/BR"
             "?formato=application/vnd.geo+json&qualidade=intermediaria"
             "&intrarregiao=UF")
ESRI = ("https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/"
        "World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}")

# Cada recurso visual significa UMA coisa: verde do estado = oferta; tamanho da
# bolha = demanda; contorno vermelho = alta pressão.
VERDES = ["#f7fcb9", "#addd8e", "#41ab5d", "#005a32"]
COR_BOLHA, COR_ALTA = "#2f4b7c", "#d7191c"

# (limite superior, rótulo, valor que define o tamanho da bolha)
FAIXAS = [(20, "até 20", 20), (50, "21 a 50", 50), (100, "51 a 100", 100),
          (math.inf, "mais de 100", 168)]

# ------------------------------------------------------------------ PRESSÃO ----
# Trava dos dois modos: com 20 ou menos não é "muita demanda". Evita marcar estados
# com quase nenhuma usina, como o Acre (1 data center / 2 MW).
DEMANDA_MINIMA_PRESSAO = 20
# Corte FIXO da pressão absoluta, em data centers por 1.000 MW renováveis do estado.
# É um JULGAMENTO para a POC, NÃO um dado: 20 = mais de 1 data center a cada 50 MW.
# Foi calibrado para marcar, na base, os mesmos estados da relativa (DF e RJ);
# qualquer valor entre 7,3 (SP) e 38 (RJ) faria o mesmo.
CORTE_ABSOLUTO = 20

EXPLICACAO = {
    "relativa": "Relativa: quem está pior que os outros estados.",
    "absoluta": ("Absoluta: demanda alta frente à capacidade renovável do próprio "
                 f"estado (corte fixo: mais de {CORTE_ABSOLUTO} data centers por "
                 "1.000 MW; julgamento, não dado)."),
}

ESTADOS = {
    "11": ("RO", "Rondônia"), "12": ("AC", "Acre"), "13": ("AM", "Amazonas"),
    "14": ("RR", "Roraima"), "15": ("PA", "Pará"), "16": ("AP", "Amapá"),
    "17": ("TO", "Tocantins"), "21": ("MA", "Maranhão"), "22": ("PI", "Piauí"),
    "23": ("CE", "Ceará"), "24": ("RN", "Rio Grande do Norte"),
    "25": ("PB", "Paraíba"), "26": ("PE", "Pernambuco"), "27": ("AL", "Alagoas"),
    "28": ("SE", "Sergipe"), "29": ("BA", "Bahia"), "31": ("MG", "Minas Gerais"),
    "32": ("ES", "Espírito Santo"), "33": ("RJ", "Rio de Janeiro"),
    "35": ("SP", "São Paulo"), "41": ("PR", "Paraná"),
    "42": ("SC", "Santa Catarina"), "43": ("RS", "Rio Grande do Sul"),
    "50": ("MS", "Mato Grosso do Sul"), "51": ("MT", "Mato Grosso"),
    "52": ("GO", "Goiás"), "53": ("DF", "Distrito Federal"),
}


def carregar_malha():
    if not MALHA.exists():
        r = requests.get(MALHA_URL, timeout=60)
        r.raise_for_status()
        r.json()  # não grava uma resposta que não seja JSON
        MALHA.write_bytes(r.content)
    malha = json.loads(MALHA.read_text(encoding="utf-8"))
    if {f["properties"]["codarea"] for f in malha["features"]} != set(ESTADOS):
        raise ValueError("a malha do IBGE não trouxe os 27 estados esperados")
    return malha


def centro(geometria):
    """(lat, lon) do centroide do maior polígono do estado."""
    poligonos = (geometria["coordinates"] if geometria["type"] == "MultiPolygon"
                 else [geometria["coordinates"]])
    melhor = (0, 0, 0)
    for pol in poligonos:
        anel = pol[0]
        a = cx = cy = 0
        for (x1, y1), (x2, y2) in zip(anel, anel[1:]):
            c = x1 * y2 - x2 * y1
            a, cx, cy = a + c, cx + (x1 + x2) * c, cy + (y1 + y2) * c
        if abs(a) > abs(melhor[0]):
            melhor = (a, cx / (3 * a), cy / (3 * a))
    return melhor[2], melhor[1]


def faixa(n):
    """(rótulo, raio em pixels) da faixa; a ÁREA cresce com o valor da faixa."""
    for limite, rotulo, valor in FAIXAS:
        if n <= limite:
            return rotulo, 1.6 * math.sqrt(valor)


def validar_demanda():
    """Junta as regiões num só dict, conferindo cobertura e âncoras do Cetic."""
    total = {}
    for regiao, estados in DEMANDA.items():
        total.update(estados)
        soma, alvo = sum(estados.values()), PARCELA_CETIC[regiao] * TOTAL_CETIC
        print(f"{regiao:21} soma {soma:4} | alvo Cetic {alvo:5.0f}"
              f"{'' if abs(soma - alvo) <= 2 else '   <- ATENÇÃO: fora do alvo'}")
    repetidas = sum(map(len, DEMANDA.values())) != len(total)
    if repetidas or set(total) != {uf for uf, _ in ESTADOS.values()}:
        raise ValueError("DEMANDA precisa ter cada uma das 27 UFs uma única vez")
    if min(total.values()) <= 0:
        raise ValueError("DEMANDA não pode ter zero: use um valor baixo")
    return total


def calcular_pressao(oferta_por_estado, demanda_por_estado, modo="relativa",
                     corte=CORTE_ABSOLUTO):
    """Pressão por estado, a partir de dois dicts {UF: MW} e {UF: nº data centers}.

    Nos dois modos a demanda precisa passar do mínimo. Além disso:
    - "relativa": oferta abaixo da mediana das UFs E razão acima da média nacional,
      recalculadas sobre os dados recebidos (compara o estado com os pares);
    - "absoluta": razão acima do corte fixo (olha só o próprio estado).
    """
    if modo not in EXPLICACAO:
        raise ValueError(f"modo desconhecido: {modo!r}")
    media = sum(demanda_por_estado.values()) / (sum(oferta_por_estado.values()) / 1000)
    mediana = statistics.median(oferta_por_estado.values())
    saida = {}
    for uf, n in demanda_por_estado.items():
        mw = oferta_por_estado[uf]
        razao = n / (mw / 1000)  # data centers por 1.000 MW
        condicoes = {"demanda_alta": n > DEMANDA_MINIMA_PRESSAO}
        if modo == "relativa":
            condicoes |= {"oferta_baixa": mw < mediana, "acima_media": razao > media}
        else:
            condicoes["acima_corte"] = razao > corte
        saida[uf] = {"razao": razao, "alta": all(condicoes.values()),
                     "condicoes": condicoes}
    return saida


def legenda_bolhas():
    """Círculos aninhados, no tamanho do mapa, com uma linha até cada rótulo."""
    raios = [(rotulo, 1.6 * math.sqrt(valor)) for _, rotulo, valor in FAIXAS]
    maior, passo = raios[-1][1], 15
    base, cx = 2 * maior + 8, maior + 2
    itens = ""
    for i, (rotulo, r) in enumerate(reversed(raios)):
        topo, y = base - 2 * r, 8 + i * passo
        itens += (f'<circle cx="{cx:.1f}" cy="{base - r:.1f}" r="{r:.1f}" '
                  f'fill="{COR_BOLHA}" fill-opacity=".18" stroke="{COR_BOLHA}" '
                  'stroke-width="1.3"/>'
                  f'<polyline points="{cx:.1f},{topo:.1f} {2 * maior + 10:.1f},{y} '
                  f'{2 * maior + 22:.1f},{y}" fill="none" stroke="#888"/>'
                  f'<text x="{2 * maior + 27:.1f}" y="{y + 4}" font-size="12">'
                  f'{rotulo}</text>')
    altura = max(base + 2, 8 + len(raios) * passo)
    return f'<svg width="200" height="{altura:.0f}">{itens}</svg>'


def painel(max_mw, saturado=False, cenario=False, modo="relativa"):
    demanda_txt = ("CENÁRIO HIPOTÉTICO — não é previsão. Demanda base é estimativa de "
                   "POC (Cetic + Maravalley)." if cenario else
                   "Demanda: estimativa aproximada para fins de POC (Cetic + Maravalley).")
    oferta_txt = ("Oferta base: ANEEL/SIGA (potência fiscalizada em operação), ajustada "
                  "pelo cenário." if cenario else
                  "Oferta: ANEEL/SIGA (potência fiscalizada em operação).")
    return f"""
<style>
  .folium-map {{ height: calc(100% - 78px) !important; }}
  #legenda {{ position:fixed; left:10px; bottom:106px; width:270px; z-index:9999;
             background:white; border-radius:6px; padding:10px 12px;
             box-sizing:border-box; box-shadow:0 1px 5px rgba(0,0,0,.35);
             font:12px/1.4 sans-serif; }}
  #legenda b.t {{ font-size:13px; display:block; }}
  #legenda .item {{ margin-top:9px; padding-top:8px; border-top:1px solid #ddd; }}
  #legenda .barra {{ height:13px; margin-top:5px; border:1px solid #999;
                    background:linear-gradient(to right, {", ".join(VERDES)}); }}
  #legenda .pontas {{ display:flex; justify-content:space-between; }}
  #legenda .linha {{ display:flex; gap:8px; margin-top:4px; }}
  #legenda .linha i {{ flex:none; width:18px; height:13px; margin-top:2px;
                      box-sizing:border-box; border:3px solid {COR_ALTA}; }}
  #rodape {{ position:fixed; left:0; right:0; bottom:0; height:78px; z-index:9999;
            box-sizing:border-box; padding:8px 14px; background:#222; color:white;
            font:13px/1.55 sans-serif; overflow:auto; }}
</style>
<div id="legenda">
  <b class="t">Cor do estado = energia renovável instalada (MW)</b>
  <div class="barra"></div>
  <div class="pontas"><span>0</span><span>{num(max_mw)} MW{' ou mais' if saturado else ''}</span></div>
  <div class="pontas"><span>menos</span><span>mais MW renovável</span></div>
  <div class="item"><b class="t">Tamanho da bolha = data centers no estado
    ({'cenário' if cenario else 'estimativa'}, em faixas)</b>{legenda_bolhas()}</div>
  <div class="item"><b class="t">Contorno vermelho (estado e bolha) = alta pressão
    {modo}</b>
    <div class="linha"><i></i><span>{EXPLICACAO[modo]}</span></div></div>
</div>
<div id="rodape">
  <div><b>{demanda_txt}</b></div>
  <div>{oferta_txt}</div>
  <div>Mostra proximidade, não disponibilidade — a rede é interligada.</div>
</div>"""


def montar_mapa(malha, oferta, demanda, pressao, data_aneel, max_mw=None,
                modo="relativa"):
    """Mapa folium. Com max_mw (o máximo da base) a escala de cor fica fixa, para a
    mesma cor valer o mesmo MW em todos os cenários."""
    cenario = max_mw is not None
    max_mw = max_mw or oferta["mw"].max()
    origem = "cenário" if cenario else "estimativa"
    cor_de = LinearColormap(VERDES, vmin=0, vmax=max_mw)
    # No simulador o quadro é estreito: centro a oeste para a legenda cobrir menos.
    mapa = folium.Map(location=[-15, -59 if cenario else -53], zoom_start=4, tiles=None)
    folium.TileLayer(ESRI, name="Esri", max_native_zoom=16, control=False,
                     attr=f"Tiles &copy; Esri | Malha: IBGE | ANEEL SIGA {data_aneel}"
                     ).add_to(mapa)

    for f in malha["features"]:
        p = f["properties"]
        p["uf"], p["nome"] = ESTADOS[p["codarea"]]
        o = oferta.loc[p["uf"]]
        p["total"] = f"{num(o.mw, 1)} MW"
        for fonte in ("hidro", "eolica", "solar", "biomassa"):
            p[fonte] = f"{num(o[fonte], 1)} MW"
        p["dcs"] = f"{faixa(demanda[p['uf']])[0]} ({origem})"

    estados = folium.GeoJson(
        malha,
        style_function=lambda f: {
            "fillColor": cor_de(oferta.at[f["properties"]["uf"], "mw"]),
            "fillOpacity": 0.9, "color": "#777777", "weight": 0.8},
        highlight_function=lambda f: {"weight": 2.5, "color": "#222222"})
    folium.GeoJsonTooltip(
        fields=["nome", "total", "hidro", "eolica", "solar", "biomassa", "dcs"],
        aliases=["Estado:", "Renovável:", "Hidráulica:", "Eólica:", "Solar:",
                 "Biomassa:", "Data centers:"], sticky=True).add_to(estados)
    estados.add_to(mapa)

    # Contornos numa camada própria, para os vizinhos não passarem por cima.
    altas = [f for f in malha["features"] if pressao[f["properties"]["uf"]]["alta"]]
    if altas:
        folium.GeoJson(
            {"type": "FeatureCollection", "features": altas}, interactive=False,
            style_function=lambda f: {"fill": False, "color": COR_ALTA, "weight": 3.5},
        ).add_to(mapa)

    for f in sorted(malha["features"], key=lambda f: -demanda[f["properties"]["uf"]]):
        p = f["properties"]
        rotulo, r = faixa(demanda[p["uf"]])
        folium.CircleMarker(
            centro(f["geometry"]), radius=r, fill=True,
            # A bolha também ganha o contorno: no DF ela cobre o estado inteiro.
            color=COR_ALTA if pressao[p["uf"]]["alta"] else "white",
            weight=3 if pressao[p["uf"]]["alta"] else 1.5,
            fill_color=COR_BOLHA, fill_opacity=0.8,
            tooltip=(f"<b>{p['nome']}</b><br>Data centers: {rotulo} ({origem})<br>"
                     f"Energia renovável: {p['total']}"
                     + ("<br><b>Alta pressão</b>" if pressao[p["uf"]]["alta"] else "")),
        ).add_to(mapa)

    raiz = mapa.get_root()
    raiz.html.add_child(folium.Element(
        painel(max_mw, saturado=oferta["mw"].max() > max_mw * 1.0001, cenario=cenario,
               modo=modo)))
    raiz.title = "Data centers (estimativa) x energia renovável por estado"
    return mapa


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        demanda = validar_demanda()
        op = carregar_operacao()
        malha = carregar_malha()
    except (requests.RequestException, ValueError) as e:
        sys.exit(f"ERRO: {e}")
    oferta = renovavel_por_uf(op)
    if set(oferta.index) != set(demanda):
        sys.exit("ERRO: a oferta não cobre exatamente as 27 UFs.")

    pressao = calcular_pressao(oferta["mw"].to_dict(), demanda)
    montar_mapa(malha, oferta, demanda, pressao,
                op["DatGeracaoConjuntoDados"].iloc[0]).save(str(SAIDA))

    print("\nUF  DCs (estim.)  MW renov.  DC/1.000 MW")
    for uf, x in sorted(pressao.items(), key=lambda x: -x[1]["razao"]):
        print(f"{uf}{demanda[uf]:>14}{num(oferta.at[uf, 'mw']):>11}{num(x['razao'], 1):>13}"
              f"{'  <- alta pressão' if x['alta'] else ''}")
    print(f"\nTotal estimado: {sum(demanda.values())}\n-> {SAIDA}")


if __name__ == "__main__":
    main()
