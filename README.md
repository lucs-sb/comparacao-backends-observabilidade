# Comparação de backends de observabilidade

Código experimental do Trabalho de Conclusão de Curso **"Observabilidade em microsserviços: uma análise comparativa de backends para logs, métricas e traces"**.

- **Autor:** Francisco Lucas Soares Batista
- **Orientador:** Bruno Riccelli dos Santos Silva
- **Curso:** Ciência da Computação, Universidade Federal do Ceará, campus Crateús

O trabalho compara duas ferramentas de armazenamento e consulta (backends) para cada pilar da observabilidade, sob as mesmas condições de carga e de hardware:

| Pilar | Ferramenta A | Ferramenta B | Armazenamento |
|---|---|---|---|
| Logs | Loki | Elasticsearch | próprio de cada um |
| Métricas | Prometheus | VictoriaMetrics | próprio de cada um |
| Traces | Jaeger | Zipkin | Elasticsearch nos dois |

Os critérios comparados são o consumo de CPU e de memória, a vazão máxima, o uso de disco, a perda de dados, o efeito do número de séries nas métricas e o tempo das consultas em logs e traces.

## Arquitetura

O experimento roda em três instâncias EC2 na mesma região da AWS. O orquestrador, na instância 1, comanda o Docker das outras duas por SSH.

| Instância | Tipo | Papel |
|---|---|---|
| 1 | m7a.xlarge | orquestrador e geradores de carga |
| 2 | m7a.2xlarge | OpenTelemetry Collector ou OpenTelemetry Demo |
| 3 | m7a.xlarge | backend avaliado e o Elasticsearch, quando usado |

```mermaid
flowchart LR
    subgraph I1["Instância 1"]
        O[orquestrador]
        T[telemetrygen]
        A[avalanche]
        L[Locust das consultas]
    end
    subgraph I2["Instância 2"]
        C[Collector isolado]
        D[OpenTelemetry Demo<br/>com o Collector dela]
    end
    subgraph I3["Instância 3"]
        B[backend avaliado]
    end
    T -- "logs e traces (OTLP)" --> C
    C --> B
    D -- "telemetria real" --> B
    A -- "métricas (remote write)" --> B
    L -- consultas --> B
    O -. "Docker por SSH" .-> I2
    O -. "Docker por SSH" .-> I3
```

A carga chega ao backend por três caminhos:

- **Logs e traces sintéticos:** o telemetrygen envia por OTLP ao Collector isolado, que converte e envia ao backend.
- **Métricas sintéticas:** o avalanche envia direto ao backend por escrita remota (remote write), para que o Collector não limite a taxa.
- **Cenário realista:** a OpenTelemetry Demo 3.1.0, uma loja virtual de microsserviços, gera telemetria real sob a carga do Locust dela. O Collector da Demo envia ao backend só o sinal do par avaliado.

Em todas as instâncias, o cAdvisor lê a CPU e a memória de cada contêiner a cada segundo.

## Experimentos

| Experimento | O que mede | Condições | Execuções |
|---|---|---|---|
| Saturação | vazão máxima de cada ferramenta | degraus de 3 min, de 50% a 150% da vazão estimada, em passos de 10% | 6 ferramentas × 10 = 60 |
| Ingestão | CPU, memória e perda sob carga constante | 25%, 50% e 75% de S, por 12 min | 6 × 3 × 10 = 180 |
| Cardinalidade | efeito do número de séries nas métricas | 100 mil, 500 mil e 1 milhão de séries, por 12 min | 2 × 3 × 10 = 60 |
| Cenário realista | CPU, memória, perda e disco com dados reais | Demo com 50 usuários, por 12 min | 6 × 10 = 60 |
| Consulta | tempo das consultas | volume fixo e 30 consultas medidas | 4 × 10 = 40 |

S é a vazão de referência de cada par, a menor vazão máxima entre as duas ferramentas. Assim as duas recebem a mesma carga, e nenhuma é levada além do que aguenta. Nos experimentos de 12 minutos, os 2 primeiros são descartados como aquecimento.

As 400 execuções são feitas em 10 blocos aleatorizados. Cada bloco contém uma repetição de cada uma das 40 combinações de experimento, ferramenta e condição, em ordem sorteada. Isso espalha as ferramentas ao longo do tempo, para que variações de desempenho da nuvem não favoreçam sempre a mesma.

Cada execução segue o mesmo roteiro, definido em `orquestrador/execucao.py`:

