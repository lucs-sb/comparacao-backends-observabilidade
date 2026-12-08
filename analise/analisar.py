"""Análise dos resultados: tabelas com teste estatístico e figuras para a monografia.

Uso, a partir da raiz do repositório:
    python3 analise/analisar.py [resultados] [--saida analise]

Lê o resumo.json de cada execução dos cinco experimentos e gera:

- analise/tabelas/*.tex: o ambiente tabular de cada tabela, no formato do pacote booktabs,
  pronto para entrar no ambiente table da monografia;
- analise/tabelas/*.csv: os mesmos números, sem formatação, para conferência;
- analise/figuras/*.pdf: as figuras, vetoriais, na largura da área de texto;
- analise/tabelas/verificacao.csv: as execuções que merecem atenção antes da análise.

A unidade de análise é a execução. Em cada par, a primeira ferramenta é a referência: Loki,
Prometheus e Jaeger. O experimento foi executado em blocos aleatorizados: o bloco n tem a
repetição n de todas as combinações, então a repetição n da referência e a da comparada
formam um par. As duas ferramentas são comparadas pelo teste de Wilcoxon dos postos
sinalizados, bilateral, sobre as diferenças de cada par, com nível de significância de 5%. O
p-valor é exato: os sinais das diferenças são permutados em todas as combinações possíveis,
o que vale também com empates, e as diferenças nulas ficam de fora. Com 10 pares, o menor
p-valor possível é 2/1024, cerca de 0,002. Não há correção para comparações múltiplas. O
tamanho do efeito é a razão de Hodges-Lehmann pareada: em cada bloco, a ferramenta
comparada dividida pela referência, resumida pelo estimador de Hodges-Lehmann sobre o
logaritmo dessas divisões. Uma razão de 2 significa que a comparada teve o dobro do valor da
referência. O intervalo de confiança de 95% da razão é exato, tirado da distribuição do
próprio teste de Wilcoxon, sem sorteio. A figura resumo.pdf reúne as principais razões de
todos os experimentos.

Também gera a tabela de custos (finops), com os preços da AWS definidos abaixo, e, quando
existe resultados/infraestrutura/cloudwatch.csv, a tabela de uso da infraestrutura durante
as saturações (infraestrutura).

Requer as bibliotecas de requirements-analise.txt. Para testar sem os resultados reais, gere
dados simulados com analise/simular.py.
"""
import argparse
import csv
import itertools
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")   # gera arquivos sem precisar de tela
import matplotlib.pyplot as plt   # noqa: E402
import numpy as np   # noqa: E402
from matplotlib.ticker import FuncFormatter, LogLocator   # noqa: E402

# ---------------------------------------------------------------- definições

# ordem dos pares nas figuras e, em cada par, a referência primeiro
PARES = {"logs": ("loki", "elasticsearch"),
         "metricas": ("prometheus", "victoriametrics"),
         "traces": ("jaeger", "zipkin")}
NOME_PAR = {"logs": "Logs", "metricas": "Métricas", "traces": "Traces"}
NOME = {"loki": "Loki", "elasticsearch": "Elasticsearch", "prometheus": "Prometheus",
        "victoriametrics": "VictoriaMetrics", "jaeger": "Jaeger", "zipkin": "Zipkin"}
ITEM = {"logs": "logs/s", "metricas": "amostras/s", "traces": "spans/s"}
# a referência de cada par em azul e a comparada em laranja, em todas as figuras
COR = {"referencia": "#2a78d6", "comparada": "#eb6834"}
CINZA = "#52514e"
NIVEIS = (25, 50, 75)
PATAMARES = (("100mil", 100_000), ("500mil", 500_000), ("1milhao", 1_000_000))
NOME_PATAMAR = {100_000: "100 mil", 500_000: "500 mil", 1_000_000: "1 milhão"}
CONSULTAS = {"logs": (("filtro_rotulo", "Filtro por rótulo"),
                      ("busca_textual", "Busca textual")),
             "traces": (("busca_servico", "Serviço"),
                        ("busca_atributo", "Atributo"),
                        ("busca_identificador", "Identificador"))}
ALFA = 0.05
RESUMO = []              # comparações escolhidas para a figura-resumo
AVISOS = []              # comparações com blocos faltando, listadas no fim da análise
BLOCOS = 10              # repetições esperadas de cada combinação
LARGURA = 6.3   # polegadas, cerca de 16 cm, a largura da área de texto

# Preços sob demanda da AWS em us-east-1, consultados em dezembro de 2026, e capacidade das
# instâncias. A instância 3 é dedicada ao backend, e a 2, ao Collector e à Demo.
INSTANCIAS = {"backend": {"tipo": "m7a.xlarge", "preco_hora": 0.23184, "vcpus": 4,
                          "memoria_mib": 16 * 1024},
              "collector": {"tipo": "m7a.2xlarge", "preco_hora": 0.46368, "vcpus": 8,
                            "memoria_mib": 32 * 1024}}
PRECO_GP3 = 0.08   # dólares por GiB por mês de volume gp3
BILHAO = 1e9       # os custos são dados por bilhão de itens

# Limites da infraestrutura nas saturações: o volume gp3 no padrão e a banda de EBS da
# m7a.xlarge sem rajada. As métricas do CloudWatch são médias de 5 minutos.
LIMITE_GP3_MIB_S = 125
LIMITE_GP3_IOPS = 3000
# A banda de EBS da m7a.xlarge sem rajada é de 1.250 Mbps (cerca de 149 MiB/s) e 6.000 IOPS,
# acima dos limites do gp3, então é o gp3 que limita o disco. A banda da instância fica
# conferida pelos saldos de rajada (EBSByteBalance% e EBSIOBalance%), que ficam no CSV.
LIMITE_REDE_MIB_S = 1.562e9 / 8 / 2**20   # banda base de rede da m7a.xlarge
PERIODO_CLOUDWATCH = 300
# Papel de cada instância, pela numeração da monografia: 1 é a de carga e controle, 2 a do
# Collector e da Demo e 3 a dos backends. No cloudwatch.csv, cada instância é reconhecida
# pelo papel contido no nome dado na exportação, como 3-backends, e não pelo número, porque
# a exportação do experimento usou a numeração antiga do repositório (1-backends).
PAPEIS_CLOUDWATCH = {1: "orquestrador", 2: "collector", 3: "backends"}


def cor(ferramenta):
    """Cor da ferramenta: azul para a referência do par e laranja para a comparada."""
    for referencia, comparada in PARES.values():
        if ferramenta == referencia:
            return COR["referencia"]
        if ferramenta == comparada:
            return COR["comparada"]
    raise KeyError(ferramenta)


# ---------------------------------------------------------------- formatação brasileira

def numero(valor, casas=1):
    """Número com vírgula decimal e ponto nos milhares, como 1.234,5."""
    if valor is None or (isinstance(valor, float) and np.isnan(valor)):
        return "--"
    texto = f"{valor:,.{casas}f}"
    return texto.replace(",", "X").replace(".", ",").replace("X", ".")


def valor_p(p):
    """p-valor com três casas, ou < 0,001, no formato do LaTeX."""
    return "$<$ 0,001" if p < 0.001 else numero(p, 3)


def latex(texto):
    """Escapa os caracteres que o LaTeX interpretaria, como o sinal de porcentagem."""
    return texto.replace("%", "\\%")


def _marca(x, _):
    """Número de uma marca de eixo, com vírgula decimal e ponto nos milhares."""
    if float(x).is_integer():
        return numero(x, 0)
    return f"{x:.4g}".replace(".", ",")


