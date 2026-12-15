# Causas de corpos HTTP incompletos

O diagnóstico local do servidor mantém `incomplete_bodies` como contador agregado de requisições POST cujo corpo não chegou ao tamanho declarado em `Content-Length`. A partir deste refinamento, o agregado é dividido também em:

- `premature_eof_bodies`: o leitor recebeu EOF antes de completar o tamanho declarado. Isso normalmente indica que o cliente encerrou a conexão ou que houve uma falha de transporte durante o upload.
- `body_timeouts`: o prazo total de leitura expirou antes de completar o corpo. Bytes lentos não renovam indefinidamente esse prazo.

Cada corpo incompleto incrementa exatamente um dos contadores de causa. Os contadores são locais, agregados e não incluem caminho, IP, payload ou nome de arquivo. O diagnóstico continua sendo acessível apenas após autenticação no painel.

A classificação segue o enquadramento explícito por `Content-Length`: uma mensagem só está completa quando todos os octetos indicados pelo framing estão disponíveis, conforme a seção 6.1 de [RFC 9110](https://httpwg.org/specs/rfc9110.html#section-6.1). O contador agregado permanece para compatibilidade com consumidores existentes; os contadores de causa permitem diferenciar falhas de desconexão de clientes lentos sem alterar o processamento ou o formato PRT.

## Indicação no painel

O cabeçalho do painel autenticado mostra `Uploads incompletos` somente quando o
agregado é maior que zero. A indicação exibe os totais de EOF e de prazo total
(`EOF` e `prazo`), sem IP, caminho, nome de arquivo ou payload. Ela é apenas
observacional: não bloqueia novos uploads nem altera a fila. Ao sair ou perder
a sessão, o aviso é removido junto com os demais dados privados do painel.