1. **limpeza:** remove o Collector e todos os backends, com os dados, e esvazia o cache de disco das instâncias
2. **inicialização:** sobe o cAdvisor, o backend avaliado e, quando há, o Collector
3. **carga:** aplica a carga do experimento enquanto mede CPU e memória
4. **registro:** lê no Collector quantos itens foram enviados
5. **descarga:** força o backend a gravar os dados, conta o que ficou armazenado e, no cenário realista, mede o disco
6. **exportação:** resume as medidas e grava o `resumo.json`, que marca a execução como concluída

## Resultados

Os números abaixo são as medianas das 10 repetições de cada ferramenta. A razão é a estimativa de Hodges-Lehmann da divisão entre a ferramenta comparada e a de referência (Loki, Prometheus ou Jaeger), com o intervalo de confiança de 95% entre parênteses. Razão abaixo de 1 indica valor menor que o da referência. As tabelas completas são geradas pelo `analisar.py` em `analise/tabelas/`.

![Razão de Hodges-Lehmann das principais comparações](docs/figuras/resumo.png)

### Logs: Loki e Elasticsearch

| Medida | Loki | Elasticsearch | Razão (IC 95%) |
|---|---|---|---|
| Vazão máxima (logs/s) | 94.600ᵃ | 65.248 | 0,69 (0,67–0,71) |
| CPU a 75% de S (núcleos) | 1,25 | 2,10 | 1,68 (1,67–1,69) |
| Memória a 75% de S (GiB) | 1,08 | 6,77 | 6,27 (6,23–6,32) |
| CPU do Collector a 75% de S (núcleos) | 0,30 | 0,51 | 1,70 (1,69–1,71) |
| Disco por registro, cenário realista (bytes) | 66 | 348 | 5,25 (4,93–5,27) |
| Consulta com filtro por rótulo (ms) | 10,0 | 125,2 | 12,35 (3,38–12,69) |
| Consulta com busca textual (ms) | 151,4 | 134,7 | 0,89 (0,87–0,91) |
| Custo a 75% de S, backend e Collector (US$ por bilhão de logs) | 0,57 | 0,97 | 1,68 (1,67–1,69) |

O Loki foi superior em quase todos os critérios. O Elasticsearch foi mais rápido apenas na busca textual, por margem pequena, e a indexação completa do conteúdo não compensou o seu custo no volume avaliado.

### Métricas: Prometheus e VictoriaMetrics

| Medida | Prometheus | VictoriaMetrics | Razão (IC 95%) |
|---|---|---|---|
| Vazão máxima (amostras/s) | 636.698 | 1.583.928ᵇ | 2,36 (2,23–2,49) |
| CPU a 75% de S (núcleos) | 2,77 | 0,76 | 0,27 (0,27–0,28) |
| Memória a 75% de S (GiB) | 0,77 | 0,24 | 0,31 (0,31–0,32) |
| Memória com 1 milhão de séries (GiB) | 2,72 | 0,68 | 0,25 (0,24–0,26) |
| Disco por amostra, cenário realista (bytes) | 11,8 | 25,2 | 2,13 (2,07–2,19) |
| Custo a 75% de S, backend (US$ por bilhão de amostras) | 0,093 | 0,026 | 0,27 (0,27–0,28) |

O VictoriaMetrics foi superior em vazão, CPU e memória, também com 1 milhão de séries. A desvantagem no disco vale só para o início do armazenamento. Em execuções de 12 minutos, 88% do disco do Prometheus ainda era o WAL, e, no VictoriaMetrics, o índice das cerca de 6.400 séries pesou mais do que pesaria com uma retenção longa.

### Traces: Jaeger e Zipkin

| Medida | Jaeger | Zipkin | Razão (IC 95%) |
|---|---|---|---|
| Vazão máxima (spans/s) | 18.140 | 33.592 | 1,85 (1,80–1,94) |
| CPU do backend a 75% de S (núcleos) | 1,60 | 1,16 | 0,73 (0,72–0,74) |
| Memória a 75% de S (GiB) | 5,19 | 6,97 | 1,35 (1,34–1,36) |
| CPU do Collector a 75% de S (núcleos) | 0,12 | 0,37 | 3,08 (3,06–3,10) |
| CPU do backend e do Collector a 75% de S (núcleos) | 1,72 | 1,53 | 0,89 (0,88–0,90) |
| Disco por span, cenário realista (bytes) | 1.189 | 581 | 0,50 (0,48–0,52) |
| Busca por serviço (ms) | 71,5 | 31,5 | 0,44 (0,43–0,45) |
| Busca por atributo (ms) | 9,4 | 8,1 | 0,85 (0,82–0,89) |
| Busca por identificador (ms) | 2,6 | 3,2 | 1,19 (1,13–1,23) |
| Custo a 75% de S, backend e Collector (US$ por bilhão de spans) | 2,23 | 2,76 | 1,23 (1,22–1,25) |