def eixo_brasileiro(eixo, x=True):
    """Troca o ponto decimal por vírgula nos números dos eixos.

    Com x falso, só o eixo vertical muda, porque o horizontal tem nomes, e não números.
    """
    if x:
        eixo.xaxis.set_major_formatter(FuncFormatter(_marca))
    eixo.yaxis.set_major_formatter(FuncFormatter(_marca))


def estilo():
    """Estilo das figuras: fonte com serifa, traços finos e grade discreta."""
    plt.rcParams.update({
        "font.family": "serif",
        "font.serif": ["Times New Roman", "Times", "Liberation Serif", "DejaVu Serif"],
        "mathtext.fontset": "stix",
        "font.size": 9, "axes.titlesize": 9, "axes.labelsize": 9,
        "xtick.labelsize": 8, "ytick.labelsize": 8, "legend.fontsize": 8,
        "axes.linewidth": 0.6, "axes.edgecolor": CINZA,
        "xtick.color": CINZA, "ytick.color": CINZA,
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "axes.grid.axis": "y",
        "grid.color": "#e3e2de", "grid.linewidth": 0.5,
        "legend.frameon": False, "lines.linewidth": 1.4,
        "pdf.fonttype": 42,   # fontes embutidas como texto, e não como contornos
        "savefig.bbox": "tight", "savefig.pad_inches": 0.03,
    })


# ---------------------------------------------------------------- leitura

def carregar(raiz):
    """Todos os resumos, agrupados por experimento.

    Cada item traz a pasta da execução e o conteúdo do resumo.json. Só as pastas dos cinco
    experimentos são lidas, e as que começam com _ (falhas e execuções descartadas) ficam de
    fora.
    """
    execucoes = {}
    for arquivo in sorted(arquivo for experimento in ESPERADO
                          for arquivo in Path(raiz).glob(f"{experimento}/*/*/*/rep*/resumo.json")):
        if any(parte.startswith("_") for parte in arquivo.parts):
            continue
        resumo = json.loads(arquivo.read_text())
        e = resumo["execucao"]
        execucoes.setdefault(e["experimento"], []).append({"pasta": arquivo.parent, **resumo})
    # cada combinação tem uma única execução por repetição. Duas com a mesma chave fariam
    # uma sobrescrever a outra no pareamento, então a análise para
    vistas = {}
    for lista in execucoes.values():
        for r in lista:
            e = r["execucao"]
            chave = (e["experimento"], e["ferramenta"], e["condicao"], e["repeticao"])
            if chave in vistas:
                sys.exit(f"execução repetida {chave}: {vistas[chave]} e {r['pasta']}")
            vistas[chave] = r["pasta"]
    return execucoes


def filtrar(execucoes, ferramenta, condicao=None):
    """Execuções de uma ferramenta, opcionalmente numa condição, em ordem de repetição."""
    return sorted((r for r in execucoes if r["execucao"]["ferramenta"] == ferramenta
                   and (condicao is None or r["execucao"]["condicao"] == condicao)),
                  key=lambda r: r["execucao"]["repeticao"])


def por_repeticao(execucoes, funcao):
    """Valor de cada execução, indexado pela repetição, que é também o número do bloco.

    As execuções em que funcao devolve None ficam de fora. Os valores indexados permitem
    parear a referência e a comparada pelo bloco na comparação.
    """
    valores = {}
    for r in execucoes:
        valor = funcao(r)
        if valor is not None:
            valores[r["execucao"]["repeticao"]] = valor
    return valores


def cpu(resumo, chave="recursos_backend"):
    """CPU somada dos contêineres, em porcentagem de um núcleo.

    No Jaeger e no Zipkin, soma o servidor e o Elasticsearch que guarda os spans.
    """
    return sum(v["cpu_pct"] or 0 for v in resumo.get(chave, {}).values())


def nucleos(resumo, chave="recursos_backend"):
    """CPU somada dos contêineres, em núcleos: 2,5 equivale a dois núcleos e meio."""
    return cpu(resumo, chave) / 100


def memoria(resumo, chave="recursos_backend"):
    """Memória mediana somada dos contêineres, em MiB.

    No Jaeger e no Zipkin, soma as medianas do servidor e do Elasticsearch. A soma das
    medianas não é, em geral, a mediana da soma, mas, recalculada leitura a leitura nos
    arquivos de recursos, a diferença ficou abaixo de 0,5% nas execuções do experimento.
    """
    return sum(v["memoria_mediana_mib"] for v in resumo.get(chave, {}).values())


def disco_por_item(resumo):
    """Bytes em disco por item no cenário realista, ou None se a execução não mediu."""
    return resumo.get("bytes_por_item") or None


def mediana(valores):
    return statistics.median(valores) if valores else float("nan")


def quartis(valores):
    """Primeiro e terceiro quartis, para as faixas das figuras."""
    return tuple(np.percentile(valores, [25, 75])) if valores else (np.nan, np.nan)


# ---------------------------------------------------------------- comparação e tabelas

