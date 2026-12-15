# Métrica de respostas Trello inválidas

O importador do Trello já ignorava cartões e anexos malformados sem interromper
os itens válidos do mesmo lote. O diagnóstico agora também expõe o contador
monotônico local `trello.invalid_payloads`: ele aumenta uma vez por resposta
que contém uma ou mais estruturas inválidas. O contador não guarda o payload,
nome do cartão, URL, token ou caminho local, e reinicia quando o processo é
reiniciado.

A métrica ajuda a distinguir uma lista Trello vazia de uma API, proxy ou
integração que está devolvendo dados incompatíveis. Um lote parcialmente
inválido continua sendo processado; uma resposta válida posterior não é
bloqueada nem incrementa o contador. O valor é agregado de propósito, sem
dimensões por cartão, anexo ou mensagem, para não criar cardinalidade alta.

Não há alteração no motor RIP, no formato PRT, no arquivo `trello_seen.json`
ou no comportamento de download e publicação dos anexos válidos. A suíte
adiciona cobertura para lote misto e para a alternância entre resposta inválida
e resposta válida durante o polling.
