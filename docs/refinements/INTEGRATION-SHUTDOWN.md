# Encerramento do worker de integrações

O worker que esvazia a outbox e importa anexos do Trello verifica um `threading.Event` próprio do `App`. O intervalo normal continua sendo `max(10, poll_seconds * 5)`, mas a espera usa `Event.wait`, de modo que o pedido de shutdown acorda o worker imediatamente em vez de deixá-lo dormindo até o próximo polling.

O evento é sinalizado pelo encerramento normal do servidor e por `shutdown_server()`. Isso cobre o painel web e o modo nativo sem alterar o comportamento das integrações enquanto o servidor está ativo. Uma chamada de rede que já começou continua limitada pelos timeouts existentes; a melhoria torna interruptível a espera entre chamadas.