Nenhuma ferramenta foi superior em todos os critérios. O Zipkin suportou mais carga, ocupou menos disco e respondeu mais rápido às buscas por serviço e por atributo. Em contrapartida, ocupou mais memória, triplicou a CPU do Collector, que converte os spans para o formato do Zipkin, e, na saturação, esgotou a memória em 9 das 10 repetições e perdeu de 2,2% a 3,7% dos spans em 8. O Jaeger, que recebe OTLP sem conversão, custou menos com a mesma carga e, sobrecarregado, apenas reduziu a taxa aceita.

ᵃ Limite inferior: a saturação parou no Collector, que chegou perto do limite de memória e passou a recusar dados antes de o Loki atingir o seu limite.
ᵇ Provável limite inferior: a saturação parou com o gerador de métricas perto do limite de CPU da instância 1 e com o VictoriaMetrics sem erros.

### Limitações

- Todas as ferramentas rodaram em um único nó, com a configuração padrão e apenas os ajustes descritos nos arquivos de configuração. Outras configurações ou a execução em cluster podem alterar as diferenças.
- Nos experimentos sintéticos, o telemetrygen repete o mesmo conteúdo em todos os itens, e os traces não têm eventos nem chamadas entre serviços.
- As execuções de 12 minutos não alcançam a compactação de longo prazo, o que limita as conclusões sobre disco, principalmente nas métricas.
- Os custos são estimativas com os preços sob demanda de us-east-1 e servem para comparar as ferramentas, e não para prever uma fatura.

## Estrutura do repositório

```
├── orquestrador/            scripts dos experimentos, executados na instância 1
│   ├── rodar.py             experimento completo, em blocos aleatorizados e com retomada
│   ├── saturacao.py         saturação em degraus (e rampa, usada no piloto)
│   ├── ingestao.py          ingestão a 25%, 50% e 75% de S
│   ├── cardinalidade.py     cardinalidade no par de métricas
│   ├── realista.py          cenário realista com a OpenTelemetry Demo
│   ├── consultas.py         experimento de consulta
│   ├── execucao.py          roteiro comum a todas as execuções
│   ├── carga.py             geradores de carga e leitura de contadores
│   ├── medicao.py           CPU e memória lidas do cAdvisor
│   ├── collector.py         Collector isolado
│   ├── geradores.py         imagens dos geradores
│   ├── formato.py           formato dos logs e traces sintéticos
│   ├── config.py            caminhos, versões e endereços das instâncias
│   ├── verificar.py         verificação do ambiente
│   └── backends/            uma classe por backend
├── backends/                compose e configuração de cada backend
├── collector/               configuração do Collector isolado, uma por par
├── consultas/               consultas do Locust e aquecimento das consultas
├── demo/                    ajustes da OpenTelemetry Demo e do Collector dela
├── monitoramento/cadvisor/  compose do cAdvisor
├── scripts/
│   ├── gerar_logs_consulta.py   arquivos de logs do experimento de consulta
│   ├── exportar_cloudwatch.py   métricas das instâncias no CloudWatch
│   └── piloto/              análises usadas para calibrar os parâmetros
├── analise/                 análise estatística, tabelas e figuras dos resultados
├── versoes.env              versões fixadas de todas as ferramentas
├── ambiente.env.exemplo     exemplo da configuração das instâncias
├── requirements.txt         dependências do orquestrador
└── requirements-analise.txt dependências da análise dos resultados
```

## Versões

Todas as versões estão fixadas em `versoes.env`.

| Ferramenta | Versão |
|---|---|
| Elasticsearch | 9.5.5 |
| Loki | 3.7.8 |
| Prometheus | v3.13.3 |
| VictoriaMetrics | v1.154.0 |
| Jaeger | 2.21.0 |
| Zipkin | 3.6.1 |
| OpenTelemetry Collector (contrib) | 0.159.0 |
| telemetrygen | v0.159.0 |
| avalanche | v0.7.0 |
| OpenTelemetry Demo | 3.1.0 |
| Locust (consultas) | 2.46.7 |
| cAdvisor | v0.55.1 |

## Como reproduzir

### Pré-requisitos

- Três instâncias com Ubuntu, nos tipos da tabela de arquitetura, na mesma VPC, com os volumes de disco gp3. A instância 3 precisa de um volume de dados de pelo menos 50 GiB.
- Docker com o plugin compose nas três.
- Acesso por SSH, com chave e o usuário `ubuntu`, da instância 1 para as instâncias 2 e 3.
- O repositório clonado em `~/comparacao-backends-observabilidade` **nas três instâncias**, sempre na mesma versão. Os arquivos de configuração montados nos contêineres são lidos do disco da instância onde o contêiner roda.

