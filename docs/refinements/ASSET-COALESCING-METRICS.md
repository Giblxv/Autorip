# Métrica agregada de leituras coalescidas de assets

O servidor do painel deduplica leituras concorrentes do mesmo asset: a primeira requisição lê o arquivo e as demais aguardam o mesmo resultado. O snapshot local de métricas agora expõe `server.assets.coalesced`, que conta quantas requisições foram atendidas por uma leitura já em andamento.

A contagem é agregada por processo. Ela não registra nome, caminho, tamanho, IP ou conteúdo do asset e não altera cache, ETag, limites de tamanho ou o corpo HTTP. Um cache hit não incrementa `coalesced`; somente uma requisição que encontrou uma leitura concorrente antes de ela terminar é contada.

A métrica serve para avaliar a pressão concorrente do painel e o trabalho de disco evitado. Seu valor é monotônico durante a vida do processo e reinicia junto com `ServerMetrics`; não é persistido nem enviado para serviços externos.

O teste concorrente verifica que seis chamadas fazem uma única leitura e contam cinco waiters coalescidos. O teste de falha continua garantindo que os waiters recebam a exceção do loader e que a entrada em voo seja removida.
