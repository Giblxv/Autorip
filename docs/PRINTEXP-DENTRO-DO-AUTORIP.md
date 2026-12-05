# PrintExp dentro do AutoRIP

Na janela do AutoRIP no Windows, o botão **🖨 PrintExp** abre uma aba com o
próprio PrintExp encaixado: é o mesmo programa, com os mesmos parâmetros, só
que dentro da janela do AutoRIP. **✕ Voltar ao AutoRIP** (ou `Esc`) devolve o
PrintExp à janela normal dele.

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

- A janela principal do PrintExp perde a barra de título e as bordas. Ela fica
  posicionada exatamente sobre a área da aba e acompanha o AutoRIP quando ele é
  movido, redimensionado ou maximizado.
- Quando o AutoRIP é minimizado, o PrintExp também é (continua na barra de
  tarefas).
- Diálogos do PrintExp (alinhamento, limpeza, configurações) abrem como sempre,
  por cima.
- **O PrintExp nunca é fechado pelo AutoRIP.** Ao sair da aba ou fechar o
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
