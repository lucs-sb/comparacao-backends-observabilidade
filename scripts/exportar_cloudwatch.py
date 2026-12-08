"""Exporta do CloudWatch as métricas das três instâncias durante o experimento.

Rodado no AWS CloudShell, que já tem a AWS CLI com acesso à conta, ou em qualquer máquina com
a AWS CLI configurada. Grava cloudwatch.csv, que vai em resultados/infraestrutura/ e é lido
pela análise (tabela de infraestrutura).

Uso:
    python3 exportar_cloudwatch.py 2026-10-30T22:00:00Z 2026-11-04T06:00:00Z \\
        1-orquestrador=i-... 2-collector-demo=i-... 3-backends=i-...

Os nomes são livres, mas a análise reconhece cada instância pelo papel no nome: orquestrador,
collector ou backends. A exportação do experimento usou a numeração antiga do repositório
(1-backends, 2-collector-demo e 3-orquestrador), e a análise lê os dois formatos.

Os IDs das instâncias encerradas estão no histórico de eventos do CloudTrail, que guarda 90
dias. O CloudWatch guarda os pontos de 5 minutos por 63 dias, então a exportação precisa ser
feita nesse prazo. Sem monitoramento detalhado, o EC2 publica as métricas a cada 5 minutos.
As métricas EBS* da instância cobrem o volume dela, que era um só em cada instância.
"""
import argparse
import collections
import csv
import json
import subprocess

# estatística de cada período: soma para bytes e operações, média para a CPU e o menor valor
# para os saldos de rajada da banda de EBS
METRICAS = {"CPUUtilization": "Average", "NetworkIn": "Sum", "NetworkOut": "Sum",
            "EBSReadBytes": "Sum", "EBSWriteBytes": "Sum", "EBSReadOps": "Sum",
            "EBSWriteOps": "Sum", "EBSByteBalance%": "Minimum", "EBSIOBalance%": "Minimum"}
PERIODO = 300


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("inicio")
    parser.add_argument("fim")
    parser.add_argument("instancias", nargs="+", help="nome=id de cada instância")
    parser.add_argument("--regiao", default="us-east-1")
    parser.add_argument("--saida", default="cloudwatch.csv")
    args = parser.parse_args()

    consultas, nomes = [], {}
    for n, par in enumerate(args.instancias):
        nome, iid = par.split("=")
        for m, (metrica, estatistica) in enumerate(METRICAS.items()):
            qid = f"q{n}_{m}"   # o CloudWatch exige identificadores começando por letra
            nomes[qid] = (nome, metrica, estatistica)
            consultas.append({"Id": qid, "ReturnData": True, "MetricStat": {
                "Metric": {"Namespace": "AWS/EC2", "MetricName": metrica,
                           "Dimensions": [{"Name": "InstanceId", "Value": iid}]},
                "Period": PERIODO, "Stat": estatistica}})
    with open("consultas.json", "w") as f:
        json.dump(consultas, f)

    # a AWS CLI junta as páginas da resposta sozinha
    saida = subprocess.run(
        ["aws", "cloudwatch", "get-metric-data", "--region", args.regiao,
         "--metric-data-queries", "file://consultas.json",
         "--start-time", args.inicio, "--end-time", args.fim, "--output", "json"],
        capture_output=True, text=True, check=True).stdout
    pontos = collections.Counter()
    with open(args.saida, "w", newline="") as f:
        escrita = csv.writer(f)
        escrita.writerow(["instancia", "metrica", "estatistica", "instante", "valor"])
        for r in json.loads(saida)["MetricDataResults"]:
            nome, metrica, estatistica = nomes[r["Id"]]
            for instante, valor in zip(r["Timestamps"], r["Values"]):
                escrita.writerow([nome, metrica, estatistica, instante, valor])
                pontos[(nome, metrica)] += 1
    for (nome, metrica), total in sorted(pontos.items()):
        print(f"{nome:<18} {metrica:<16} {total:>5} pontos")
    faltando = sorted(set((n, m) for n, m, _ in nomes.values()) - set(pontos))
    print("sem dados:", faltando or "nenhuma")


if __name__ == "__main__":
    main()
