# Fila do AutoRIP: guia rápido

## Fila de RIP

Cada arte que chega vira um trabalho. A lista mostra o mais novo em cima; o
texto **Nº a processar** diz a ordem real.

| Botão | O que faz |
| --- | --- |
| Ⅱ Pausar | Pausa o trabalho. Se estiver em processamento, ele para com segurança e recomeça do início ao retomar. |
| ▶ Retomar | Volta a fila um trabalho pausado. |
| ✕ Cancelar | Cancela; a arte vai para a pasta de erros para revisão. |
| ⏭ Próximo | Passa o trabalho para o primeiro lugar da espera. |
| Antes / Depois | Troca o trabalho com o vizinho na ordem de processamento. |
| Ⅱ Parar fila | Pausa todos os trabalhos na fila e o que está em processamento. |
| ▶ Liberar tudo | Retoma todos os pausados e segurados. |

Só trabalhos **na fila** mudam de posição; o que está em processamento e os
pausados ficam onde estão.

### Segurar trabalhos até liberar

Em **Configurações › Modo automático**, ligue **Segurar trabalhos novos até eu
liberar**. Cada arte nova entra pausada com o aviso *Aguardando liberação*.
Clique em **▶ Liberar** no trabalho, ou em **▶ Liberar tudo**.

Para processar sozinho num horário (por exemplo, à noite), preencha
**Liberar os segurados sozinho às** com `HH:MM`. A liberação acontece uma vez
por dia, quando o relógio passa desse horário com o AutoRIP aberto. Abrir o
programa depois do horário não libera nada de surpresa. Trabalhos pausados à
mão não são liberados pelo horário.

## Fila de impressão

Lista os `.PRT` prontos que o PrintExp ainda vai imprimir, do mais antigo
para o mais novo.

- **💧** estima o gasto do PRT: gotas e cobertura de cada canal e o filme usado.
  Para ver mililitros, informe o volume das gotas (pequena, média e grande, em
  picolitros) em **Configurações › Impressão**. Com o preço da tinta (R$ por
  litro) e do filme (R$ por m²), mostra também o custo. É uma estimativa pelo arquivo;
  o gasto real depende da cabeça, das limpezas e da manutenção.
- **✔ Impresso** move o PRT para a pasta de impressos.
- **🗑** apaga o PRT da fila.

### Histórico e reimpressão

Abra **Histórico de impressos · reimprimir** no fim do cartão. Ele lista os 40
PRTs marcados como impressos mais recentes. **↻ Reimprimir** coloca uma cópia
nova no fim da fila de impressão, sem apagar o histórico e sem sobrescrever
outro arquivo (se o nome já existe, ganha um sufixo).

### Relatório do dia

**📄 Relatório de hoje (CSV)** baixa uma planilha com cada RIP, impressão,
reimpressão e envio ao PrintExp do dia, com medidas e duração. O AutoRIP
guarda um arquivo por mês na pasta `relatorios` dos dados do programa; ele
abre direto no Excel em português.
Campos de texto que começam com um marcador de fórmula, mesmo após espaços,
são exportados como texto para que a planilha não os execute.

A última coluna, **Conta**, diz quem fez cada coisa: no RIP, Erro e Cancelado,
a conta de quem enviou a arte; no Impresso, Reimpressão e envio TCP, a conta
logada quando a ação aconteceu. O cartão do trabalho mostra 👤 com a conta, e
as integrações recebem `operator` no webhook e "Conta:" na descrição dos
cartões. Sem conta logada, a coluna fica vazia.

Quando o **agente PrintExp** move um PRT impresso sozinho, o AutoRIP percebe o
arquivo novo na pasta de impressos (confere a cada 30 s, com o painel aberto)
e o registra como *Impresso (agente)*, com as medidas do PRT. O agente leva o `.meta.json` junto; com um
agente antigo, o AutoRIP faz isso por ele ao registrar a impressão.

## Aviso de arte repetida

Quando a mesma arte (conteúdo idêntico) entra de novo na fila com a mesma largura dentro de 24 horas, o
trabalho mostra **⚠ arte repetida** e o log registra de qual arquivo ela é cópia. O aviso não bloqueia nada:
pode ser uma reposição intencional. Serve para conferir antes de imprimir em dobro. A janela de 24 horas
sobrevive a um reinício do AutoRIP (fica em `artes_recentes.json`). Reenviar o mesmo arquivo pela hot folder
conta como repetição; só a recuperação automática de um trabalho interrompido não conta.
O aviso também segue para as integrações: o webhook `rip_done` ganha o campo `repeated_of`, e os cartões
de Trello, Notion e Jira trazem uma linha de atenção.

## Pouco espaço em disco

Quando a pasta de saída (ou a temporária, se configurada) fica com menos de 3 GB livres, o cabeçalho do painel
mostra **💾 N GB livres na pasta …**. Libere espaço antes que um RIP falhe; o RIP também confere o espaço
necessário para cada PRT antes de começar.

## Limpeza de impressos antigos

Em Configurações › Pastas, **Apagar PRTs impressos com mais de N dias** (0 = nunca, o padrão) apaga, uma vez
por hora, os PRTs da pasta de impressos cuja impressão passou de N dias, junto com o `.meta.json`. Só arquivos
`.PRT` comuns daquela pasta (sem subpastas nem atalhos); um PRT preso pelo PrintExp fica para a próxima hora.
O log informa quantos foram apagados e quanto espaço voltou.

## Resumo do dia

