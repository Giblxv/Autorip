# Verificação da integração TCP com PrintExp

O AutoRIP gera arquivos PRT e mantém uma fila de arquivos. Desde a v0.8.91 ele
tem um **envio experimental** (desligado por padrão, seção abaixo) que manda os
bytes do PRT, sem cabeçalho, ao receptor TCP do PrintExp. O protocolo real do
receptor ainda não está documentado; o teste do usuário vai dizer se basta.
O usuário informou que sua instalação do PrintExp aceita TCP; IP, porta e versão
ainda precisam ser informados para validar a integração real.

## Evidência encontrada

O [guia da Ricoma](https://support.ricoma.com/hc/en-us/articles/40213625226771-DTF-Aire-PrintExp-Hosonsoft-Software-Installation)
orienta selecionar LINK TCP durante a instalação. Isso confirma uma modalidade
de comunicação, mas não documenta o formato dos pacotes de um cliente RIP.

Uma [distribuição pública PrintExp 5.7.6.5.103, de 2022](https://cncu.co.za/Other-Softwares/AM.CO.ZA%20PrintEXP%20Printer%20Control%20%26%20Alignment%20Software/PrintExp_X64_V5.7.6.5.103.BS_20220530/)
lista `NWReceive.exe`, `NWReceiveProc.dll` e `TcpIp.dll`. Seu
[Project.ini](https://cncu.co.za/Other-Softwares/AM.CO.ZA%20PrintEXP%20Printer%20Control%20%26%20Alignment%20Software/PrintExp_X64_V5.7.6.5.103.BS_20220530/Project.ini)
separa três configurações:

| Seção | Valores dessa distribuição | Comentário no arquivo |
| --- | --- | --- |
| `COMM_CONFIG` | `ServerIP=192.168.127.10`, `ServerPort=5001` | Endereço/porta TCP da placa |
| `TCP_IP` | `ADDR=127.0.0.1`, `PORT=9100` | RIP e impressão simultâneos |
| `PLATFORM_CONFIG` | `ENABLE=0`, `TCP_SERVER_PORT=5678`, `TCP_DATA_PORT=5679` | Interface de plataforma desabilitada, com portas separadas para comandos e dados PRN |

São valores de referência de outra distribuição, não as configurações do usuário.
Não justificam escolher automaticamente 9100, 5001 ou 5679 para enviar um PRT.
O endereço de loopback também não prova que o receptor esteja exposto à LAN.

## Dados necessários e validação

- IP do computador que executa o receptor PrintExp/NWReceive, identificado
  separadamente do IP da placa da impressora.
- Versão do PrintExp, porta e modalidade TCP configuradas no PrintExp/FlexiPrint.
- Protocolo documentado/SDK ou exemplo autorizado da troca entre FlexiPrint e
  PrintExp: abertura do trabalho, tamanho/nome, dados, confirmações e encerramento.
- Um PRT de teste já aceito pela mesma versão do PrintExp, para separar problemas
  de transporte de problemas do formato raster.

Primeiro deve ser verificada a conexão, sem enviar trabalho. No Windows da mesma
rede, o comando é `Test-NetConnection -ComputerName IP -Port PORTA`, usando os
valores reais. Uma conexão TCP estabelecida não confirma aceitação do PRT ou
impressão concluída. A confirmação depende da resposta do protocolo/aplicativo.

O teste de compatibilidade deve rodar no computador do usuário ou por acesso de
rede autorizado; o ambiente de desenvolvimento em nuvem não alcança sua LAN
automaticamente. Não foi feita conexão à impressora ou enviado arquivo nesta
verificação.

Para localizar a porta no Windows, abra o PrintExp/NWReceive no modo de recepção
e consulte os listeners desses processos no PowerShell:

```powershell
$printExpIds = @(Get-Process -Name 'PrintExp*', 'NWReceive*' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
Get-NetTCPConnection -State Listen | Where-Object { $_.OwningProcess -in $printExpIds } | Select-Object OwningProcess, LocalAddress, LocalPort
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' } | Select-Object InterfaceAlias, IPAddress
```

Use o IP da interface conectada à mesma rede do computador que enviará os
arquivos. `0.0.0.0` e `::` são endereços de escuta, não o IP a configurar no
cliente; `127.0.0.1` e `::1` restringem aquela escuta ao próprio computador. Se não
aparecer um listener, confirme o modo de recepção e o nome real do processo.
Essas consultas não enviam dados nem identificam o protocolo dos trabalhos.

Após identificar o protocolo, o cliente poderá transmitir em blocos, limitar
tempo de conexão/envio e registrar confirmações. Reenvio automático de uma
transferência incerta precisa considerar duplicação de trabalhos.

## O que mais se sabe (pesquisa de dez/2026)

- Um projeto que roda o PrintExp no Wine descreve o PrintExp como o próprio
  receptor de porta bruta do RIP: "PrintExp also serves as the raw port
  listner TCP interface for your raster image processor(RIP)", e "The print
  job is sent to PrintExp(listening on 9100), not directly to the printer".
  Por padrão ele só escuta em `localhost:9100`; para aceitar outro computador
  é preciso mudar o `project.ini` para `0.0.0.0`
  ([dounix/hoson](https://github.com/dounix/hoson)).
- O manual do PrintEXP da Hosonsoft cita 9100 como porta padrão
  ([manual](https://cncu.co.za/Other-Softwares/AM.CO.ZA%20PrintEXP%20Printer%20Control%20&%20Alignment%20Software/PrintEXP%20Printing%20Software%20Instruction.pdf)).
- O PrintBridge, ferramenta de terceiros, só repassa o tráfego da porta 9200
  para `127.0.0.1:9100`, o que reforça o modelo de fluxo bruto
  ([PrintBridge](https://support.printfactory.cloud/portal/en/kb/articles/printbridge)).

Nenhuma dessas fontes publica o formato exato (cabeçalho, confirmação). Com o
AutoRIP e o PrintExp no mesmo computador, o ponto de partida mais provável é
`127.0.0.1` e porta `9100`, que já é o padrão do AutoRIP.

## Envio experimental (v0.8.91)

Em **Configurações › Conexão PrintExp**, marque *Enviar ao PrintExp por TCP
(experimental)* e informe o IPv4 e a porta do receptor. Com o PrintExp no mesmo
computador, use `127.0.0.1` (único endereço de loopback aceito; os demais
destinos precisam ser IPv4 privados da rede local). Cada trabalho **pronto**
ganha o botão **📡 Enviar ao PrintExp**.

O que o envio faz (`autorip/printexp_tcp.py`):

1. conecta em até 5 s;
2. manda o arquivo `.PRT` inteiro, em blocos de 1 MiB, sem cabeçalho;
3. fecha o lado de escrita e espera até 3 s no total por uma resposta (até 4096 bytes), mesmo se o receptor continuar enviando dados; se não conseguir sinalizar o EOF, o resultado fica incerto e o painel pede conferência antes de reenviar;
4. registra no log os bytes enviados, o tempo e a resposta (texto e hex).

Antes de transmitir, o AutoRIP compara a identidade e os metadados do arquivo
com a captura feita antes da conexão. Se o caminho for substituído, mesmo por
outro PRT do mesmo tamanho, o envio é recusado.

Ele nunca reenvia sozinho: um envio interrompido pode já ter criado um trabalho
no PrintExp, então o botão pede confirmação antes de mandar de novo. Só um envio
roda por vez. Uma conexão aceita **não prova** que o PrintExp aceitou o PRT:
confira a fila do PrintExp depois de cada teste.

Teste sugerido: um PRT pequeno (5×5 cm), com a porta encontrada pelo comando do
PowerShell acima. Se o PrintExp não reagir ou mostrar erro, anote a linha
`PrintExp TCP:` do log e a mensagem do PrintExp; o formato provavelmente pede um
cabeçalho, e esses dados ajudam a descobrir qual.
