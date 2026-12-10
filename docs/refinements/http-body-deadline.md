# Prazo total para corpos HTTP

O servidor limita cada operação de socket por inatividade, mas um cliente pode enviar fragmentos pequenos antes de cada timeout e manter uma requisição aberta indefinidamente. Isso é especialmente oneroso durante um upload, que mantém ocupada a recepção serializada.

O leitor do corpo aplica um prazo total de 60 segundos de tolerância mais o tempo correspondente a 64 KiB por segundo do `Content-Length`. A cada fragmento, o timeout do socket é limitado ao tempo restante; ao terminar ou expirar uma leitura, o timeout anterior é restaurado. Um corpo expirado encerra a conexão sem deixar o handler capturar o timeout como erro HTTP 500.

A política vale para os corpos POST lidos pelo handler, inclusive JSON e uploads. Ela não define um teto fixo de bytes nem altera o limite de inatividade de 180 segundos para outras leituras da conexão.
