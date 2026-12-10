# Ciclo 44 — métricas separadas do Trello

O diagnóstico local agora separa três situações do importador Trello: payload remoto inválido, falha HTTP/URL ao consultar a lista e falha ao baixar um anexo. Os contadores são monotônicos, protegidos por lock e não retêm URL, status, corpo de resposta, nome de cartão ou credencial.

A distinção é útil porque a API Trello documenta respostas `429`, `500`, `503` e `504` como condições diferentes de uma resposta válida com anexo inválido. O cliente usa `urllib`, cuja documentação define `HTTPError` como a exceção que também carrega código e cabeçalhos da resposta; o código registra somente a ocorrência e deixa o loop existente aplicar sua recuperação, sem expor esses dados no diagnóstico.

Fontes consultadas:

- [Status Codes in the REST API](https://developer.atlassian.com/cloud/trello/guides/rest-api/status-codes/)
- [Rate Limits](https://developer.atlassian.com/cloud/trello/guides/rest-api/rate-limits/)
- [`urllib.error` — Exception classes raised by `urllib.request`](https://docs.python.org/3/library/urllib.error.html)
