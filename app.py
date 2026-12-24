"""Simulador de cenários: data centers x energia renovável por estado.

Abrir: python -m streamlit run app.py
Os sliders recalculam tudo localmente; só "Gerar leitura do cenário" chama a IA.
"""
import json
import math
import os

import streamlit as st
from dotenv import dotenv_values

import mapa
from oferta import carregar_operacao, num, renovavel_por_uf

MODELO = "claude-opus-5-6"
AVISO = ("**CENÁRIO HIPOTÉTICO — não é previsão.** Demanda base é estimativa de POC. "
         "Mostra proximidade, não disponibilidade.")
REGIOES = {
    "Norte": ["AC", "AM", "AP", "PA", "RO", "RR", "TO"],
    "Nordeste": ["AL", "BA", "CE", "MA", "PB", "PE", "PI", "RN", "SE"],
    "Centro-Oeste": ["DF", "GO", "MS", "MT"],
    "Sudeste": ["ES", "MG", "RJ", "SP"],
    "Sul": ["PR", "RS", "SC"],
}
NOMES = dict(mapa.ESTADOS.values())
MODOS = {"relativa": "Relativa (vs. pares)", "absoluta": "Absoluta (suficiência local)"}
CONDICOES = {
    "demanda_alta": f"demanda acima de {mapa.DEMANDA_MINIMA_PRESSAO} data centers",
    "oferta_baixa": "oferta renovável abaixo da mediana das UFs",
    "acima_media": "razão acima da média nacional",
    "acima_corte": (f"razão acima do corte fixo de {mapa.CORTE_ABSOLUTO} data centers "
                    "por 1.000 MW"),
}
NOTA_MODO = {
    "relativa": "Mediana e média são recalculadas em cada cenário. Um estado pode mudar "
                "porque os outros mudaram, e crescer a renovável igual em todo o país "
                "quase não altera o resultado.",
    "absoluta": "O corte não muda entre cenários: se a renovável do estado cresce, a "
                "pressão dele cai. O corte é um julgamento desta POC, não um dado, e "
                "conta data centers, não o consumo de energia deles.",
}

INSTRUCOES = """Você escreve uma leitura executiva curta, em português do Brasil, de um \
cenário hipotético que cruza data centers e energia renovável por estado.

Use somente os números e fatos do JSON recebido. Não traga dados externos, não calcule \
números novos e não explique causas que não estejam nos dados (por exemplo, política, \
clima ou empresas). Quem está em alta pressão, quem entrou e quem saiu já vem decidido \
no JSON; não reclassifique.

Como interpretar:
{interpretacao}
- A demanda base é estimativa de POC; a oferta base é dado da ANEEL. Trate a demanda \
sempre como aproximada ("cerca de").
- MW é capacidade instalada, e a rede é interligada: alta pressão indica pouca oferta \
local, não falta de energia.

Escreva de 120 a 180 palavras, em texto corrido, sem títulos: primeiro diga qual modo de \
pressão está ativo e o que ele mede, depois os estados em alta pressão e por quê, em \
seguida o que mudou em relação à base e por quê, e por fim uma frase lembrando que é um \
cenário hipotético, não uma previsão."""
INTERPRETACAO = {
    "relativa": "- O modo ativo é a pressão RELATIVA: mostra quem está pior que os outros "
                "estados, comparando cada um com a mediana e a média do próprio cenário. "
                "Um estado pode mudar porque os outros mudaram. Não conclua nada sobre a "
                "energia ser ou não suficiente.",
    "absoluta": "- O modo ativo é a pressão ABSOLUTA: mostra demanda alta frente à "
                "capacidade renovável do próprio estado, usando um corte fixo. Descreva "
                "cada estado frente ao corte, sem compará-lo com média ou mediana. Diga "
                "que o corte é um julgamento da POC, não um dado oficial.",
}


# ------------------------------------------------------------------ cálculo ----
@st.cache_data(show_spinner="Carregando a base (só na primeira vez)...")
def carregar_base():
    op = carregar_operacao()
    return (renovavel_por_uf(op), mapa.validar_demanda(), mapa.carregar_malha(),
            op["DatGeracaoConjuntoDados"].iloc[0])


def aplicar_cenario(oferta, demanda, cresc_dc, cresc_mw):
    """Aplica os percentuais de cada região. Data centers são inteiros, mínimo 1."""
    fator_dc = {uf: 1 + cresc_dc[r] / 100 for r, ufs in REGIOES.items() for uf in ufs}
    fator_mw = {uf: 1 + cresc_mw[r] / 100 for r, ufs in REGIOES.items() for uf in ufs}
    nova_demanda = {uf: max(1, math.floor(n * fator_dc[uf] + 0.5))
                    for uf, n in demanda.items()}
    nova_oferta = oferta.copy()
    for col in ("mw", "hidro", "eolica", "solar", "biomassa"):
        nova_oferta[col] = oferta[col] * oferta.index.map(fator_mw)
    return nova_oferta, nova_demanda