Ao abrir **Histórico de impressos**, a linha do relatório mostra o resumo de hoje (dia do computador do
AutoRIP): quantos RIPs, quantos impressos (painel e agente), reimpressões, erros, cancelados e os m² de filme
impressos. Erros e cancelamentos também entram no relatório CSV.

Com contas, a mesma linha mostra a produção de cada pessoa, por exemplo
`👤 Gabriel: 12 RIPs, 9 impressos · 👤 Thomas: 5 RIPs, 5 impressos`. Os RIPs contam para quem enviou a arte, e os
impressos para quem estava logado ao marcar. Linhas sem conta, inclusive as de antes da v0.8.102, entram só no
total.

## Diagnóstico para o suporte

Em Configurações, **🩺 Diagnóstico** baixa um arquivo `autorip-diagnostico-….json` com a versão, o sistema,
as configurações (tokens, chaves, contas de IA, e-mail do Jira e o caminho do webhook ficam ocultos), a fila,
o espaço em disco das pastas e o log recente. Envie esse arquivo junto com a descrição do problema.

## Tempo estimado da fila

Depois de três RIPs, o título **Fila de RIP** mostra **≈ N min**: o tempo restante do trabalho em andamento mais a
mediana dos últimos 20 RIPs vezes o número de trabalhos esperando. A mediana ignora um RIP fora da curva.

## Tentar de novo

Um trabalho com **erro** ou **cancelado** guarda a arte na pasta de erros. Enquanto ela estiver lá, o trabalho
mostra **↻ Tentar de novo**: a arte volta para a fila com a mesma largura, como um trabalho novo. Dá para
corrigir o arquivo na pasta de erros (mesmo nome) antes de tentar. Se a arte saiu da pasta, o botão avisa e some.

Mesmo depois de reiniciar o AutoRIP, abra **Pasta de erros · voltar para a fila** no cartão da hot folder: ele lista
as artes da pasta de erros e **↻ Voltar para a fila** devolve cada uma, com a largura do campo de envio (vazio =
largura da arte). A lista também mostra, marcadas com **· recuperação**, as artes que o AutoRIP guardou em
`archive_recovery_erros` quando não conseguiu mover para a pasta de erros (artes que deram certo nunca entram aí). A lista mostra o nome real do arquivo, então
`camisa:azul.png` e `camisa_azul.png` aparecem diferentes.

## Refazer em outro tamanho

**Concluídos · refazer em outro tamanho**, no cartão da hot folder, lista as últimas 60 artes da pasta de
concluídos, pela hora em que terminaram (mais recentes primeiro). **↻ Refazer** copia a arte para a fila com a largura do campo de envio (vazio =
largura da arte): o original continua arquivado, então dá para refazer quantas vezes quiser. Ao terminar, a cópia
também vai para concluídos, com nome livre (nada é sobrescrito).

## Sair do painel

No fim das **⚙ Configurações**, **🚪 Sair / trocar de conta** desloga a conta no computador e nos celulares ligados
a ele, para outra pessoa entrar com a sua conta. A mesma linha mostra quantos aparelhos estão conectados agora (usaram
o painel nos últimos 10 minutos) e, se houver mais, quantas sessões estão salvas no total: o computador ganha uma
sessão nova a cada abertura do programa. Com mais de uma sessão aparece **📵 Desconectar outros aparelhos**: encerra a sessão de todos os outros (use se perdeu um
celular) sem deslogar quem clicou nem trocar a conta do computador. O computador do AutoRIP volta sozinho ao
reabrir o programa; os celulares pedem a senha de novo ou um novo QR.
O QR do **Conectar celular** vale 10 minutos até ser escaneado: uma foto antiga dele não dá acesso. Depois de
escaneado, o celular fica logado como os outros aparelhos.

Se o arquivo de contas (`accounts.json`, na pasta de dados do AutoRIP) estiver corrompido, o AutoRIP abre mesmo
assim, guarda uma cópia `accounts.json.corrompido-<data>` e avisa na tela de login e no Registro. Nesse caso a nova
primeira conta só pode ser criada no próprio computador do AutoRIP. Se o arquivo estiver travado (antivírus,
backup), as contas ficam só leitura até o programa ser reaberto, e nada é gravado por cima.

## Observação do trabalho

Dá para escrever a observação já no **📤 Enviar arquivos** (campo *Observação*, vale para todas as artes do envio;
sobrevive a reinício) ou depois, no cartão. Cada trabalho tem **📝 Observação**: uma linha livre (cliente, número do pedido…), com até 120 caracteres. Ela aparece
no cartão, na coluna **Observação** do relatório CSV (RIP, Erro e Cancelado) e nas integrações (`note` no webhook,
"Obs.:" na descrição dos cartões). Deixe vazio para apagar. Dá para mudar até o trabalho terminar; depois disso o relatório e as integrações já
foram gravados e o botão some. Para chegar às integrações mesmo se o AutoRIP reiniciar no meio do RIP, escreva a
observação antes do trabalho começar. Em artes enviadas pelo painel a observação sobrevive a um reinício antes do
RIP; em artes que entraram pela hot folder, a observação escrita no cartão se perde nesse caso.

A observação também vai para o `.meta.json` do PRT: aparece no **Histórico de impressos** (e a busca encontra por
ela, por exemplo pelo nome do cliente) e na linha **Impresso** do relatório.

Com contas, o `.meta.json` também guarda quem enviou a arte: o histórico mostra **👤 Nome** em cada PRT, e a busca do
histórico encontra pelo nome da conta (por exemplo, digite "thomas" para ver só o que o Thomas enviou).

Planilhas de meses anteriores continuam com 7 colunas; a coluna nova aparece a partir da primeira linha gravada
nesta versão.
