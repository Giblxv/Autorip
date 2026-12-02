# Campanha de desempenho e produto — 01 e 02/12/2026

Registro do trabalho autônomo (v0.8.45 → v0.8.59): o que entrou, como foi
medido, o que foi descartado e os próximos candidatos. Todas as alterações
passaram por PR, CI Windows/Linux e 10–25 rodadas da suíte completa.

## Resultado com artes realistas

`benchmarks/benchmark_realistic.py`, 30 cm, perfil ICC real da impressora,
Linux com 4 threads, 3 execuções alternadas:

| Arte | v0.8.45 | v0.8.57 | Ganho |
|---|---|---|---|
| Logo chapado com transparência | 42,0–43,1 s | 5,0–5,5 s | ~8× |
| Degradê com sombra suave | 58,6–64,0 s | 5,9–6,4 s | ~9,5× |
| Foto (opaca) | 31,9–32,8 s | 5,3 s | ~6× |

## O que entrou

| Versão | Mudança | Efeito medido | PRT |
|---|---|---|---|
| 0.8.47 | Altura das tiras independente da CPU | 30 cm 40,9 → 11,6 s; PRT igual em qualquer PC | muda 0,0005% (emendas), igual ao de 1 núcleo |
| 0.8.47 | Atualizador: limite 512 MiB, ignora release sem instalador; instalador 115 → 84 MiB | clientes presos desde a v0.8.34 voltam a atualizar | — |
| 0.8.48 | Morfologia do branco por deslocamentos exatos | branco 892 → 139 ms/tira; 30 cm 10,6 → 6,3 s | idêntico |
| 0.8.48 | Hot folder por eventos (watchdog) | detecção 942 → 13 ms | — |
| 0.8.49 | Cor e meio-tom do branco só nas linhas gravadas; meio-tom contíguo; fila +1 | 58 cm 10,0 → 7,4 s | idêntico |
| 0.8.50 | Janela nativa (WebView2); pasta temporária configurável | — | idêntico |
| 0.8.51 | Segunda abertura mostra o painel ativo | — | — |
| 0.8.52 | fsync parcial em segundo plano | 58 cm −6% a −9% | idêntico |
| 0.8.53 | Cache da grade de limiares | 58 cm −2,6% a −5% | idêntico |
| 0.8.54–0.8.57 | Título com andamento, geometria da janela, abrir pastas | — | — |
| 0.8.58 | Tempo restante; servidor drena corpo não lido (WinError 10053) | — | — |
| 0.8.59 | Correções da revisão de código (7 achados) | — | — |

## Medido e descartado

| Ideia | Resultado |
|---|---|
| Compactar 2 bits do PRT nos workers | sem ganho (7,76 vs 7,88 s) |
| LUT (canal, alfa) para RGBA | mais lenta que o cálculo vetorizado (27–29 vs 21–23 ms) |
| Pré-carregar a próxima arte da fila | carregamento é só 4% do lote |
| Limiares só das linhas gravadas, sem cache | sem ganho (7,55 vs 7,59 s) |
| Numba, OpenCV, pyvips | instalador > 100 MiB, OpenCV sem amostragem anisotrópica, pyvips exige mudança de arquitetura |
| Otimizar o ICC por cores repetidas | LittleCMS já reaproveita cores repetidas (arte chapada 3× mais barata que ruído) |

## Perfil atual com artes realistas (v0.8.59)

Partes do tempo de render (soma das threads); os ganchos de medição desligam o
caminho LUT da arte opaca, então a foto fica superestimada:

| Etapa | Parte |
|---|---|
| Conversão CMYK (ICC) | 34,5% |
| Meio-tom | 23,3% |
| Reamostragem Lanczos | 18,5% |
| Branco (morfologia + meio-tom) | ~17% |

## Próximos candidatos (exigem decisão e prova física)

1. **ICC antes da reamostragem** — implementado como opção experimental na
   v0.8.60 (desligada por padrão; −23% a −40% com ICC). Falta a prova física.
   Texto original da proposta: Hoje a conversão CMYK roda nos pixels de
   saída: de 300 dpi para 720×2400 são ~19× mais pixels que a arte original.
   Converter antes de reamostrar reduziria a maior etapa do render, mas a
   interpolação passa a acontecer em CMYK em vez de RGB e o PRT muda. Precisa
   de prova de impressão e aprovação.
2. **Tiras maiores na folha de 58 cm.** A grade atual (512 MiB / 96 B por
   pixel) deixa 200 linhas úteis para 140 de halo. A reserva por pixel é ~1,8×
   o pico medido; recalibrá-la daria tiras maiores, mas também muda o PRT
   (janela do Lanczos) e exige prova física.
3. **Numba no meio-tom**, quando os clientes estiverem na v0.8.47+ (limite de
   download de 512 MiB) e o instalador puder crescer.