def comparar(base, cenario):
    """(entraram, saíram), cada um {UF: [condições que mudaram]}."""
    def mudou(uf):
        antes, depois = base[uf]["condicoes"], cenario[uf]["condicoes"]
        return [f"{CONDICOES[c]} ({'passou a valer' if depois[c] else 'deixou de valer'})"
                for c in antes if antes[c] != depois[c]]
    entraram = {uf: mudou(uf) for uf in base if cenario[uf]["alta"] and not base[uf]["alta"]}
    sairam = {uf: mudou(uf) for uf in base if base[uf]["alta"] and not cenario[uf]["alta"]}
    return entraram, sairam


# ----------------------------------------------------------------------- IA ----
def chave_api():
    """Chave do .env/ambiente ou de st.secrets; None se não houver."""
    # Lido a cada clique: preencher o .env vale sem reiniciar o app.
    chave = (dotenv_values(mapa.PASTA / ".env").get("ANTHROPIC_API_KEY")
             or os.environ.get("ANTHROPIC_API_KEY"))
    if chave:
        return chave.strip()
    try:
        return st.secrets.get("ANTHROPIC_API_KEY")
    except FileNotFoundError:  # não há secrets.toml
        return None


def gerar_leitura(dados, modo):
    """Texto executivo sobre os números já calculados. Levanta RuntimeError."""
    chave = chave_api()
    if not chave:
        raise RuntimeError("Falta a chave: preencha ANTHROPIC_API_KEY no arquivo .env "
                           "e salve. O simulador funciona sem ela.")
    import anthropic  # demora a carregar; só é preciso ao gerar a leitura
    try:
        r = anthropic.Anthropic(api_key=chave, timeout=90).beta.messages.create(
            model=MODELO, max_tokens=16000,
            system=INSTRUCOES.format(interpretacao=INTERPRETACAO[modo]),
            output_config={"effort": "medium"},
            # Se o modelo recusar, a API tenta outro na mesma chamada.
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[{"role": "user",
                       "content": json.dumps(dados, ensure_ascii=False)}])
    except anthropic.AuthenticationError:
        raise RuntimeError("A chave da API foi recusada. Confira o .env.") from None
    except anthropic.RateLimitError:
        raise RuntimeError("Limite de uso atingido. Tente de novo em instantes.") from None
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"A API respondeu com erro {e.status_code}: {e.message}") from None
    except anthropic.APIConnectionError:
        raise RuntimeError("Sem conexão com a API da IA.") from None
    texto = "".join(b.text for b in r.content if b.type == "text").strip()
    if r.stop_reason != "end_turn" or not texto:
        raise RuntimeError(f"A IA não concluiu o texto (motivo: {r.stop_reason}).")
    return texto


def dados_para_ia(modo, cresc_dc, cresc_mw, base, cenario, entraram, sairam):
    """Só o que a IA pode citar, já calculado e arredondado."""
    def linha(uf):
        return {"estado": NOMES[uf],
                "data_centers_base_estimativa": base["demanda"][uf],
                "data_centers_cenario": cenario["demanda"][uf],
                "mw_renovavel_base": round(base["oferta"].at[uf, "mw"]),
                "mw_renovavel_cenario": round(cenario["oferta"].at[uf, "mw"]),
                "data_centers_por_1000_mw_cenario": round(cenario["pressao"][uf]["razao"], 1),
                "alta_pressao_base": base["pressao"][uf]["alta"],
                "alta_pressao_cenario": cenario["pressao"][uf]["alta"]}
    if modo == "relativa":
        mw = cenario["oferta"]["mw"]
        regua = {"mediana_mw_cenario": round(mw.median()),
                 "media_nacional_data_centers_por_1000_mw_cenario": round(
                     sum(cenario["demanda"].values()) / (mw.sum() / 1000), 1)}
    else:
        regua = {"corte_fixo_data_centers_por_1000_mw": mapa.CORTE_ABSOLUTO,
                 "origem_do_corte": "julgamento da POC, não é dado oficial"}
    condicoes = next(iter(cenario["pressao"].values()))["condicoes"]
    return {
        "modo_de_pressao": mapa.EXPLICACAO[modo],
        "crescimento_por_regiao_pct": {
            r: {"data_centers": cresc_dc[r], "energia_renovavel": cresc_mw[r]}
            for r in REGIOES},
        "regra_alta_pressao_todas_as_condicoes": [CONDICOES[c] for c in condicoes],
        **regua,
        "entraram_em_alta_pressao": {NOMES[u]: c for u, c in entraram.items()},
        "sairam_da_alta_pressao": {NOMES[u]: c for u, c in sairam.items()},
        "estados": [linha(uf) for uf in sorted(
            cenario["pressao"], key=lambda u: -cenario["pressao"][u]["razao"])],
    }


