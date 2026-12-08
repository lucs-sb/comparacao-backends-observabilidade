"""Ingestão: carga constante em 25%, 50% ou 75% de S, para medir o consumo de recursos.

S é a vazão de referência do par, a menor vazão máxima entre as duas ferramentas. Assim as
duas recebem exatamente a mesma carga, e nenhuma é levada além do que aguenta. A carga dura
12 minutos, e os 2 primeiros são descartados como aquecimento no resumo de CPU e memória. O
resumo diz também se a taxa se sustentou até o fim e a perda entre o enviado e o guardado.

Os geradores e o formato dos itens são os mesmos da saturação, e as métricas usam as mesmas
100 mil séries. O disco não é medido aqui, só no cenário realista, porque o conteúdo repetido
dos geradores não representa a compressão de dados reais. Uma execução já concluída é
pulada, o que permite retomar uma sequência interrompida.

Uso, a partir da pasta orquestrador:
    python ingestao.py <ferramenta> --nivel 75 [--repeticao 1] [--duracao 720]
                                    [--experimento ingestao]
"""
import argparse
import subprocess
import sys
import time

import requests

import carga as c
from config import HOST_CARGA, PARES
from execucao import FERRAMENTAS, SINAIS, Execucao, executar
from medicao import Medicao, subir_cadvisor

# S de cada par, a menor vazão máxima medida nos degraus do piloto, em itens por segundo
S = {"logs": 58500, "traces": 16500, "metricas": 638000}
NIVEIS = (25, 50, 75)
DURACAO = 720       # 12 minutos de carga
AQUECIMENTO = 120   # 2 minutos descartados
FINAL = 60          # o último minuto mostra se a taxa se sustentou até o fim


def _taxa(amostras, chave, desde):
    """Taxa média de um contador acumulado a partir de um instante."""
    trecho = [a for a in amostras if a[0] >= desde]
    if len(trecho) < 2:
        return None
    (t0, a), (t1, b) = trecho[0], trecho[-1]
    return (b[chave] - a[chave]) / (t1 - t0)


def resumir_carga(amostras, alvo, inicio, metricas, cpu_instancia, encerrados=0,
                   final_s=FINAL, tolerancia=None):
    """Taxas depois do aquecimento e no trecho final, e se a carga se sustentou.

    amostras são as leituras dos contadores, alvo a taxa pedida e inicio o começo da carga.
    metricas indica se os contadores são do backend (métricas) ou do Collector (logs e
    traces). encerrados conta os avalanche que desistiram sozinhos. final_s e tolerancia
    permitem à cardinalidade, com envios mais espaçados, usar um trecho final maior e uma
    tolerância própria.
    """
    tolerancia = tolerancia or c.TOLERANCIA
    aceita, entregue = ("aceitas", "gravadas") if metricas else ("aceitos", "enviados")
    desde = inicio + AQUECIMENTO
    final = amostras[-1][0] - final_s
    (_, a), (_, b) = amostras[0], amostras[-1]
    resumo = {
        "alvo": round(alvo),
        "aceita": round(_taxa(amostras, aceita, desde) or 0),
        "entregue": round(_taxa(amostras, entregue, desde) or 0),
        "entregue_ultimo_minuto": round(_taxa(amostras, entregue, final) or 0),
        "itens_entregues": round(b[entregue] - a[entregue]),
        # o nome da chave vem da numeração antiga das instâncias, em que a de carga era a 3, e
        # foi mantido para coincidir com os resultados já publicados
        "cpu_instancia3_pct": round(cpu_instancia) if cpu_instancia is not None else None,
    }
    if metricas:
        resumo["erros"] = int(b["erros"] - a["erros"]) + encerrados
        resumo["esperas_insercao"] = int(b["esperas"] - a["esperas"])
        falhou = resumo["erros"] > 0
    else:
        resumo["falhas"] = int((b["falhas_envio"] - a["falhas_envio"])
                               + (b["falhas_fila"] - a["falhas_fila"]))
        resumo["recusados"] = int(b["recusados"] - a["recusados"])
        resumo["fila_max"] = round(max(v["fila"] for _, v in amostras))
        resumo["capacidade_fila"] = round(b["capacidade_fila"])
        falhou = resumo["falhas"] > 0 or resumo["recusados"] > 0
    # Sustentada: o backend recebeu pelo menos 95% do alvo depois do aquecimento e também
    # no último minuto, sem falhas. Se não, o nível escolhido passou do que ele aguenta.
    resumo["sustentada"] = (not falhou
                            and resumo["entregue"] >= tolerancia * alvo
                            and resumo["entregue_ultimo_minuto"] >= tolerancia * alvo)
    return resumo


def carga_collector(execucao, taxa, duracao):
    """Logs e traces: um telemetrygen por serviço, enviando ao Collector.

    Lê os contadores do Collector durante a carga e devolve o resumo dela.
    """
    pasta, par = execucao.pasta, execucao.par
    sinal = SINAIS[par]
    with open(pasta / "gerador.log", "w") as registro:
        inicio = time.time()
        processos = c.iniciar_telemetrygen(par, taxa, duracao, registro)
        instancia_inicio = c.cpu_instancia()
        amostras = c.amostrar(lambda: c.ler_collector(sinal), pasta, duracao, inicio)
        cpu_instancia = c.pct_instancia(instancia_inicio, c.cpu_instancia())
        try:
            for processo in processos:
                # um minuto de folga depois do fim previsto para os geradores terminarem
                processo.wait(timeout=max(1, inicio + duracao + 60 - time.time()))
        except subprocess.TimeoutExpired:
            raise RuntimeError("os geradores não terminaram, ver gerador.log")
    return resumir_carga(amostras, taxa, inicio, False, cpu_instancia)


