# Leitura fatiada de PRT

`autorip.prt.read_rows` valida o cabeçalho e o tamanho total do arquivo, mas mapeia somente o intervalo de linhas solicitado. O offset começa no plano correspondente a `y0`, e o `memmap` recebe a forma exata de `(y1 - y0, n_channels, plane_bytes)`.

Isso evita criar um mapeamento do PRT inteiro para ler uma única tira. A mudança mantém o formato e os bytes dos arquivos produzidos; ela altera apenas o tamanho do intervalo mapeado durante consultas de leitura. Também evita que uma consulta pequena dependa do espaço de endereçamento necessário para mapear um PRT completo, o que é relevante em sistemas de 32 bits e ao inspecionar arquivos grandes.

O teste `test_read_rows_mapeia_somente_o_intervalo_solicitado` verifica o offset e a forma efetivamente usados no `memmap`, além de confirmar que os dados da tira continuam iguais.

A referência do NumPy descreve `memmap` como uma forma de acessar segmentos de arquivos grandes sem ler o arquivo inteiro e registra a limitação de 2 GiB em sistemas de 32 bits: https://numpy.org/doc/stable/reference/generated/numpy.memmap.html
