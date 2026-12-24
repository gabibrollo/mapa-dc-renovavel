"""Camada de OFERTA: potência renovável em operação por estado (ANEEL SIGA).

Uso: python oferta.py              usa a cópia local, se existir
     python oferta.py --atualizar  baixa de novo da ANEEL
"""
import re
import sys
from pathlib import Path

import pandas as pd
import requests

# Portal de dados abertos da ANEEL, conjunto "SIGA", arquivo CSV diário.
# Página: https://dadosabertos.aneel.gov.br/dataset/siga-sistema-de-informacoes-de-geracao-da-aneel
URL = ("https://dadosabertos.aneel.gov.br/dataset/6d90b77c-c5f5-4d81-bdec-7bc619494bb9"
       "/resource/2f65a1b0-19b8-4360-8238-b34ab4693d55/download/"
       "siga-empreendimentos-geracao-diario.csv")
ARQUIVO = Path(__file__).parent / "dados" / "siga.csv"

# Origem do combustível no SIGA -> nome da coluna. Usamos a origem, não a sigla,
# porque UTE (térmica) inclui tanto biomassa quanto gás, carvão e óleo.
RENOVAVEIS = {"Hídrica": "hidro", "Eólica": "eolica", "Solar": "solar",
              "Biomassa": "biomassa"}
NAO_RENOVAVEIS = {"Fóssil", "Nuclear"}

COLUNAS = ["DatGeracaoConjuntoDados", "CodCEG", "SigUFPrincipal", "DscFaseUsina",
           "DscOrigemCombustivel", "MdaPotenciaFiscalizadaKw", "DscMuninicpios"]


def baixar():
    r = requests.get(URL, timeout=60)
    r.raise_for_status()
    if b"SigUFPrincipal" not in r.content[:2000]:
        raise ValueError("a ANEEL respondeu algo que não é o CSV do SIGA")
    ARQUIVO.parent.mkdir(exist_ok=True)
    ARQUIVO.write_bytes(r.content)


def carregar_operacao(atualizar=False):
    """Usinas em operação, sem duplicatas, com a potência fiscalizada em MW."""
    if atualizar or not ARQUIVO.exists():
        baixar()
    df = pd.read_csv(ARQUIVO, sep=";", encoding="utf-8-sig", dtype=str,
                     usecols=COLUNAS)
    df = df[df["DscFaseUsina"] == "Operação"]
    # O CEG identifica a usina; algumas aparecem em duas linhas idênticas em MW.
    df = df.drop_duplicates("CodCEG").copy()

    # Uma categoria nova não pode sumir da conta em silêncio.
    novas = set(df["DscOrigemCombustivel"]) - set(RENOVAVEIS) - NAO_RENOVAVEIS
    if novas:
        raise ValueError(f"origem de combustível não classificada: {novas}")

    # Vem em kW com vírgula decimal ("1400,00"). Formato inesperado gera erro.
    df["mw"] = pd.to_numeric(
        df["MdaPotenciaFiscalizadaKw"].str.replace(",", ".")) / 1000
    df["fonte"] = df["DscOrigemCombustivel"].map(RENOVAVEIS)
    return df


def renovavel_por_uf(operacao):
    """Tabela UF -> MW renovável, nº de usinas e MW por fonte, ordenada por MW."""
    ren = operacao[operacao["fonte"].notna()]
    tabela = ren.groupby("SigUFPrincipal").agg(
        mw=("mw", "sum"), usinas=("mw", "size"),
        usinas_1mw=("mw", lambda s: int((s >= 1).sum())))
    por_fonte = ren.pivot_table(index="SigUFPrincipal", columns="fonte", values="mw",
                                aggfunc="sum", fill_value=0)
    tabela = tabela.join(por_fonte[list(RENOVAVEIS.values())])
    return tabela.sort_values("mw", ascending=False).rename_axis("UF")


def num(v, casas=0):
    """1234.5 -> 1.234,5"""
    return f"{v:,.{casas}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        op = carregar_operacao(atualizar="--atualizar" in sys.argv[1:])
    except (requests.RequestException, ValueError) as e:
        sys.exit(f"ERRO: {e}")
    t = renovavel_por_uf(op)

    print(f"ANEEL SIGA, dados de {op['DatGeracaoConjuntoDados'].iloc[0]}. "
          "Potência fiscalizada (MW), usinas em operação\n")
    print(f"{'UF':3}{'MW renov.':>12}{'usinas':>9}{'>= 1 MW':>9} |"
          f"{'hidro':>9}{'eólica':>9}{'solar':>9}{'biomassa':>9}")
    for uf, r in t.iterrows():
        print(f"{uf:3}{num(r.mw, 1):>12}{num(r.usinas):>9}{num(r.usinas_1mw):>9} |"
              f"{num(r.hidro):>9}{num(r.eolica):>9}{num(r.solar):>9}{num(r.biomassa):>9}")

    total, ren = op["mw"].sum(), t["mw"].sum()
    print(f"\nTOTAL NACIONAL: {num(total / 1000, 1)} GW em {num(len(op))} usinas")
    print(f"RENOVÁVEL:      {num(ren / 1000, 1)} GW ({num(100 * ren / total, 1)}%) "
          f"em {num(t['usinas'].sum())} usinas, {len(t)} UFs")
    print("TOP 5:          " + ", ".join(f"{uf} {num(v / 1000, 1)} GW"
                                         for uf, v in t["mw"].head(5).items()))

    # Usinas de divisa: a ANEEL atribui todo o MW a uma única UF principal.
    r = op[op["fonte"].notna()]
    n_ufs = r["DscMuninicpios"].map(
        lambda s: len(set(re.findall(r"- ([A-Z]{2})(?=,|$)", str(s).strip()))))
    divisa = r.loc[n_ufs > 1, "mw"]
    print(f"EM DIVISA:      {num(divisa.sum() / 1000, 1)} GW em {len(divisa)} usinas "
          "ficam em mais de um estado, mas contam só na UF principal")


if __name__ == "__main__":
    main()