### Preparação

Nas três instâncias:

```
git clone <endereço do repositório> ~/comparacao-backends-observabilidade
docker network create tcc
```

Na instância 1:

```
cd ~/comparacao-backends-observabilidade
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ambiente.env.exemplo ambiente.env    # e troque os IPs pelos IPs privados das instâncias
```

O `ambiente.env` também define os limites de memória dos backends e do Collector. Sem ele, tudo roda na máquina local, com limites menores, o que serve para testar o código num computador pessoal.

### Verificação do ambiente

Antes do experimento, confira que cada backend recebe e guarda os dados corretamente. A partir da pasta `orquestrador`, na instância 1:

```
python verificar.py --lista          # casos disponíveis
python verificar.py logs-loki        # um caso: carga pequena, contagem e disco
python verificar.py parar            # remove tudo ao terminar
```

### Execução

O experimento completo roda com o `rodar.py`. Como leva dias, convém rodá-lo dentro do `tmux`:

```
tmux new -s experimento
cd ~/comparacao-backends-observabilidade && source .venv/bin/activate && cd orquestrador
python rodar.py --plano       # mostra o plano, o andamento e o tempo estimado
python rodar.py               # roda as execuções pendentes
```

Opções do `rodar.py`:

| Opção | Efeito |
|---|---|
| `--plano` | mostra o plano e o andamento, sem executar |
| `--horas N` | não inicia execuções novas depois de N horas, para dividir o experimento em dias |
| `--experimentos X Y` | roda só os experimentos indicados |
| `--blocos 1 2` | roda só os blocos indicados |
| `--desligar` | desliga as três instâncias ao terminar |

A ordem sorteada fica em `resultados/plano.json`. Para continuar depois de qualquer interrupção, basta rodar o mesmo comando: as execuções concluídas são puladas. Uma execução com falha é refeita até 3 vezes, e as tentativas descartadas ficam em `resultados/_falhas`.

Cada experimento também pode ser rodado isoladamente, por exemplo:

```
python ingestao.py loki --nivel 75 --repeticao 1
python saturacao.py degraus prometheus --estimativa 638000
python realista.py execucao jaeger --usuarios 50
python consultas.py zipkin
```

Os resultados ficam só na instância 1. Copie-os ao fim de cada dia de execução, a partir do computador de análise:

```
rsync -az ubuntu@<IP público da instância 1>:~/comparacao-backends-observabilidade/resultados/ ./resultados/
```

### Arquivos de resultados

Cada execução grava uma pasta em `resultados/<experimento>/<par>/<ferramenta>/<condição>/rep<n>/`.

| Arquivo | Conteúdo |
|---|---|
| `resumo.json` | resumo da execução, gravado por último |
| `recursos_backend.csv` | CPU e memória dos contêineres da instância 3, a cada segundo |
| `recursos_collector.csv` ou `recursos_demo.csv` | o mesmo na instância 2 |
| `recursos_gerador.csv` | o mesmo na instância 1, nas métricas |
| `amostras.csv` | contadores do Collector ou do backend, a cada 5 segundos |
| `degraus.csv` e `saturacao.json` | taxas e estado de cada degrau, e a vazão máxima (saturação) |
| `tempos.csv` e `aquecimento.csv` | tempo de cada consulta medida e das consultas de aquecimento |
| `conteineres/` | logs dos contêineres da instância 3 |
| `*.log` | saída dos geradores e do Locust |

Principais campos do `resumo.json`:

| Campo | Significado |
|---|---|
| `enviados` e `armazenados` | itens enviados pelo Collector e guardados no backend (nas métricas, séries) |
| `perda_pct` | diferença entre enviados e armazenados, em porcentagem |
| `recursos_backend` | CPU média (em porcentagem de um núcleo) e memória mediana e máxima de cada contêiner, sem o aquecimento |
| `carga` | taxa pedida e entregue, e se a carga se sustentou até o fim |
| `saturacao` | vazão máxima, estado do degrau de parada e número de degraus |
| `disco_liquido_kib` e `bytes_por_item` | disco ocupado pelos dados e por item, no cenário realista |
| `consultas` | mediana, percentil 95 e variação de cada consulta |
| `aquecimento` e `espera_memoria_s` | repetições de aquecimento até estabilizar e espera do Loki pela liberação da memória, no experimento de consulta |

Além das pastas das execuções, `resultados/_rodar/` guarda a saída de cada sessão do `rodar.py` e o `historico.jsonl`, com todas as tentativas.

