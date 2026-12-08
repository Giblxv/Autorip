# Desconexões durante POST

O painel usa `ThreadingHTTPServer`. Um cliente pode cancelar um upload ou fechar a página enquanto o AutoRIP ainda publica a resposta. Nessa situação, o socket pode produzir `BrokenPipeError`, `ConnectionResetError` ou `ConnectionAbortedError`.

O wrapper de `H.do_POST()` trata essas três exceções como encerramento normal da conexão e marca `close_connection = True`. Erros de validação, fila, disco e aplicação continuam seguindo os códigos HTTP já definidos. Assim, um cancelamento do cliente não gera traceback no servidor nem altera o resultado de um trabalho que já foi aceito.

A regressão `test_post_desconexao_do_cliente_nao_vaza_excecao` cobre as três exceções e verifica que o stream de entrada volta ao objeto original. A decisão segue a documentação do Python sobre `BaseHTTPRequestHandler` e `socketserver`, que delega o tratamento de exceções do handler ao servidor, e a orientação do OWASP para tratar falhas de entrada de forma controlada:

- https://docs.python.org/3/library/http.server.html
- https://docs.python.org/3/library/socketserver.html
- https://cheatsheetseries.owasp.org/cheatsheets/Denial_of_Service_Cheat_Sheet.html
