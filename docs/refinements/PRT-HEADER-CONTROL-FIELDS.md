# Validação dos campos de controle do cabeçalho PRT

O cabeçalho PRT possui doze inteiros little-endian. Além da assinatura e das dimensões, o gravador local emite os valores fixos `0, 0, 1, 0` nas posições 6, 9, 10 e 11 (contagem iniciada em zero). O leitor agora rejeita arquivos que divergem desses valores.

Essa checagem evita classificar como arquivo AutoRIP legível um PRT com campos de controle incompatíveis. Ela não valida a compatibilidade do formato com impressoras ou controladores. O layout continua inferido e requer prova física antes de uso em produção, como descrito no README.

A regressão parametrizada em `tests/test_prt.py` altera cada posição individualmente e confirma a rejeição, mantendo os cabeçalhos emitidos por `make_header` válidos.