def distribuicao_postos(n):
    """Probabilidade de cada soma de postos positivos no teste de Wilcoxon com n pares.

    Sem empates, cada um dos 2^n arranjos de sinais tem a mesma probabilidade. A contagem
    das somas é feita por convolução, posto a posto.
    """
    contagem = np.zeros(n * (n + 1) // 2 + 1)
    contagem[0] = 1
    for posto in range(1, n + 1):
        contagem[posto:] = contagem[posto:] + contagem[:-posto].copy()
    return contagem / 2 ** n


def hodges_lehmann(referencia, comparada, confianca=0.95):
    """Razão de Hodges-Lehmann pareada e o seu intervalo de confiança exato.

    referencia e comparada são listas pareadas: a posição i das duas vem do mesmo bloco. Em
    cada bloco, toma o logaritmo da divisão da comparada pela referência. A estimativa é a
    mediana das médias de Walsh, as médias de todos os pares dessas diferenças, incluindo
    cada uma com ela mesma (55 com 10 blocos). O intervalo vai da c-ésima menor à c-ésima
    maior média de Walsh, com c tirado da distribuição exata do teste de Wilcoxon, de modo
    que a cobertura seja de pelo menos 95% (95,1% com 10 blocos). Os três valores voltam
    para a escala de razão pela exponencial. O logaritmo exige valores positivos, e sem
    blocos suficientes para a confiança pedida o intervalo fica vazio.
    """
    a, b = np.asarray(referencia, float), np.asarray(comparada, float)
    vazio = (float("nan"),) * 3
    if not len(a) or (a <= 0).any() or (b <= 0).any():
        return vazio
    diferencas = np.log(b / a)
    n = len(diferencas)
    walsh = np.sort([(diferencas[i] + diferencas[j]) / 2
                     for i in range(n) for j in range(i, n)])
    estimativa = float(np.exp(np.median(walsh)))
    # c é o maior valor com P(soma <= c - 1) <= (1 - confiança) / 2
    acumulada = np.cumsum(distribuicao_postos(n))
    c = int(np.searchsorted(acumulada, (1 - confianca) / 2 + 1e-12, side="right"))
    if c == 0:
        return estimativa, float("nan"), float("nan")
    return estimativa, float(np.exp(walsh[c - 1])), float(np.exp(walsh[len(walsh) - c]))


def wilcoxon_exato(referencia, comparada):
    """p-valor bilateral exato do teste de Wilcoxon dos postos sinalizados.

    As diferenças nulas ficam de fora (o tratamento de Wilcoxon), e os empates recebem o
    posto médio. A distribuição da estatística vem da enumeração de todas as combinações de
    sinais das diferenças restantes, então o p-valor é exato também com empates e não
    depende da versão do SciPy. Com 10 pares, são 1.024 combinações.
    """
    diferencas = [b - a for a, b in zip(referencia, comparada) if b != a]
    if not diferencas:
        return float("nan")
    ordem = sorted(range(len(diferencas)), key=lambda i: abs(diferencas[i]))
    postos = [0.0] * len(diferencas)
    i = 0
    while i < len(ordem):   # posto médio para valores absolutos iguais
        j = i
        while j + 1 < len(ordem) and abs(diferencas[ordem[j + 1]]) == abs(diferencas[ordem[i]]):
            j += 1
        for k in range(i, j + 1):
            postos[ordem[k]] = (i + j) / 2 + 1
        i = j + 1
    total = sum(postos)
    positiva = sum(p for p, d in zip(postos, diferencas) if d > 0)
    observada = min(positiva, total - positiva)
    extremas = sum(1 for sinais in itertools.product((False, True), repeat=len(postos))
                   if min(w := sum(p for p, s in zip(postos, sinais) if s), total - w)
                   <= observada + 1e-9)
    return extremas / 2 ** len(postos)


def comparar(referencia, comparada):
    """Medianas, razão de Hodges-Lehmann com intervalo de 95% e p-valor do Wilcoxon pareado.

    referencia e comparada são dicionários de repetição para valor (por_repeticao). As
    medianas, o teste e o intervalo usam só os blocos presentes nas duas ferramentas.
    """
    blocos = sorted(set(referencia) & set(comparada))
    a = [referencia[k] for k in blocos]
    b = [comparada[k] for k in blocos]
    # as medianas usam os mesmos blocos do teste e do intervalo
    linha = {"mediana_referencia": mediana(a), "mediana_comparada": mediana(b),
             "n_referencia": len(referencia), "n_comparada": len(comparada),
             "n_pares": len(blocos),
             "razao": float("nan"), "ic_inferior": float("nan"), "ic_superior": float("nan"),
             "p": float("nan")}
    if blocos:
        linha["razao"], linha["ic_inferior"], linha["ic_superior"] = hodges_lehmann(a, b)
    # com todas as diferenças nulas, o teste não se aplica
    if len(blocos) >= 2:
        linha["p"] = wilcoxon_exato(a, b)
    return linha


class Tabela:
    """Linhas de comparação entre as ferramentas de cada par, gravadas em CSV e em LaTeX.

    No LaTeX, cada par começa com uma linha com o nome do par e das duas ferramentas, acima
    das colunas das medianas. A da esquerda é a referência (Loki, Prometheus e Jaeger), e a
    da direita, a comparada. A razão de Hodges-Lehmann é a da direita dividida pela da esquerda.
    """

    def __init__(self, nome, coluna_condicao=None, so_condicao=None):
        """nome é o nome dos arquivos, e coluna_condicao o título da coluna de condição.

        so_condicao, quando dada, limita o .tex às linhas dessa condição, sem a coluna de
        condição. O CSV traz sempre todas as linhas.
        """
        self.nome = nome
        self.coluna_condicao = coluna_condicao
        self.so_condicao = so_condicao
        self.linhas = []

    def comparar(self, par, medida, referencia, comparada, condicao="", casas=1, nota="",
                 resumo=None):
        """Acrescenta uma linha comparando as duas ferramentas do par numa medida.

        resumo, quando dado, é o rótulo com que a comparação entra na figura-resumo.
        """
        a, b = PARES[par]
        linha = {"par": par, "comparacao": f"{NOME[b]} / {NOME[a]}", "condicao": condicao,
                 "medida": medida, "casas": casas, "nota": nota,
                 **comparar(referencia, comparada)}
        if linha["n_pares"] < BLOCOS:
            AVISOS.append(f"{self.nome}: {NOME_PAR[par]}, {condicao} {medida} com "
                          f"{linha['n_pares']} pares ({linha['n_referencia']} e "
                          f"{linha['n_comparada']} execuções)")
        self.linhas.append(linha)
        if resumo:
            RESUMO.append({**linha, "rotulo": resumo})

    def gravar(self, pasta):
        """Grava o CSV com os números brutos e o .tex com o ambiente tabular formatado."""
        campos = ["par", "comparacao", "condicao", "medida", "mediana_referencia",
                  "mediana_comparada", "razao", "ic_inferior", "ic_superior", "p",
                  "n_referencia", "n_comparada", "n_pares", "nota"]
        with open(pasta / f"{self.nome}.csv", "w", newline="") as arquivo:
            saida = csv.DictWriter(arquivo, fieldnames=campos, extrasaction="ignore")
            saida.writeheader()
            saida.writerows(self.linhas)

        linhas = [l for l in self.linhas
                  if self.so_condicao is None or l["condicao"] == self.so_condicao]
        condicao = self.coluna_condicao is not None and self.so_condicao is None
        vazias = [""] if condicao else []
        colunas = ("l" if condicao else "") + "l" + "rr" + "c" + "r"
        # a razão é a coluna da direita dividida pela da esquerda, como diz o cabeçalho
        razao_titulo = ("\\shortstack{Razão de Hodges-Lehmann,\\\\direita $\\div$ esquerda\\\\"
                        "(intervalo de 95\\%)}")
        # o espaço entre colunas menor que o padrão (6pt) faz as tabelas caberem em 16 cm
        texto = ["{\\setlength{\\tabcolsep}{3.5pt}", f"\\begin{{tabular}}{{{colunas}}}",
                 "\\toprule",
                 " & ".join(([self.coluna_condicao] if condicao else [])
                            + ["Medida", "\\multicolumn{2}{c}{Mediana}", razao_titulo,
                               "p-valor"]) + " \\\\"]
        anterior_par, anterior_condicao = None, None
        for linha in linhas:
            if linha["par"] != anterior_par:
                # cada par começa com uma linha com o nome do par e das duas ferramentas
                a, b = PARES[linha["par"]]
                texto.append("\\midrule")
                texto.append(" & ".join(vazias + [f"\\textbf{{{NOME_PAR[linha['par']]}}}",
                                                  f"\\textbf{{{NOME[a]}}}",
                                                  f"\\textbf{{{NOME[b]}}}", "", ""])
                             + " \\\\")
                anterior_par, anterior_condicao = linha["par"], None
            significativo = not np.isnan(linha["p"]) and linha["p"] < ALFA
            razao = numero(linha["razao"], 2)
            p = "--" if np.isnan(linha["p"]) else valor_p(linha["p"])
            if significativo:   # resultados significativos em negrito
                razao, p = f"\\textbf{{{razao}}}", f"\\textbf{{{p}}}"
            if not np.isnan(linha["ic_inferior"]):   # o intervalo entre parênteses, após a razão
                razao += (f" ({numero(linha['ic_inferior'], 2)} a "
                          f"{numero(linha['ic_superior'], 2)})")
            medida = latex(linha["medida"]) + (f"\\textsuperscript{{{linha['nota']}}}"
                                               if linha["nota"] else "")
            # a condição só aparece quando muda, para a tabela ficar mais limpa
            celula_condicao = []
            if condicao:
                mudou = linha["condicao"] != anterior_condicao
                celula_condicao = [latex(linha["condicao"]) if mudou else ""]
                anterior_condicao = linha["condicao"]
            celulas = (celula_condicao
                       + [medida, numero(linha["mediana_referencia"], linha["casas"]),
                          numero(linha["mediana_comparada"], linha["casas"]), razao, p])
            texto.append(" & ".join(celulas) + " \\\\")
        texto += ["\\bottomrule", "\\end{tabular}}", ""]
        (pasta / f"{self.nome}.tex").write_text("\n".join(texto))


# ---------------------------------------------------------------- figuras auxiliares

def paineis(linhas, colunas, altura):
    """Figura com a largura do texto e os painéis em grade."""
    figura, eixos = plt.subplots(linhas, colunas, figsize=(LARGURA, altura), squeeze=False)
    return figura, eixos


def caixas(eixo, grupos, posicoes, cores, rotulos=None):
    """Boxplot com os pontos de cada repetição por cima.

    Com 10 repetições, os pontos mostram a distribuição real, e a caixa resume a mediana e
    os quartis. Os valores atípicos não são desenhados à parte, porque já aparecem como pontos.
    """
    sorteio = np.random.default_rng(0)   # deslocamento horizontal fixo entre execuções
    for valores, x, c in zip(grupos, posicoes, cores):
        if not valores:
            continue
        eixo.boxplot([valores], positions=[x], widths=0.5, showfliers=False,
                     medianprops={"color": c, "linewidth": 1.6},
                     boxprops={"color": CINZA, "linewidth": 0.7},
                     whiskerprops={"color": CINZA, "linewidth": 0.7},
                     capprops={"color": CINZA, "linewidth": 0.7})
        deslocamento = sorteio.uniform(-0.12, 0.12, len(valores))
        eixo.scatter(np.full(len(valores), x) + deslocamento, valores, s=14, color=c,
                     edgecolor="white", linewidth=0.6, zorder=3)
    if rotulos:
        eixo.set_xticks(posicoes)
        eixo.set_xticklabels(rotulos)


def legenda_par(eixo, par, abaixo=False):
    """Legenda com as duas ferramentas do par, nas cores delas.

    Com abaixo, a legenda fica sob o eixo, para não cobrir dados que ocupam todo o painel.
    """
    from matplotlib.patches import Patch
    marcas = [Patch(color=cor(f), label=NOME[f]) for f in PARES[par]]
    if abaixo:
        eixo.legend(handles=marcas, loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=2)
    else:
        eixo.legend(handles=marcas, loc="upper left")


def salvar(figura, pasta, nome):
    """Grava a figura em PDF e fecha."""
    figura.tight_layout()
    figura.savefig(pasta / f"{nome}.pdf")
    plt.close(figura)


# ---------------------------------------------------------------- saturação

def limite_inferior(execucoes, ferramentas):
    """Nota "a" quando a maioria das saturações de alguma ferramenta parou antes do backend.

    Isso acontece quando o gerador chegou ao limite (gerador_limitado) ou o Collector
    recusou dados com o backend ainda em dia (recusado). Nesses casos, a vazão máxima é só um
    limite inferior da capacidade do backend.
    """
    for f in ferramentas:
        paradas = [(r.get("saturacao") or {}).get("parada") for r in filtrar(execucoes, f)]
        limitadas = sum(p in ("gerador_limitado", "recusado") for p in paradas)
        if paradas and limitadas > len(paradas) / 2:
            return "a"
    return ""


def ler_degraus(resumo):
    """Taxa pedida e aceita de cada degrau, lidas no degraus.csv da execução."""
    arquivo = resumo["pasta"] / "degraus.csv"
    if not arquivo.exists():
        return []
    with open(arquivo) as f:
        return [(float(l["alvo"]), float(l["aceita"]), l["estado"]) for l in csv.DictReader(f)]


def saturacao(execucoes, figuras, tabelas):
    """Curva de saturação e tabela da vazão máxima."""
    figura, eixos = paineis(1, 3, 2.4)
    tabela = Tabela("saturacao")
    for eixo, (par, ferramentas) in zip(eixos[0], PARES.items()):
        escala, unidade = (1e6, "milhões") if par == "metricas" else (1e3, "mil")
        maximo = 0
        vazoes = {}
        for f in ferramentas:
            vazoes[f] = {}
            for r in filtrar(execucoes, f):
                degraus = ler_degraus(r)
                if degraus:
                    x = [d[0] / escala for d in degraus]
                    y = [d[1] / escala for d in degraus]
                    eixo.plot(x, y, color=cor(f), alpha=0.55, linewidth=0.9, marker="o",
                              markersize=2.5)
                    maximo = max(maximo, *x, *y)
                    # o limite do gerador fica marcado no ponto em que a execução parou
                    if degraus[-1][2] == "gerador_limitado":
                        eixo.plot(x[-1], y[-1], marker="^", color=cor(f), markersize=5,
                                  markeredgecolor="white", markeredgewidth=0.5, zorder=4)
                vazao = (r.get("saturacao") or {}).get("vazao_maxima")
                if vazao is not None:
                    vazoes[f][r["execucao"]["repeticao"]] = vazao
        eixo.plot([0, maximo * 1.05], [0, maximo * 1.05], color=CINZA, linewidth=0.7,
                  linestyle="--", zorder=0)   # diagonal: tudo o que foi pedido foi aceito
        eixo.set_xlim(0, maximo * 1.05)
        eixo.set_ylim(0, maximo * 1.05)
        eixo.set_title(f"{NOME_PAR[par]} ({unidade} de {ITEM[par]})")
        eixo.set_xlabel("Taxa pedida")
        if par == "logs":
            eixo.set_ylabel("Taxa aceita")
        eixo_brasileiro(eixo)
        legenda_par(eixo, par)
        nota = limite_inferior(execucoes, ferramentas)
        tabela.comparar(par, f"Vazão máxima ({ITEM[par]})", vazoes[ferramentas[0]],
                        vazoes[ferramentas[1]], casas=0, nota=nota,
                        resumo="Vazão máxima (maior é melhor)" + (", limite inferior" if nota else ""))
    salvar(figura, figuras, "saturacao_curva")
    tabela.gravar(tabelas)


# ---------------------------------------------------------------- ingestão

def ingestao(execucoes, figuras, tabelas):
    """Linhas de CPU e memória por nível, barras de backend e Collector e a tabela."""
    # no LaTeX, só o nível mais alto: os três níveis estão na figura e no CSV
    tabela = Tabela("ingestao", "Nível", so_condicao=f"{NIVEIS[-1]}%")
    figura, eixos = paineis(2, 3, 4.4)
    for coluna, (par, ferramentas) in enumerate(PARES.items()):
        for linha, (medida, funcao, divisor) in enumerate((("CPU (núcleos)", cpu, 100),
                                                            ("Memória (GiB)", memoria, 1024))):
            eixo = eixos[linha][coluna]
            for f in ferramentas:
                valores = [[funcao(r) / divisor for r in filtrar(execucoes, f, f"{n}pct")]
                           for n in NIVEIS]
                if not any(valores):
                    continue
                meio = [mediana(v) for v in valores]
                baixo, alto = zip(*[quartis(v) for v in valores])
                eixo.plot(NIVEIS, meio, color=cor(f), marker="o", markersize=4, label=NOME[f])
                eixo.fill_between(NIVEIS, baixo, alto, color=cor(f), alpha=0.18, linewidth=0)
            eixo.set_xticks(NIVEIS)
            eixo.set_ylim(bottom=0)
            if linha == 0:
                eixo.set_title(NOME_PAR[par])
                legenda_par(eixo, par)
            else:
                eixo.set_xlabel("Nível de carga (% de S)")
            if coluna == 0:
                eixo.set_ylabel(medida)
            eixo_brasileiro(eixo)
        # tabela: backend em todos os pares e Collector nos pares que passam por ele
        a, b = ferramentas
        for n in NIVEIS:
            ra, rb = filtrar(execucoes, a, f"{n}pct"), filtrar(execucoes, b, f"{n}pct")
            nivel = f"{n}%"
            destaque = n == NIVEIS[-1]   # o nível mais alto entra na figura-resumo
            tabela.comparar(par, "CPU (núcleos)", por_repeticao(ra, nucleos),
                            por_repeticao(rb, nucleos), nivel, casas=2,
                            resumo=destaque and f"CPU do backend, ingestão a {n}%")
            tabela.comparar(par, "Memória (MiB)", por_repeticao(ra, memoria),
                            por_repeticao(rb, memoria), nivel, casas=0,
                            resumo=destaque and f"Memória do backend, ingestão a {n}%")
            if par != "metricas":
                def coletor(r):
                    return nucleos(r, "recursos_collector")

                def somada(r):
                    return nucleos(r) + nucleos(r, "recursos_collector")

                tabela.comparar(par, "CPU do Collector (núcleos)", por_repeticao(ra, coletor),
                                por_repeticao(rb, coletor), nivel, casas=2)
                tabela.comparar(par, "CPU somada (núcleos)", por_repeticao(ra, somada),
                                por_repeticao(rb, somada), nivel, casas=2,
                                resumo=destaque and f"CPU com o Collector, ingestão a {n}%")
    salvar(figura, figuras, "ingestao_recursos")
    tabela.gravar(tabelas)
    ingestao_collector(execucoes, figuras)


def ingestao_collector(execucoes, figuras, nivel=75):
    """Barras empilhadas de backend e Collector no nível mais alto, nos pares com Collector.

    O segmento do Collector leva hachura, para que a divisão seja legível também em
    impressão em preto e branco.
    """
    figura, eixos = paineis(1, 4, 2.3)
    pares = [p for p in PARES if p != "metricas"]
    medidas = (("CPU (núcleos)", cpu, 100), ("Memória (GiB)", memoria, 1024))
    for indice, (par, (medida, funcao, divisor)) in enumerate(
            [(p, m) for p in pares for m in medidas]):
        eixo = eixos[0][indice]
        for x, f in enumerate(PARES[par]):
            rs = filtrar(execucoes, f, f"{nivel}pct")
            if not rs:
                continue
            backend = mediana([funcao(r) / divisor for r in rs])
            coletor = mediana([funcao(r, "recursos_collector") / divisor for r in rs])
            eixo.bar(x, backend, width=0.6, color=cor(f), edgecolor="white", linewidth=1)
            eixo.bar(x, coletor, bottom=backend, width=0.6, color="white", edgecolor=cor(f),
                     hatch="////", linewidth=0.8)
        eixo.set_xticks([0, 1])
        eixo.set_xticklabels([NOME[f] for f in PARES[par]], rotation=15)
        eixo.set_title(f"{NOME_PAR[par]}, {medida}")
        eixo_brasileiro(eixo, x=False)
    from matplotlib.patches import Patch
    figura.legend(handles=[Patch(facecolor=CINZA, label="Backend"),
                           Patch(facecolor="white", edgecolor=CINZA, hatch="////",
                                 label="Collector")],
                  loc="upper center", ncol=2, bbox_to_anchor=(0.5, 1.08))
    salvar(figura, figuras, "ingestao_collector")


# ---------------------------------------------------------------- cardinalidade

def cardinalidade(execucoes, figuras, tabelas):
    """Linhas de CPU e memória por número de séries e a tabela por patamar."""
    tabela = Tabela("cardinalidade", "Séries")
    figura, eixos = paineis(1, 2, 2.4)
    a, b = PARES["metricas"]
    x = [series / 1e3 for _, series in PATAMARES]
    for eixo, (medida, funcao, divisor) in zip(eixos[0], (("CPU (núcleos)", cpu, 100),
                                                           ("Memória (GiB)", memoria, 1024))):
        for f in (a, b):
            valores = [[funcao(r) / divisor for r in filtrar(execucoes, f, nome)]
                       for nome, _ in PATAMARES]
            if not any(valores):
                continue
            baixo, alto = zip(*[quartis(v) for v in valores])
            eixo.plot(x, [mediana(v) for v in valores], color=cor(f), marker="o",
                      markersize=4, label=NOME[f])
            eixo.fill_between(x, baixo, alto, color=cor(f), alpha=0.18, linewidth=0)
        eixo.set_xticks(x)
        eixo.set_xlim(0, 1050)
        eixo.set_ylim(bottom=0)
        eixo.set_xlabel("Séries (mil)")
        eixo.set_ylabel(medida)
        eixo_brasileiro(eixo)
        legenda_par(eixo, "metricas")
    for nome, series in PATAMARES:
        ra, rb = filtrar(execucoes, a, nome), filtrar(execucoes, b, nome)
        rotulo = NOME_PATAMAR[series]
        maior = series == PATAMARES[-1][1]   # o maior patamar entra na figura-resumo
        tabela.comparar("metricas", "CPU (núcleos)", por_repeticao(ra, nucleos),
                        por_repeticao(rb, nucleos), rotulo, casas=2,
                        resumo=maior and f"CPU, cardinalidade de {rotulo}")
        tabela.comparar("metricas", "Memória (MiB)", por_repeticao(ra, memoria),
                        por_repeticao(rb, memoria), rotulo, casas=0,
                        resumo=maior and f"Memória, cardinalidade de {rotulo}")

        # memória por série: quanto cada série ativa custa ao backend
        def por_serie(r, series=series):
            return memoria(r) * 2**20 / series

        tabela.comparar("metricas", "Bytes por série", por_repeticao(ra, por_serie),
                        por_repeticao(rb, por_serie), rotulo, casas=0)
    salvar(figura, figuras, "cardinalidade")
    tabela.gravar(tabelas)


# ---------------------------------------------------------------- cenário realista

def realista(execucoes, figuras, tabelas):
    """Boxplots de CPU e memória, barras de bytes por item e a tabela."""
    tabela = Tabela("realista")
    figura, eixos = paineis(2, 3, 4.4)
    for coluna, (par, ferramentas) in enumerate(PARES.items()):
        for linha, (medida, funcao, divisor) in enumerate((("CPU (núcleos)", cpu, 100),
                                                            ("Memória (GiB)", memoria, 1024))):
            eixo = eixos[linha][coluna]
            grupos = [[funcao(r) / divisor for r in filtrar(execucoes, f)] for f in ferramentas]
            caixas(eixo, grupos, [0, 1], [cor(f) for f in ferramentas],
                   [NOME[f] for f in ferramentas])
            eixo.set_xlim(-0.6, 1.6)
            eixo.set_ylim(bottom=0)
            if linha == 0:
                eixo.set_title(NOME_PAR[par])
            if coluna == 0:
                eixo.set_ylabel(medida)
            eixo_brasileiro(eixo, x=False)
        ra, rb = filtrar(execucoes, ferramentas[0]), filtrar(execucoes, ferramentas[1])
        tabela.comparar(par, "CPU (núcleos)", por_repeticao(ra, nucleos),
                        por_repeticao(rb, nucleos), casas=3, resumo="CPU, cenário realista")
        tabela.comparar(par, "Memória (MiB)", por_repeticao(ra, memoria),
                        por_repeticao(rb, memoria), casas=0, resumo="Memória, cenário realista")
        tabela.comparar(par, "Disco por item (bytes)", por_repeticao(ra, disco_por_item),
                        por_repeticao(rb, disco_por_item), casas=2 if par == "metricas" else 0,
                        resumo="Disco por item, cenário realista")

        # o Collector da Demo converte os dados para o backend avaliado. No par de métricas, o
        # exportador é o mesmo para os dois, e esta linha confere que o custo dele também é
        def coletor_demo(r):
            valor = (r.get("recursos_demo") or {}).get("otel-collector", {}).get("cpu_pct")
            return valor / 100 if valor is not None else None

        tabela.comparar(par, "CPU do Collector (núcleos)", por_repeticao(ra, coletor_demo),
                        por_repeticao(rb, coletor_demo), casas=3)
    salvar(figura, figuras, "realista_recursos")
    tabela.gravar(tabelas)

    # disco por item: barra na mediana e os pontos de cada repetição
    figura, eixos = paineis(1, 3, 2.3)
    for eixo, (par, ferramentas) in zip(eixos[0], PARES.items()):
        sorteio = np.random.default_rng(0)
        for x, f in enumerate(ferramentas):
            valores = [r["bytes_por_item"] for r in filtrar(execucoes, f)
                       if r.get("bytes_por_item")]
            if not valores:
                continue
            eixo.bar(x, mediana(valores), width=0.6, color=cor(f), alpha=0.85,
                     edgecolor="white", linewidth=1)
            eixo.scatter(x + sorteio.uniform(-0.12, 0.12, len(valores)), valores, s=12,
                         color=CINZA, edgecolor="white", linewidth=0.5, zorder=3)
        eixo.set_xticks([0, 1])
        eixo.set_xticklabels([NOME[f] for f in ferramentas])
        eixo.set_title(NOME_PAR[par])
        if par == "logs":
            eixo.set_ylabel("Disco por item (bytes)")
        eixo_brasileiro(eixo, x=False)
    salvar(figura, figuras, "realista_disco")


# ---------------------------------------------------------------- consulta

def consulta(execucoes, figuras, tabelas):
    """Boxplots das medianas por execução de cada consulta e a tabela."""
    tabela = Tabela("consulta", "Consulta")
    figura, eixos = paineis(1, 2, 2.6)
    for eixo, (par, consultas) in zip(eixos[0], CONSULTAS.items()):
        a, b = PARES[par]
        posicoes, rotulos = [], []
        for i, (chave, rotulo) in enumerate(consultas):
            def tempo(r, medida, chave=chave):
                return (r.get("consultas") or {}).get(chave, {}).get(medida)

            grupos = [por_repeticao(filtrar(execucoes, f), lambda r: tempo(r, "mediana_ms"))
                      for f in (a, b)]
            caixas(eixo, [list(g.values()) for g in grupos], [3 * i, 3 * i + 1],
                   [cor(a), cor(b)])
            posicoes.append(3 * i + 0.5)
            rotulos.append(rotulo)
            p95 = [por_repeticao(filtrar(execucoes, f), lambda r: tempo(r, "p95_ms"))
                   for f in (a, b)]
            tabela.comparar(par, "Mediana (ms)", grupos[0], grupos[1], rotulo,
                            resumo=(f"Consulta: {rotulo.lower()}" if par == "logs"
                                    else f"Busca por {rotulo.lower()}"))
            tabela.comparar(par, "Percentil 95 (ms)", p95[0], p95[1], rotulo)
        eixo.set_yscale("log")   # as consultas vão de poucos milissegundos a centenas
        eixo.yaxis.set_major_locator(LogLocator(subs=(1, 2, 5)))   # marcas em 1, 2 e 5
        eixo.set_xticks(posicoes)
        eixo.set_xticklabels(rotulos)
        eixo.set_title(NOME_PAR[par])
        eixo.set_ylabel("Tempo de resposta (ms)")
        eixo_brasileiro(eixo, x=False)
        eixo.yaxis.set_minor_formatter(FuncFormatter(lambda *_: ""))
        legenda_par(eixo, par, abaixo=True)
    salvar(figura, figuras, "consultas")
    tabela.gravar(tabelas)


# ---------------------------------------------------------------- custos (FinOps)

def fracao_dominante(resumo, chave, instancia):
    """Fração da instância ocupada pelos contêineres, pelo recurso dominante.

    É a maior entre a fração da CPU e a da memória, como na alocação por recurso dominante:
    um backend que reserva metade da memória ocupa metade da instância, mesmo usando pouca
    CPU, porque essa memória não pode ser usada por outro serviço.
    """
    dados = INSTANCIAS[instancia]
    return max(cpu(resumo, chave) / (100 * dados["vcpus"]),
               memoria(resumo, chave) / dados["memoria_mib"])


def custo_ingestao(resumo, parte):
    """Custo por bilhão de itens na ingestão, pela fração dominante de cada instância.

    parte é backend, collector ou total. A taxa é a entregue ao backend no nível de carga.
    """
    taxa = (resumo.get("carga") or {}).get("entregue")
    if not taxa:
        return None
    custo_hora = 0.0
    if parte in ("backend", "total"):
        custo_hora += (fracao_dominante(resumo, "recursos_backend", "backend")
                       * INSTANCIAS["backend"]["preco_hora"])
    if parte in ("collector", "total"):
        if not resumo.get("recursos_collector"):
            return None   # sem a medida do Collector, a execução fica de fora, e não com zero
        custo_hora += (fracao_dominante(resumo, "recursos_collector", "collector")
                       * INSTANCIAS["collector"]["preco_hora"])
    return custo_hora / (taxa * 3600) * BILHAO


def finops(execucoes, tabelas):
    """Tabela de custos por bilhão de itens, a partir dos preços sob demanda da AWS.

    Três situações, em dólares por bilhão de itens:
    - vazão máxima: o preço da instância do backend dividido pela vazão máxima da saturação,
      ou seja, o menor custo de ingestão que a instância permite;
    - 75% de S: a fração da instância usada pelo backend e pelo Collector, pelo recurso
      dominante, dividida pela taxa entregue. Mede o custo do que cada ferramenta consome
      com a mesma carga, com o custo da conversão no Collector à parte;
    - cenário realista: o disco por item multiplicado pelo preço do gp3, por mês de
      retenção.
    """
    tabela = Tabela("finops", "Situação")
    preco = INSTANCIAS["backend"]["preco_hora"]
    for par, (a, b) in PARES.items():
        saturacoes = execucoes.get("saturacao", [])

        def unitario(r):
            vazao = (r.get("saturacao") or {}).get("vazao_maxima")
            return preco / (vazao * 3600) * BILHAO if vazao else None

        nota = limite_inferior(saturacoes, (a, b))
        tabela.comparar(par, "Backend", por_repeticao(filtrar(saturacoes, a), unitario),
                        por_repeticao(filtrar(saturacoes, b), unitario), "Vazão máxima",
                        casas=2, nota=nota)
        ingestoes = execucoes.get("ingestao", [])
        ra, rb = filtrar(ingestoes, a, "75pct"), filtrar(ingestoes, b, "75pct")
        partes = (("Backend", "backend"),) if par == "metricas" else (
            ("Backend", "backend"), ("Collector", "collector"), ("Total", "total"))
        for rotulo, parte in partes:
            tabela.comparar(par, rotulo, por_repeticao(ra, lambda r: custo_ingestao(r, parte)),
                            por_repeticao(rb, lambda r: custo_ingestao(r, parte)),
                            "75% de S", casas=2)

        def armazenamento(r):
            item = disco_por_item(r)
            return item * BILHAO / 2**30 * PRECO_GP3 if item else None

        realistas = execucoes.get("realista", [])
        tabela.comparar(par, "Disco por mês", por_repeticao(filtrar(realistas, a), armazenamento),
                        por_repeticao(filtrar(realistas, b), armazenamento),
                        "Realista", casas=2)
    tabela.gravar(tabelas)


# ---------------------------------------------------------------- infraestrutura

def ler_cloudwatch(arquivo):
    """Séries do CloudWatch: (número da instância, métrica) para {início do período: valor}."""
    series = {}
    with open(arquivo) as f:
        for l in csv.DictReader(f):
            numeros = [n for n, papel in PAPEIS_CLOUDWATCH.items() if papel in l["instancia"]]
            if len(numeros) != 1:
                sys.exit(f"instância sem papel reconhecível no cloudwatch.csv: {l['instancia']}")
            instante = datetime.fromisoformat(l["instante"]).timestamp()
            series.setdefault((numeros[0], l["metrica"]), {})[instante] = float(l["valor"])
    return series


def infraestrutura(execucoes, raiz, tabelas):
    """Uso do disco, da rede e da CPU das instâncias durante cada saturação.

    Lê resultados/infraestrutura/cloudwatch.csv, exportado do CloudWatch com médias de 5
    minutos. Para cada saturação, pega os períodos inteiros dentro da carga e guarda o maior
    valor de cada medida, como fração do limite correspondente: 125 MiB/s e 3.000 IOPS do
    volume gp3, a banda base de rede da m7a.xlarge e 100% de CPU. As métricas de um mesmo
    período são combinadas pelo instante, e não pela posição. A tabela traz, por ferramenta,
    a mediana desses máximos nas 10 repetições e, entre parênteses, o maior deles. Mostra se
    alguma parte da infraestrutura chegou ao limite antes do backend, o que faria a vazão
    máxima medir a infraestrutura, e não a ferramenta. Uma média de 5 minutos abaixo do
    limite não descarta picos mais curtos dentro dos degraus de 3 minutos. As colunas de CPU
    seguem a numeração da monografia: 1 é a instância de carga e controle, 2 a do Collector
    e 3 a do backend.
    """
    arquivo = Path(raiz) / "infraestrutura" / "cloudwatch.csv"
    if not arquivo.exists():
        print(f"sem {arquivo}, tabela de infraestrutura não gerada")
        return
    series = ler_cloudwatch(arquivo)

    def janela(instancia, metrica, inicio, fim):
        """{início do período: valor} dos períodos inteiros dentro da carga."""
        return {t: v for t, v in series.get((instancia, metrica), {}).items()
                if t >= inicio - 60 and t + PERIODO_CLOUDWATCH <= fim + 60}

    def taxa(instancia, metricas, inicio, fim):
        """Soma das métricas em cada período presente em todas, dividida pela duração."""
        colunas = [janela(instancia, m, inicio, fim) for m in metricas]
        instantes = set.intersection(*(set(c) for c in colunas))
        return [sum(c[t] for c in colunas) / PERIODO_CLOUDWATCH for t in sorted(instantes)]

    # chave, rótulo no LaTeX (None fica só no CSV) e se o extremo é o maior ou o menor valor
    medidas = (("disco_mib_s", None, max), ("disco_pct", "Disco", max),
               ("iops", None, max), ("iops_pct", "IOPS", max),
               ("rede_mib_s", None, max), ("rede_pct", "Rede", max),
               ("cpu_1", "CPU 1", max), ("cpu_2", "CPU 2", max), ("cpu_3", "CPU 3", max),
               ("saldo_ebs", None, min))
    linhas = []
    for par, ferramentas in PARES.items():
        for f in ferramentas:
            maximos = {chave: [] for chave, _, _ in medidas}
            for r in filtrar(execucoes.get("saturacao", []), f):
                inicio, fim = r["inicio_carga"], r["fim_carga"]
                disco = taxa(3, ("EBSReadBytes", "EBSWriteBytes"), inicio, fim)
                iops = taxa(3, ("EBSReadOps", "EBSWriteOps"), inicio, fim)
                rede = taxa(3, ("NetworkIn",), inicio, fim)
                # CPU das instâncias 1, 2 e 3, na ordem da monografia
                cpus = [list(janela(n, "CPUUtilization", inicio, fim).values()) for n in (1, 2, 3)]
                saldos = (list(janela(3, "EBSByteBalance%", inicio, fim).values())
                          + list(janela(3, "EBSIOBalance%", inicio, fim).values()))
                if not (disco and iops and rede and all(cpus) and saldos):
                    continue   # saturação sem nenhum período inteiro de 5 minutos
                maximos["disco_mib_s"].append(max(disco) / 2**20)
                maximos["disco_pct"].append(max(disco) / 2**20 / LIMITE_GP3_MIB_S * 100)
                maximos["iops"].append(max(iops))
                maximos["iops_pct"].append(max(iops) / LIMITE_GP3_IOPS * 100)
                maximos["rede_mib_s"].append(max(rede) / 2**20)
                maximos["rede_pct"].append(max(rede) / 2**20 / LIMITE_REDE_MIB_S * 100)
                for n, valores in enumerate(cpus, start=1):
                    maximos[f"cpu_{n}"].append(max(valores))
                maximos["saldo_ebs"].append(min(saldos))
            if maximos["disco_mib_s"]:
                linha = {"par": par, "ferramenta": f, "execucoes": len(maximos["disco_mib_s"])}
                for chave, _, extremo in medidas:
                    linha[chave] = mediana(maximos[chave])
                    linha[f"{chave}_extremo"] = extremo(maximos[chave])
                linhas.append(linha)
    if not linhas:
        return
    campos = ["par", "ferramenta", "execucoes"] + [c for chave, _, _ in medidas
                                                   for c in (chave, f"{chave}_extremo")]
    with open(tabelas / "infraestrutura.csv", "w", newline="") as saida:
        escrita = csv.DictWriter(saida, fieldnames=campos)
        escrita.writeheader()
        escrita.writerows(linhas)
    # no LaTeX, as porcentagens do limite: a mediana dos máximos e, entre parênteses, o maior
    colunas = [(chave, rotulo) for chave, rotulo, _ in medidas if rotulo]
    texto = ["{\\setlength{\\tabcolsep}{3.5pt}",
             "\\begin{tabular}{l" + "r" * len(colunas) + "}", "\\toprule",
             " & ".join(["Ferramenta"] + [f"{rotulo} (\\%)" for _, rotulo in colunas])
             + " \\\\", "\\midrule"]
    anterior = None
    for linha in linhas:
        if anterior is not None and linha["par"] != anterior:
            texto.append("\\midrule")
        anterior = linha["par"]
        celulas = [NOME[linha["ferramenta"]]] + [
            f"{numero(linha[c], 0)} ({numero(linha[c + '_extremo'], 0)})" for c, _ in colunas]
        texto.append(" & ".join(celulas) + " \\\\")
    texto += ["\\bottomrule", "\\end{tabular}}", ""]
    (tabelas / "infraestrutura.tex").write_text("\n".join(texto))
    for n in PAPEIS_CLOUDWATCH:
        saldos = [v for m in ("EBSByteBalance%", "EBSIOBalance%")
                  for v in series.get((n, m), {}).values()]
        if saldos:
            print(f"menor saldo de EBS em todo o experimento, instância {n}: {numero(min(saldos), 0)}%")


# ---------------------------------------------------------------- figura-resumo

def resumo(figuras):
    """Razões com intervalo de 95% das principais comparações, um painel por par.

    O eixo horizontal é logarítmico, para que uma razão de 2 e uma de 0,5 fiquem à mesma
    distância da linha 1, que marca a ausência de diferença. À direita, a ferramenta
    comparada teve valor maior que a referência. Nos custos, como CPU, memória, disco e
    tempo, isso significa que a comparada gastou mais. Na vazão, que a comparada aguentou
    mais. Pontos cheios são diferenças significativas, e pontos vazados, não significativas.
    """
    pares = [p for p in PARES if any(l["par"] == p for l in RESUMO)]
    if not pares:
        return
    alturas = [sum(l["par"] == p for l in RESUMO) for p in pares]
    figura, eixos = plt.subplots(len(pares), 1, sharex=True,
                                 figsize=(LARGURA, 0.21 * sum(alturas) + 1.2),
                                 gridspec_kw={"height_ratios": alturas})
    eixos = np.atleast_1d(eixos)
    todas = [v for l in RESUMO for v in (l["ic_inferior"], l["ic_superior"], l["razao"])
             if v and not np.isnan(v)]
    limite = max(abs(np.log10(min(todas))), abs(np.log10(max(todas)))) * 1.15
    for eixo, par in zip(eixos, pares):
        linhas = [l for l in RESUMO if l["par"] == par]
        y = np.arange(len(linhas))[::-1]
        for yi, l in zip(y, linhas):
            if np.isnan(l["razao"]):
                continue
            significativo = not np.isnan(l["p"]) and l["p"] < ALFA
            eixo.plot([l["ic_inferior"], l["ic_superior"]], [yi, yi], color=CINZA, linewidth=1.2)
            eixo.plot(l["razao"], yi, marker="o", markersize=5, color=CINZA,
                      markerfacecolor=CINZA if significativo else "white", markeredgewidth=1.1)
        eixo.axvline(1, color="#0b0b0b", linewidth=0.9, zorder=1)   # sem diferença
        eixo.set_yticks(y)
        eixo.set_yticklabels([l["rotulo"] for l in linhas])
        eixo.set_ylim(-0.7, len(linhas) - 0.3)
        eixo.grid(axis="x", color="#e3e2de", linewidth=0.5)
        eixo.grid(axis="y", visible=False)
        a, b = PARES[par]
        eixo.set_title(f"{NOME_PAR[par]}: {NOME[b]} em relação ao {NOME[a]}", loc="left")
    eixo = eixos[-1]
    eixo.set_xscale("log")
    eixo.set_xlim(10 ** -limite, 10 ** limite)
    eixo.xaxis.set_major_locator(LogLocator(subs=(1, 2, 5)))
    eixo.xaxis.set_major_formatter(FuncFormatter(_marca))
    eixo.xaxis.set_minor_formatter(FuncFormatter(lambda *_: ""))
    # o sentido do eixo, dos dois lados da linha 1, logo abaixo das marcas
    for texto, deslocamento, alinhamento in (("← comparada menor", -6, "right"),
                                             ("comparada maior →", 6, "left")):
        eixo.annotate(texto, xy=(1, 0), xycoords=("data", "axes fraction"),
                      xytext=(deslocamento, -20), textcoords="offset points",
                      ha=alinhamento, va="top", fontsize=8, color=CINZA)
    eixo.set_xlabel("Razão de Hodges-Lehmann (comparada / referência), com intervalo de 95%",
                    labelpad=18)
    salvar(figura, figuras, "resumo")


# ---------------------------------------------------------------- verificação

ESPERADO = {"saturacao": 6, "ingestao": 18, "cardinalidade": 6, "realista": 6, "consulta": 4}


def verificacao(execucoes, tabelas):
    """Lista as execuções que merecem atenção e confere se todas as repetições existem."""
    problemas = []
    for experimento, lista in execucoes.items():
        for r in lista:
            e = r["execucao"]
            avisos = []
            perda = r.get("perda_real_pct", r.get("perda_pct"))
            if perda:
                avisos.append(f"perda de {numero(perda, 3)}%")
            if (r.get("carga") or {}).get("sustentada") is False:
                avisos.append("carga não sustentada")
            if r.get("memoria_esgotada"):
                avisos.append("memória esgotada em " + ", ".join(r["memoria_esgotada"]))
            if (r.get("saturacao") or {}).get("parada") == "gerador_limitado":
                avisos.append("parada pelo limite do gerador")
            if r.get("series_confirmadas") is False:
                avisos.append("número de séries não confere")
            if (r.get("aquecimento") or {}).get("incompleto"):
                avisos.append("aquecimento incompleto")
            for nome, c in (r.get("consultas") or {}).items():
                if c.get("falhas"):
                    avisos.append(f"{c['falhas']} falhas em {nome}")
                if c.get("variacao_pct") is not None and abs(c["variacao_pct"]) > 5:
                    avisos.append(f"variação de {numero(c['variacao_pct'])}% em {nome}")
            if avisos:
                problemas.append({"experimento": experimento, "ferramenta": e["ferramenta"],
                                  "condicao": e["condicao"], "repeticao": e["repeticao"],
                                  "avisos": "; ".join(avisos)})
    with open(tabelas / "verificacao.csv", "w", newline="") as arquivo:
        saida = csv.DictWriter(arquivo, fieldnames=["experimento", "ferramenta", "condicao",
                                                    "repeticao", "avisos"])
        saida.writeheader()
        saida.writerows(problemas)

    print("execuções encontradas por experimento:")
    for experimento, combinacoes in ESPERADO.items():
        lista = execucoes.get(experimento, [])
        grupos = {}
        for r in lista:
            e = r["execucao"]
            grupos.setdefault((e["ferramenta"], e["condicao"]), []).append(e["repeticao"])
        repeticoes = sorted({len(v) for v in grupos.values()}) or [0]
        print(f"  {experimento:<14} {len(lista):>4} execuções, {len(grupos)} de {combinacoes} "
              f"combinações, de {repeticoes[0]} a {repeticoes[-1]} repetições cada")
    print(f"{len(problemas)} execuções com avisos, ver verificacao.csv")
    for aviso in AVISOS:
        print(f"aviso de pareamento: {aviso}")
    if not AVISOS:
        print(f"todas as comparações com {BLOCOS} pares completos")


# ---------------------------------------------------------------- principal

def main():
    """Lê os resultados e gera todas as tabelas e figuras."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("resultados", nargs="?", default="resultados")
    parser.add_argument("--saida", default=str(Path(__file__).resolve().parent))
    args = parser.parse_args()
    execucoes = carregar(args.resultados)
    if not execucoes:
        sys.exit(f"nenhum resumo.json encontrado em {args.resultados}")
    figuras, tabelas = Path(args.saida) / "figuras", Path(args.saida) / "tabelas"
    figuras.mkdir(parents=True, exist_ok=True)
    tabelas.mkdir(parents=True, exist_ok=True)
    estilo()
    etapas = {"saturacao": saturacao, "ingestao": ingestao, "cardinalidade": cardinalidade,
              "realista": realista, "consulta": consulta}
    for experimento, funcao in etapas.items():
        if experimento in execucoes:
            funcao(execucoes[experimento], figuras, tabelas)
    finops(execucoes, tabelas)
    infraestrutura(execucoes, args.resultados, tabelas)
    resumo(figuras)
    verificacao(execucoes, tabelas)
    print(f"tabelas em {tabelas} e figuras em {figuras}")


if __name__ == "__main__":
    main()
