# PrintExp dentro do AutoRIP

Na janela do AutoRIP no Windows, o botão **🖨 PrintExp** abre a aba com o
próprio PrintExp encaixado: é o mesmo programa, com os mesmos parâmetros, só
que dentro da janela do AutoRIP.

- **Fica na aba o tempo todo.** Com o PrintExp aberto, o AutoRIP o encaixa
  sozinho (quando você está usando o AutoRIP) e o mantém encaixado.
- **← AutoRIP** (ou `Esc`) volta para a fila sem desencaixar: o PrintExp fica
  logo atrás da janela do AutoRIP, e o botão 🖨 PrintExp o mostra de novo na
  hora, sem minimizar nem piscar.
- Se você trouxer o PrintExp para a frente pela barra de tarefas ou por
  Alt+Tab, o AutoRIP abre a aba PrintExp.
- **Desencaixar** devolve a janela normal do PrintExp (título, bordas e
  posição de antes) até você abrir a aba de novo.
- **Diagnóstico** lista as janelas do PrintExp que o AutoRIP enxerga e copia o
  texto, para enviar ao suporte se a aba ficar vazia.

## Requisitos

- **No mesmo computador**: o AutoRIP e o PrintExp precisam rodar no mesmo
  Windows.
- **Na janela do AutoRIP**: o botão só aparece na janela própria do AutoRIP,
  não no navegador nem no celular.
- **Com o mesmo nível de privilégio.** Se o PrintExp abre como administrador
  (aparece o escudo do Windows), o AutoRIP também precisa abrir assim. O
  Windows impede que um programa comum mexa na janela de um programa de
  administrador (UIPI). Para abrir como administrador:
  - clique com o botão direito no atalho do AutoRIP › **Executar como
    administrador**;
  - ou, para valer sempre: botão direito no atalho › **Propriedades ›
    Atalho › Avançado › Executar como administrador**.

  Sem isso, a aba explica o problema e não mexe em nada.

## Abrir o PrintExp com os parâmetros salvos

**Abrir PrintExp** usa o que já existe no computador, nesta ordem:

1. o atalho ou `PrintExp.exe` informado em *Configurações › Conexão PrintExp ›
   Atalho ou PrintExp.exe para a aba PrintExp*;
2. um atalho com nome começando por "PrintExp" na Área de Trabalho ou no menu
   Iniciar (do usuário ou de todos os usuários). O atalho do agente
   (`PrintExpAgent`) é ignorado.

O atalho é aberto como num clique duplo: mantém a pasta de trabalho e os
argumentos dele. O PrintExp lê as configurações salvas na própria pasta (por
exemplo, o `Project.ini`). Se ele pede administrador, o Windows pergunta. Se o
PrintExp já está aberto, nada é aberto de novo: o AutoRIP só encaixa a janela.

## Como funciona e por que é seguro

- O AutoRIP escolhe a janela principal do PrintExp (a maior janela de programa
  do processo PrintExp). Janelas invisíveis, de ferramenta, pequenas e diálogos
  ficam de fora; em programas Delphi, a janela de aplicação invisível de
  tamanho zero é ignorada. Depois de encaixar, o AutoRIP confere se a janela
  apareceu na aba; se não, devolve tudo ao normal e avisa.
- A janela principal do PrintExp perde a barra de título e as bordas. Ela fica
  posicionada exatamente sobre a área da aba e acompanha o AutoRIP quando ele é
  movido, redimensionado ou maximizado.
- Quando o AutoRIP é minimizado, o PrintExp também é (continua na barra de
  tarefas).
- Diálogos do PrintExp (alinhamento, limpeza, configurações) abrem como sempre,
  por cima.
- **O PrintExp nunca é fechado pelo AutoRIP.** Ao desencaixar ou fechar o
  AutoRIP, a janela volta ao normal, com título, bordas e a posição de antes.
- A janela **não** vira filha da janela do AutoRIP (`SetParent`). Se virasse,
  um fechamento ou travamento do AutoRIP destruiria a janela do PrintExp junto,
  e isso poderia parar uma impressão.
- Se o AutoRIP cair com o PrintExp encaixado, o PrintExp continua funcionando,
  só sem a barra de título. Na próxima abertura, o AutoRIP restaura a janela
  pelo arquivo `printexp_overlay.json`.

## Limites conhecidos

- O AutoRIP procura a janela pelo nome do processo (`PrintExp*.exe`). Se a sua
  instalação usa outro nome de executável, avise: dá para incluir.
- Com mais de um PrintExp aberto, o AutoRIP encaixa a maior janela.
- Atalhos de teclado do PrintExp funcionam depois de clicar dentro dele.
- Ainda não foi testado no seu PrintExp e no seu Windows. Confira na primeira
  vez:
  - a posição e o tamanho;
  - o redimensionamento;
  - minimizar e restaurar;
  - voltar ao AutoRIP;
  - fechar o AutoRIP com o PrintExp encaixado.