def carga_metricas(execucao, taxa, duracao):
    """Métricas: os avalanche enviando direto ao backend, com o intervalo que dá a taxa.

    Lê os contadores do backend durante a carga e devolve o resumo dela, com o intervalo de
    envio usado.
    """
    pasta, ferramenta = execucao.pasta, execucao.ferramenta
    intervalo = c.intervalo_ms(taxa)
    alvo = c.SERIES * 1000 / intervalo   # a taxa que o intervalo arredondado de fato dá
    c.baixar_avalanche()
    subir_cadvisor(HOST_CARGA)
    with Medicao(pasta / "recursos_gerador.csv", HOST_CARGA), \
            open(pasta / "gerador.log", "w") as registro:
        inicio = time.time()
        processos = []
        try:
            processos = c.iniciar_avalanche(ferramenta, intervalo, registro)
            instancia_inicio = c.cpu_instancia()
            amostras = c.amostrar(lambda: c.ler_backend(ferramenta), pasta, duracao, inicio)
            cpu_instancia = c.pct_instancia(instancia_inicio, c.cpu_instancia())
            encerrados = sum(1 for p in processos if p.poll() is not None)
        finally:
            c.remover_geradores()
            c.encerrar(processos)
    resumo = resumir_carga(amostras, alvo, inicio, True, cpu_instancia, encerrados)
    resumo["intervalo_ms"] = intervalo
    return resumo


def recebidos_loki(backend):
    """Linhas recebidas pelo distribuidor do Loki, antes da deduplicação."""
    total = 0.0
    texto = requests.get(backend.url + "/metrics", timeout=10).text
    for linha in texto.splitlines():
        if linha.startswith("loki_distributor_lines_received_total"):
            total += float(linha.rsplit(" ", 1)[1])
    return round(total)


def completar_loki(resumo):
    """Separa a perda real da deduplicação do Loki.

    Perda real é o que o Collector enviou e o Loki não recebeu. Deduplicação é o que o Loki
    recebeu e guardou uma só vez, por serem linhas idênticas no mesmo instante.
    """
    recebidos = recebidos_loki(FERRAMENTAS["loki"][0]())
    resumo["recebidos_backend"] = recebidos
    resumo["deduplicados"] = recebidos - resumo["armazenados"]
    if resumo.get("enviados"):
        resumo["perda_real_pct"] = round(
            100 * (resumo["enviados"] - recebidos) / resumo["enviados"], 3)


def executar_ingestao(ferramenta, nivel, repeticao, duracao, experimento):
    """Uma execução completa de ingestão no nível pedido, em porcentagem de S."""
    par = PARES[ferramenta]
    taxa = S[par] * nivel / 100
    execucao = Execucao(experimento, par, ferramenta, f"{nivel}pct", repeticao,
                        aquecimento_s=AQUECIMENTO)
    if execucao.concluida:
        print(f"[{ferramenta} {nivel}pct rep{repeticao}] já concluída, pulando", flush=True)
        return None
    print(f"[{ferramenta} {nivel}pct rep{repeticao}] {round(taxa)} itens/s por {duracao} s",
          flush=True)
    carga_resumo = {}

    def carga():
        """Os geradores do par, enviando à taxa do nível."""
        if par == "metricas":
            carga_resumo.update(carga_metricas(execucao, taxa, duracao))
        else:
            carga_resumo.update(carga_collector(execucao, taxa, duracao))

    def completar(resumo):
        """Acrescenta ao resumo a carga e, no Loki, a deduplicação."""
        resumo["carga"] = carga_resumo
        if ferramenta == "loki":
            completar_loki(resumo)

    try:
        resumo = executar(execucao, carga, completar=completar)
    finally:
        c.remover_geradores()

    r = carga_resumo
    perda = resumo.get("perda_real_pct", resumo.get("perda_pct"))
    print(f"[{ferramenta} {nivel}pct rep{repeticao}] entregue {r['entregue']} de {r['alvo']}/s, "
          f"último minuto {r['entregue_ultimo_minuto']}/s, "
          f"{'sustentada' if r['sustentada'] else 'NÃO sustentada'}, "
          f"perda {'sem Collector' if perda is None else f'{perda}%'}",
          flush=True)
    return resumo


def main():
    """Lê os argumentos e roda uma execução de ingestão."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ferramenta", choices=list(PARES))
    parser.add_argument("--nivel", type=int, choices=NIVEIS, required=True)
    parser.add_argument("--repeticao", type=int, default=1)
    parser.add_argument("--duracao", type=int, default=DURACAO)
    parser.add_argument("--experimento", default="ingestao")
    args = parser.parse_args()
    if args.duracao <= AQUECIMENTO + FINAL:
        sys.exit(f"--duracao precisa passar de {AQUECIMENTO + FINAL} s")
    executar_ingestao(args.ferramenta, args.nivel, args.repeticao, args.duracao,
                      args.experimento)


if __name__ == "__main__":
    main()
