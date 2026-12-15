# Payload Trello defensivo

A consulta de cartões da lista é uma fronteira de rede. A API oficial documenta uma resposta em forma de array e anexos com os campos `id`, `name` e `url`.

O importador agora aceita somente essa estrutura mínima. Cartões, listas de anexos e anexos com tipos inválidos são ignorados individualmente, com uma mensagem curta no log. Um cartão ou anexo malformado não impede o download dos itens válidos do mesmo lote. O log não reproduz URLs, nomes de credenciais ou o conteúdo da resposta.

A camada HTTP também reconhece JSON que começa com espaços ou quebras de linha antes de `{` ou `[`. Limites de 16 MiB para respostas de API, allowlist de hosts, validação da imagem baixada e limite de 200 MiB continuam em vigor.

A mudança não altera o formato aceito de anexos de imagem nem a semântica do recibo `trello_seen.json`: o identificador só é marcado depois da publicação e da persistência do recibo.

Fonte: [Trello REST API — Get Attachments on a Card](https://developer.atlassian.com/cloud/trello/rest/api-group-cards/), consultada em 10/12/2026.
