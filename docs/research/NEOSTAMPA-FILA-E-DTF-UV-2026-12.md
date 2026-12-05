# Estudo: fila de impressão do neoStampa Delta e impressão DTF UV (dez/2026)

## Como as informações foram levantadas

As páginas da Inèdit (inedit.com e a base de conhecimento inedit.freshdesk.com)
não abriram neste ambiente: a rede não libera esses sites. Os fatos abaixo vêm
dos resumos de busca dessas páginas e de manuais antigos (neoStampa 8). A fonte
de cada um está indicada. Confira os nomes de botões na versão instalada: eles
mudam entre o neoStampa 8, o 10+ e o Delta (v24).

## 1. Como funciona a fila do neoStampa

### Peças
- **Print Server**: é a "estação de RIP" do neoStampa. Ligado como fila padrão,
  ele abre uma janela que fica esperando trabalhos novos. A porta é atribuída
  automaticamente, a partir de 49090. A opção *Auto* liga o Print Server junto
  com o neoStampa. Fonte: artigo "Print Server as default neoStampa printing
  queue" (KB Inèdit).
- **Queue Manager** (neoStampa Delta): usa a mesma tecnologia do Print Server
  para mandar cada trabalho à impressora certa. Ele adiciona, desativa e move
  trabalhos entre filas com um clique, e cada impressora precisa da própria
  licença. Fonte: página do produto neoStampa (inedit.com).
- **Uma fila por impressora de produção**: os pedidos pendentes são separados
  em filas conforme a impressora que vai produzi-los, e as filas podem ser
  acessadas remotamente. Fonte: artigo da Inèdit sobre RIP para DTG. Revendas
  citam prioridade por fila, mas isso é material de marketing.

### Ciclo de um trabalho
1. **Entrada**: o trabalho chega pela vista de impressão (*Print*, que abre as
   *RIP Options*) ou por uma **hot folder**. A hot folder só imprime sozinha com
   a opção **Active** ligada. Há um artigo na KB sobre "por que a hot folder
   parou de processar". Fonte: KB "neoStampa's Printing Job Queue" e manual.
2. **Ativação**: um trabalho que chega na fila **não imprime até ter a caixa de
   seleção marcada**. Trabalhos enviados já "habilitados" pulam essa etapa e
   começam sozinhos. Fonte: KB "neoStampa's Printing Job Queue".
3. **RIP e impressão**: marcar um ou mais trabalhos inicia o RIP. Uma coluna de
   estado acompanha o progresso de cada trabalho, e a barra *Job Queue*, embaixo
   da janela, mostra os estados dos trabalhos em processamento. Fonte: KB
   "Print Jobs Load and Rip (Print Server)".
4. **Contadores**: as colunas do Print Server contam trabalhos ativos,
   pendentes, impressos e **programados** (agendados). Fonte: KB "Print Server
   Configurations and Settings".
5. **Controles da fila**: iniciar ou parar a fila inteira, pausar o trabalho
   selecionado, cancelar, **reordenar** e limpar os concluídos ou todos. Fonte:
   manual neoStampa 8.
6. **Relatório**: o Print Server imprime uma lista dos trabalhos impressos
   juntos, sob demanda ou automaticamente. Fonte: manual neoStampa 8.
7. **Arquivo e reimpressão**: o trabalho concluído é arquivado e sai da fila.
   Ele pode ser reimpresso pelo **Printing History**. Fonte: KB "Reprinting
   Archived Print Jobs".

## 2. O que o AutoRIP já faz e o que falta

