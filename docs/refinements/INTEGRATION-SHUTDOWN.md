# Encerramento do worker de integrações

O worker que esvazia a outbox e importa anexos do Trello verifica um `threading.Event` próprio do `App`. O intervalo normal continua sendo `max(10, poll_seconds * 5)`, mas a espera usa `Event.wait`, de modo que o pedido de shutdown acorda o worker imediatamente em vez de deixá-lo dormindo até o próximo polling.

O evento é sinalizado pelo encerramento normal do servidor e por `shutdown_server()`. Isso cobre o painel web e o modo nativo sem alterar o comportamento das integrações enquanto o servidor está ativo. Uma chamada de rede que já começou continua limitada pelos timeouts existentes; a melhoria torna interruptível a espera entre chamadas.

O diagnóstico local inclui `integrations.running`, `integrations.shutdown_requested`, `integrations.shutdown_complete` e `integrations.shutdown_latency_ms`. A latência é medida com relógio monotônico desde o primeiro pedido de parada até o `finally` do worker; ela não contém caminhos, URLs, credenciais ou dados de pedidos. Chamadas de rede já iniciadas não são interrompidas à força: terminam pelos timeouts da integração e então o `finally` registra o encerramento.
