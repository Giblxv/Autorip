# Encerramento interrompível do monitor do painel

O servidor local mantém um monitor daemon para encerrar o painel depois de aproximadamente 15 segundos sem navegador, quando não há produção ou integrações ativas. Antes desta alteração, o monitor usava `time.sleep(2)` em cada ciclo. Um encerramento explícito pelo painel ou pela janela nativa podia, portanto, deixar essa thread aguardando o restante do intervalo antes de observar que o servidor já deveria terminar.

O servidor agora cria um `threading.Event` por execução. O monitor usa `Event.wait(2)`: a espera continua limitada a dois segundos para o auto-shutdown, mas retorna imediatamente quando `shutdown_server()` sinaliza o evento. O `finally` do servidor também sinaliza o evento, tornando a limpeza idempotente e evitando que um monitor antigo permaneça esperando se a execução terminar por outro caminho.

Esse ajuste é somente de ciclo de vida. Não altera filas, arquivos de entrada, geração de PRT, parâmetros de impressão, autenticação ou o intervalo de polling da hot-folder.

Referências técnicas:

- [`threading.Event.wait`](https://docs.python.org/3/library/threading.html#event-objects) retorna quando o evento é sinalizado ou quando o timeout termina.
- [`socketserver.BaseServer.shutdown`](https://docs.python.org/3/library/socketserver.html#socketserver.BaseServer.shutdown) deve ser chamado fora da thread que executa `serve_forever()`.