| neoStampa | AutoRIP hoje (v0.8.87) | Falta |
|---|---|---|
| Hot folder com opção Active | Hot folder com *Modo automático* (liga e desliga) | — |
| Fila com estados e progresso | Estados `fila`, `processando`, `pausando`, `pausado`, `cancelando`, `cancelado`, `erro`, `pronto`, com barra de progresso | — |
| Pausar, cancelar, retomar | `pause`, `resume`, `cancel` por trabalho (`/api/jobs/control`) | Parar e iniciar a **fila inteira** num botão |
| **Ativação manual** (marcar para imprimir) | Tudo que entra é processado | Opção "segurar trabalhos novos até eu liberar" |
| Reordenar e priorizar | Ordem de chegada | Subir e descer na fila; prioridade |
| Várias filas, uma por impressora | Uma fila e um PrintExp | Fila por impressora (quando houver mais de uma) |
| Trabalhos programados | — | Agendar a liberação |
| Histórico e reimpressão | Lista de impressos (`/api/prints`: marcar como impresso, apagar) | "Reimprimir" a partir do histórico |
| Relatório da lista de trabalhos | Webhook, Trello, Notion e Jira ao concluir | Relatório imprimível ou CSV do dia |
| Custo por trabalho (citado por revendas) | Medidas do PRT | Estimativa de tinta e filme por trabalho |

Sugestão de ordem para trazer o que falta, do mais útil para o menos útil:
1. Segurar e liberar (ativação manual), mais parar e iniciar a fila inteira.
2. Reordenar a fila: subir, descer, para o topo.
3. Reimprimir pelo histórico.
4. Estimativa de tinta e filme por trabalho (pontos por canal no PRT × volume
   da gota).
5. Fila por impressora, quando houver mais de um PrintExp.

## 3. DTF UV: como funciona e o que foi implementado

### Como funciona
- O adesivo UV DTF usa dois filmes. A impressora imprime no **filme A**, que
  tem cola. Depois o **filme B** (transferência) é laminado por cima. Na
  aplicação, o verso do filme A sai, a cola gruda no objeto e o filme B é
  retirado.
- As camadas ficam, da cola para fora, nesta ordem: **branco** (opacidade
  sobre o objeto), **cor (CMYK)** e **verniz** (camada transparente, brilho e
  proteção). A maioria das fontes indica a ordem branco → cor → verniz. Algumas
  (como um guia da xTool) imprimem a cor antes do branco. Todas põem o verniz
  por último. Fontes: guias da mtutech ("UV DTF Printing Workflow", "UV DTF
  Printer with White Ink and Varnish"), xTool ("UV DTF transfers"), Coldesi
  (instruções dos filmes A e B).
- O verniz costuma ter **a mesma forma do branco**. RIPs como Wasatch e
  ErgoSoft geram essas camadas a partir da transparência da arte. Fontes:
  Wasatch SoftRIP (CalcompGS UVDTF-24) e ErgoSoft ("Printing White Ink or
  Finish").
- **Espelho**: a arte é vista pelo mesmo lado em que foi impressa (o filme B
  sai por cima). Por isso o DTF UV **não** espelha. O DTF de tecido espelha
  porque é prensado com a face para baixo.
- **Ordem das camadas**: no PRT, cada camada é só um canal (plano). Quem decide
  a ordem de deposição (branco → cor → verniz) é o PrintExp e a placa, pela
  configuração de cabeças e canais. Configure isso no PrintExp.

### O que o AutoRIP faz agora
- Configuração `print_mode`: `"dtf"` (padrão, como antes) ou `"dtf_uv"`. No
  painel: **Tipo de impressão**.
- No DTF UV, a camada de branco (com o mesmo recuo, furos fechados, densidade
  e tamanho de gota) é **duplicada** no plano `varnish_plane` (padrão: plano 5;
  no painel: **Canal do verniz no PRT**). Os demais planos ficam idênticos aos
  do DTF.
- Ao escolher DTF UV no painel, o espelho é desligado (e religado ao voltar
  para DTF). O espelho continua editável.
- Validação: o DTF UV exige o branco automático ligado, e o canal do verniz não
  pode ser um dos canais de branco.

### A confirmar na impressora
- Em que canal do PrintExp a cabeça de verniz está ligada. Ajuste
  `varnish_plane` para esse canal.
- A ordem branco → cor → verniz na configuração de cabeças do PrintExp.
- Uma prova de impressão com o filme A + B antes da produção.