# --------------------------------------------------------------------- tela ----
def zerar():
    for r in REGIOES:
        st.session_state[f"dc_{r}"] = st.session_state[f"mw_{r}"] = 0


def lista_mudancas(titulo, mudancas):
    st.markdown(f"**{titulo}**")
    if not mudancas:
        st.caption("Nenhum estado")
    for uf, motivos in mudancas.items():
        st.markdown(f"- **{NOMES[uf]}**: {'; '.join(motivos)}")


def main():
    st.set_page_config("Simulador: data centers x renovável", layout="wide")
    st.title("Simulador de cenários: data centers x energia renovável")
    st.warning(AVISO)
    st.session_state.setdefault("leituras", {})

    try:
        oferta, demanda, malha, data_aneel = carregar_base()
    except Exception as e:  # rede ou base inválida: sem base não há app
        st.error(f"Não foi possível carregar a base: {e}")
        st.stop()

    cresc_dc, cresc_mw = {}, {}
    with st.sidebar:
        st.header("Crescimento por região")
        st.button("Voltar ao cenário base", on_click=zerar, width="stretch")
        for r in REGIOES:
            st.subheader(r)
            cresc_dc[r] = st.slider("Crescimento de data centers (%)", -50, 300, 0, 10,
                                    key=f"dc_{r}")
            cresc_mw[r] = st.slider("Crescimento de energia renovável (%)", -50, 300, 0,
                                    10, key=f"mw_{r}")

    modo = st.radio("Pressão:", list(MODOS), format_func=MODOS.get, horizontal=True,
                    key="modo")
    st.markdown(f"**{mapa.EXPLICACAO[modo]}**")

    # A base usa o mesmo modo, para "entrou/saiu" refletir só o cenário.
    base = {"oferta": oferta, "demanda": demanda,
            "pressao": mapa.calcular_pressao(oferta["mw"].to_dict(), demanda, modo)}
    nova_oferta, nova_demanda = aplicar_cenario(oferta, demanda, cresc_dc, cresc_mw)
    cenario = {"oferta": nova_oferta, "demanda": nova_demanda,
               "pressao": mapa.calcular_pressao(nova_oferta["mw"].to_dict(), nova_demanda,
                                                modo)}
    entraram, sairam = comparar(base["pressao"], cenario["pressao"])
    altas = [uf for uf, x in cenario["pressao"].items() if x["alta"]]

    col_mapa, col_texto = st.columns([7, 3])
    with col_mapa:
        m = mapa.montar_mapa(malha, nova_oferta, nova_demanda, cenario["pressao"],
                             data_aneel, max_mw=oferta["mw"].max(), modo=modo)
        st.iframe(m.get_root().render(), height=680)

    with col_texto:
        st.subheader(f"Alta pressão {modo}")
        st.markdown(", ".join(NOMES[uf] for uf in altas) or "Nenhum estado")
        lista_mudancas("Entraram (vs. base)", entraram)
        lista_mudancas("Saíram (vs. base)", sairam)
        st.caption(NOTA_MODO[modo])

        st.subheader("Leitura do cenário")
        # A leitura fica presa ao cenário que a gerou, para nunca descrever outro
        # (nem outro modo).
        assinatura = json.dumps([modo, cresc_dc, cresc_mw])
        if st.button("Gerar leitura do cenário", type="primary", width="stretch"):
            try:
                with st.spinner("A IA está lendo a tabela..."):
                    st.session_state.leituras[assinatura] = gerar_leitura(dados_para_ia(
                        modo, cresc_dc, cresc_mw, base, cenario, entraram, sairam), modo)
            except RuntimeError as e:
                st.error(str(e))
        if assinatura in st.session_state.leituras:
            st.markdown(st.session_state.leituras[assinatura].replace("$", "\\$"))
            st.caption("Texto gerado por IA a partir da tabela abaixo. " + AVISO)
        elif st.session_state.leituras:
            st.caption("O cenário ou o modo mudou. Gere uma nova leitura.")

    with st.expander("Tabela do cenário"):
        st.caption("Data centers: valores aproximados. MW base: ANEEL/SIGA.")
        st.dataframe([{
            "Estado": NOMES[uf], "Data centers (base, estimativa)": demanda[uf],
            "Data centers (cenário)": nova_demanda[uf],
            "MW renovável (base)": num(oferta.at[uf, "mw"]),
            "MW renovável (cenário)": num(nova_oferta.at[uf, "mw"]),
            "Data centers por 1.000 MW": num(cenario["pressao"][uf]["razao"], 1),
            "Alta pressão": "sim" if cenario["pressao"][uf]["alta"] else "",
        } for uf in sorted(NOMES, key=lambda u: -cenario["pressao"][u]["razao"])],
            hide_index=True)


if __name__ == "__main__":
    main()
