# AutoRIP 0.8.117 — automação de pré-impressão DTF / DTF UV

O AutoRIP organiza uma etapa de pré-impressão: importa artes raster, converte cores, prepara a base branca e gera arquivos `.PRT` para fluxo com PrintExp. Ele não substitui o software/driver do fabricante e **o formato PRT deste projeto foi inferido de uma referência, não de uma especificação oficial**. Antes de produção, valide em uma impressora de teste: abertura no PrintExp, ordem de canais, dimensão, escala, branco, orientação e densidade. Comece com material de baixo custo; o arquivo pode não ser compatível com todo equipamento.

## Fluxo de processamento

`PNG / TIFF / JPEG / WebP → orientação EXIF → conversão ICC (se configurada) → meio-tom de 2 bits → CMYK + base branca → arquivo PRT`

O formato de saída configurado por padrão usa 12 canais, 720 × 2400 dpi, canais de cor K/C/M/Y e branco no plano 4. Esses parâmetros e o perfil precisam corresponder à impressora, tinta, filme e PrintExp utilizados. A conversão sem perfil ICC é genérica; para consistência de cor, configure um perfil apropriado. Um perfil inexistente ou inválido é informado e interrompe o RIP — não há fallback silencioso.

**PrintExp dentro do AutoRIP:** na janela do AutoRIP no Windows, o botão **🖨 PrintExp** encaixa o próprio PrintExp numa aba (mesmo programa, mesmos parâmetros, aberto pelo atalho que já existe no computador). O PrintExp nunca é fechado pelo AutoRIP. Se o PrintExp roda como administrador, abra o AutoRIP como administrador também. Veja [PRINTEXP-DENTRO-DO-AUTORIP](docs/PRINTEXP-DENTRO-DO-AUTORIP.md).

**Fila no controle:** mude a ordem do RIP (⏭ Próximo, Antes, Depois), pare e libere a fila inteira, segure trabalhos novos até liberar (inclusive num horário programado), estime tinta e filme de cada PRT (💧), reimprima pelo histórico e baixe o relatório do dia em CSV. Veja [FILA](docs/FILA.md).

**DTF UV:** em *Configurações › Impressão › Tipo de impressão*, escolha "DTF UV". A camada de branco é duplicada como **verniz** no plano escolhido em *Canal do verniz no PRT* (padrão: plano 5), com o mesmo recuo, furos fechados, densidade e gota; o espelho é desligado (o adesivo UV é visto pelo lado impresso). A ordem de deposição (branco → cor → verniz) é configurada no PrintExp. Estudo: [NEOSTAMPA-FILA-E-DTF-UV-2026-12](docs/research/NEOSTAMPA-FILA-E-DTF-UV-2026-12.md).

A base branca respeita o alfa/transparência e oferece controles de densidade, recuo (choke) e preenchimento de furos. Não é um removedor de fundo: arquivos com fundo opaco continuam tendo fundo opaco. Prefira artes com transparência real e revise a máscara antes de imprimir.

## Instalação e execução

### Windows

1. Instale Python 3.10+ e Inno Setup 6.
2. Execute `build_windows.bat` para gerar o executável one-file `dist\AutoRIP\AutoRIP.exe` e, com o Inno Setup 6 instalado, o instalador único `Output\AutoRIP_Setup.exe`.
3. Para preparar o pacote em um computador conectado e compilar depois sem internet, use `preparar_offline.bat` e, no computador de build, `build_windows_offline.bat`.

Também existe o workflow **Build Windows** no GitHub Actions. Em uma tag `v*`, ele compila em Windows e publica uma release com `AutoRIP.exe`, `PrintExpAgent.exe`, `AutoRIP_Setup.exe` e `SHA256SUMS.txt`; a versão mais nova está sempre em [Lançamentos](https://github.com/Giblxv/Autorip/releases/latest). O executável one-file é portátil, mas o instalador é a opção recomendada para instalação, atalhos e configuração inicial.

O RIP, a conversão ICC, o meio-tom, as integrações e a geração do `.PRT` rodam localmente no computador usando a conexão de internet do próprio Windows quando necessário. O executável Windows abre por padrão o **painel completo em uma janela nativa do Windows** (WebView2, o motor do Edge incluído no Windows 10/11), sem aba de navegador: fila, configurações, planejamento da folha e animações. Fechar a janela encerra o AutoRIP, com confirmação; o botão **⏻ Encerrar** do painel também fecha a janela. Sem WebView2, o programa abre a janela simples de status. A janela simples continua disponível no atalho **AutoRIP (modo direto)** ou com `AutoRIP.exe --direct` (`--headless` é aceito como alias), e `AutoRIP.exe --web` abre o painel no navegador. A velocidade depende principalmente de CPU, memória, resolução, tamanho da arte e perfil ICC.

O botão **⏻ Encerrar** do painel encerra o servidor local de forma segura. Quando não há produção ou integrações ativas, o painel também encerra automaticamente o servidor depois de aproximadamente 15 segundos sem receber o navegador; o processamento pendente e o modo automático mantêm o servidor ativo.

O instalador é por usuário e não precisa de privilégios administrativos. A configuração inicial fica em `%APPDATA%\AutoRIP\autorip.json`; atualizações não sobrescrevem a configuração existente. Em executáveis Windows, a opção **Avisar quando sair versão nova no GitHub** vem ligada: o AutoRIP procura ao abrir e a cada 6 horas, aceita somente a release oficial, baixa e valida o SHA-256, e mostra no painel o aviso **Nova versão pronta para instalar**. Nada é instalado sem alguém clicar em **⬆ Atualizar agora**; a instalação é recusada enquanto houver RIP em andamento, e o AutoRIP fecha, instala e abre de novo sozinho. **🔄 Procurar atualização** (em Configurações) procura na hora. O modo offline nunca consulta a rede.

### Aplicativo móvel

O cliente Android está em [`mobile/`](mobile/README.md). O cliente Flutter para iPhone/iPad está em [`mobile_ios/`](mobile_ios/README.md); ele abre o painel do servidor em WKWebView e mantém localmente até cinco endereços recentes. O teste e a análise Dart rodam com `flutter test` e `flutter analyze`; gerar/assinar o IPA exige macOS com Xcode.

O instalador Windows e a área **Ajuda** do painel exibem QR codes móveis: Android abre a prévia 0.2.2 com APK padrão e variante Optimized de teste; iPhone/iPad abre o guia até haver IPA assinado publicado. Para conectar os apps à instância local, use **Conectar celular** no painel para gerar o QR de endereço; ele não inclui a senha.

### Python / linha de comando

```bash
python -m pip install -r requirements.txt
python -m autorip                         # abre o painel local
python -m autorip --icc perfil.icc --width-cm 20 arte.png
python -m autorip --force arte.png        # reprocessa intencionalmente uma entrada já concluída
python -m autorip --watch                 # observa a hot-folder
python -m autorip --once                  # processa a hot-folder uma vez
AutoRIP.exe --direct                      # Windows: janela nativa e worker local
```

O painel atende em `127.0.0.1` por padrão; **Conectar celular** permite ativar uma interface LAN específica para o telefone. O modo automático lê a hot-folder, espera os arquivos estabilizarem, reivindica cada arquivo antes do RIP e arquiva a entrada em concluídos ou erros. Um journal local grava o SHA-256 do PRT temporário **antes** da publicação; na retomada, o AutoRIP só associa uma saída ao job se o hash exato e o cabeçalho PRT forem válidos. Um arquivo homônimo não é prova de conclusão. Após uma interrupção, a retomada recria o sidecar de dimensões e reconstitui a outbox de forma idempotente antes de arquivar a entrada. Se o estado for ambíguo, o AutoRIP preserva a entrada para revisão ou a encaminha para erros, em vez de declarar falsamente que um PRT concorrente é seu.

O comando posicional também mantém um journal por entrada em `.autorip_manual` dentro da pasta de saída: uma repetição idêntica é ignorada se já houver sucesso, e um PRT publicado antes de um crash é recuperado por hash sem duplicação. Use `--force` somente quando quiser deliberadamente gerar outra saída; colisões recebem sufixos e não sobrescrevem PRTs existentes. Se o destino estiver indisponível, o programa tenta uma pasta de recuperação e repete a operação de arquivamento com backoff. Ao mudar a hot-folder, trabalhos interrompidos nas pastas anteriores são preservados e recuperados após reinício. Movimentos entre volumes usam cópia temporária e publicação final sem sobrescrita.

No modo contínuo `--watch`, uma falta temporária de espaço não manda a arte para erros: ela fica preservada na pasta interna de processamento e o AutoRIP tenta de novo com intervalos crescentes. Se o PRT já tiver sido publicado antes da falha, o journal permite concluir a recuperação sem gerar uma segunda cópia.

O PRT em produção é gravado como arquivo temporário oculto (`.part`) na pasta de saída. Em **Configurações → Pasta temporária do RIP** (ou na instalação) você pode escolher outra pasta, por exemplo um SSD rápido: no fim, o AutoRIP copia o PRT pronto para a saída como temporário oculto, sincroniza com o disco e publica com rename atômico sem sobrescrita, de modo que o PrintExp nunca vê um PRT parcial. O espaço livre é conferido nas duas pastas. A pasta temporária não pode ficar dentro das pastas de entrada, impressos, concluídos ou erros.

Configure `hot_folder`, `output_folder`, `printed_folder`, `done_folder` e `error_folder` em caminhos distintos e não sobrepostos; aliases por symlink também são rejeitados para evitar ciclos de reprocessamento. Arquivos com o mesmo nome recebem sufixos. O motor e o painel nunca substituem arquivos concorrentes ao publicar `.PRT`. O painel mantém locks de instância, hot-folder e saída; `--watch` usa locks de hot-folder e saída; o CLI posicional mantém lock de saída. Ao alterar a pasta de saída no painel, o lock antigo continua retido enquanto um job ativo a utiliza e é liberado quando ele termina. O painel e os modos CLI gravam sidecar `.meta.json` com dimensões da fila; ele não é lido pelo PrintExp.

## ICC e dados locais

Para cadastrar contas de Manus, DeepSeek, Gemini, OpenAI, Claude e outros serviços, consulte [Contas de IA](docs/AGENTES-IA.md). A seção **Agentes de IA** permite várias chaves por provedor, sem teto de quantidade imposto pelo AutoRIP. Para conectar o telefone por QR, consulte o [guia dos apps móveis](docs/GUIA-APPS-MOVEIS.md).

Selecione o ICC da própria impressora em **Configurações** ou na página do instalador. O AutoRIP não inclui perfis proprietários no repositório/instalador. O perfil fornecido para avaliação foi validado localmente, mas não é redistribuído: configure no seu computador a cópia que você está autorizado a usar.

A configuração da conta e as credenciais das integrações ficam no diretório local do AutoRIP. Em sistemas POSIX, o arquivo é salvo com permissão restrita (`0600`); no Windows, ele herda as permissões da conta. Os segredos não são devolvidos pela API do painel e os campos são write-only. Não publique nem compartilhe `autorip.json`, `auth.json` ou `outbox.json`.

## Segurança, privacidade e rede

- O modo offline vem **ligado por padrão**. O RIP local, a geração de `.PRT` e a fila de impressão funcionam sem rede.
- O servidor local aplica senha de 8 a 128 caracteres, limite de tentativas, token de sessão em memória, validação de origem/CSRF e limites de upload/fila.
- Artes para RIP, enviadas pelo painel ou pela hot folder, aceitam PNG, TIFF, JPEG e WebP (inclusive cinza de 16 bits) sem teto artificial de pixels ou de bytes no upload. O processamento depende da RAM e do disco disponíveis; continuam a validação do formato, a reserva de 128 MiB de disco e os limites representáveis do PRT.
- Integrações externas só funcionam se configuradas e com o modo offline desligado. Tokens não são incluídos em URLs Trello; redirects de APIs com credenciais são bloqueados. Downloads Trello são limitados, validados como imagem e restritos a hosts permitidos.
- Notificações são enfileiradas localmente antes do envio e retentadas por serviço. O AutoRIP conserva avisos pendentes caso um canal falhe ou seja desativado.
- O agente de IA é opcional e só é chamado quando solicitado. Ele recebe parâmetros técnicos permitidos, não chaves, caminhos locais, nomes de arquivo ou conteúdo do registro; pode pesquisar a web e apenas sugere mudanças, sem alterar a configuração.

Desligar o modo offline permite tráfego externo para os serviços que você configurou. Revise os endpoints, as credenciais e as políticas desses serviços antes de habilitá-los.

## Integrações opcionais

Trello pode buscar anexos de imagem de uma lista de entrada e criar cartão de conclusão; Notion, Jira e webhook recebem avisos de trabalhos concluídos. O agente de IA fornece sugestões técnicas. O AutoRIP não envia a imagem original nem faz upload do `.PRT` para essas integrações.

### Hot folder no Google Drive

Com o app oficial **Google Drive para computador** instalado e conectado, o Drive aparece como uma pasta do Windows (normalmente `G:\Meu Drive`). Em **Configurações → Pastas e perfil**, o botão **☁ Usar Google Drive** preenche a hot folder com `Meu Drive\AutoRIP\Entrada`. O instalador oferece o mesmo botão quando detecta o Drive. A pasta é criada ao salvar. Tudo que for enviado a essa pasta (pelo celular, por outro PC ou pelo navegador) entra no RIP assim que termina de sincronizar. Nessa pasta, o AutoRIP espera 2 s de arquivo estável antes de pegá-lo. O AutoRIP não guarda senha nem token do Google. Mantenha a pasta de saída (`.PRT`) num disco local, porque os PRTs são grandes.

## Testes

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Os testes usam imagens sintéticas e servidores HTTP locais simulados; não exigem Drive, credenciais, perfil ICC externo nem impressora. Para o perfil e equipamento reais, faça também a validação física descrita no início deste README.

O workflow do GitHub Actions executa a mesma suíte em pushes e pull requests para `main`.
A suíte também confere se os destinos de arquivo dos links locais nos Markdown do repositório existem; links externos não são acessados.

## Morfologia e desempenho

A versão 0.8.14 incorpora o [patch de morfologia e desempenho](docs/refinements/MORPH-PERFORMANCE.md), que prepara
branco com disco físico por EDT, preserva a largura de uploads após reinício e
melhora o painel. A alteração do branco modifica sua geometria nos cantos; faça
uma prova física antes de usar essa versão em produção.

## Planejamento de folha

No painel, use **Hot folder → Planejar folha**. Selecione as artes, informe
quantidades e larguras, ajuste a largura da folha (até 58 cm), margem e espaçamento
e clique em **Calcular encaixe**. A rotação de 90° é opcional. A altura de cada arte
mantém sua proporção física, considerando os DPI e a orientação lidos do cabeçalho.

O planejador mostra posições, altura e aproveitamento da folha e exporta a prévia
SVG e o planejamento JSON. Usa MaxRects offline, sem precisar instalar `rectpack`,
e permite até 100 peças por cálculo, contando as cópias. O planejamento preserva
as fontes e a fila: não compõe nem envia um PRT. [Detalhes e API](docs/refinements/NESTING.md).

A API anterior de encaixe em folhas fixas continua disponível em `autorip.nesting`
com `nest_sheets` e com as chamadas antigas a `nest`; ela ainda usa `rectpack`.
`autorip.bgremove` é uma biblioteca auxiliar sem ligação ao painel ou à composição
PRT. Instale `requirements-optional.txt` somente para essas funções opcionais.
A remoção de fundo exige `model_path` apontando para um modelo ONNX local
compatível; o AutoRIP não baixa modelos automaticamente.

## Histórico recente

Resumo da campanha de 01–02/12/2026 (v0.8.45 → v0.8.59: medições com artes realistas, o que foi descartado e próximos candidatos): [CAMPANHA-DESEMPENHO-2026-12](docs/refinements/CAMPANHA-DESEMPENHO-2026-12.md).

- **0.8.117:** Corrige a 0.8.116, em que o painel abria travado e ninguém conseguia entrar. Traz tudo da 0.8.116. O painel agora é aberto e usado num navegador de verdade antes de cada lançamento.
- **0.8.116:** A senha não se apaga mais enquanto se digita na tela de entrar e a senha da conta é opcional (conta sem senha entra só no computador do AutoRIP ou pelo QR). Contas mais seguras: trocar senha (inclusive a de outra conta), cadastrar e remover conta pedem a senha de quem está logado; trocar a própria senha desconecta os outros aparelhos; sessão sem uso por 30 dias pede login de novo. O aviso do QR do celular diz que ele entra na conta por 10 minutos.
- **0.8.115:** Painel mais claro no balcão e no celular: observação do pedido em etiqueta amarela legível, seções recolhíveis com cara de botão, contadores que dizem o que contam ("4 a imprimir", "0 / 100 na fila"), selo "Modo offline" que não parece queda do servidor, miniatura carregando em retícula CMYK, apagar PRT afastado do ✔ Impresso e avisando que é definitivo, aviso que dura conforme o texto (pausa e fecha com um toque), busca do histórico sem acento, registro rolável pelo teclado, arquivo solto fora da área não abre por cima do painel, Configurações perguntam antes de descartar alterações e caixas de seleção com alvo de toque.
- **0.8.114:** Erros que o operador entende: arte corrompida ou cortada mostra o que fazer em português (sem mensagem técnica nem caminho interno), o envio pelo painel aceita WebP como anuncia, o primeiro acesso diz "Criar conta" e marcar como impresso avisa que o arquivo foi para o histórico.
- **0.8.113:** Envio ao PrintExp por TCP sem impressão duplicada por engano: o próprio servidor recusa reenviar um trabalho já enviado (ou cujo envio parou depois de passar dados) sem a confirmação do operador, valendo para qualquer aparelho, mesmo com a tela desatualizada.
- **0.8.112:** Painel mais legível e fácil de tocar no celular: nenhum texto abaixo de 12 px, botões, campos e chaves com pelo menos 44 px em telas de toque (no mouse continua compacto) e o botão 🗑 da fila diz o nome do arquivo para leitores de tela. Os smokes de navegador da fila e do polling voltam a passar.
- **0.8.111:** Incorpora a evolução contínua do Manus (ciclos 11–191, PR #153): robustez do servidor HTTP, PRT gravado e lido com validação, hot-folder que se recupera sozinha, relatórios CSV tolerantes a arquivo danificado, envio TCP ao PrintExp com prazo e detecção de troca do arquivo, atualizador com conferência dupla do instalador e diagnóstico com dados pessoais mascarados. Aviso de atualização da 0.8.110 e contas mantidos; formato PRT inalterado. [Notas](docs/releases/v0.8.111.md).
- **0.8.110:** Aviso de atualização: o AutoRIP procura versão nova ao abrir e a cada 6 horas, baixa e confere o instalador e pede no painel para atualizar. Não instala mais sozinho; recusa instalar durante um RIP e abre de novo depois de instalar. [Notas](docs/releases/v0.8.110.md).
- **0.8.109:** Polimento do painel: cabeçalho numa linha com uma ação principal colorida, botões do mesmo tamanho, Configurações mais calmas, avisos sem 🎉 e movimento discreto (trabalho novo entrando na fila, diálogos e avisos), respeitando "reduzir movimento". Tema Looney mantido; motor RIP inalterado. [Notas](docs/releases/v0.8.109.md).
- **0.8.108:** Revisão de segurança das contas: senha atual não pode ser pulada com nome disfarçado, QR do celular vale 10 min até ser usado, `accounts.json` corrompido não derruba nem apaga as contas, falha ao gravar não deixa estado pela metade e o celular não perde o pareamento por queda de Wi-Fi. Motor RIP inalterado. [Notas](docs/releases/v0.8.108.md).
- **0.8.107:** A linha de sessões mostra **quantos aparelhos estão conectados agora** (últimos 10 min), separado das sessões salvas, que crescem a cada abertura do PC. Motor RIP inalterado. [Notas](docs/releases/v0.8.107.md).
- **0.8.106:** **📵 Desconectar outros aparelhos**: encerra a sessão dos outros celulares (ex.: celular perdido) sem deslogar quem clicou. Motor RIP inalterado. [Notas](docs/releases/v0.8.106.md).
- **0.8.105:** **Histórico de impressos mostra quem enviou** cada PRT (👤 Nome), e a busca encontra pela conta. Motor RIP inalterado. [Notas](docs/releases/v0.8.105.md).
- **0.8.104:** **Trocar senha** da própria conta (confirmando a atual) e **redefinir a senha esquecida** de outra conta, em Configurações › Contas. Motor RIP inalterado. [Notas](docs/releases/v0.8.104.md).
- **0.8.103:** **Resumo do dia por conta** no histórico de impressos: RIPs e impressos de cada pessoa. Motor RIP inalterado. [Notas](docs/releases/v0.8.103.md).
- **0.8.102:** Coluna **Conta** no relatório CSV (quem enviou, quem marcou impresso), 👤 no cartão do trabalho e `operator` nas integrações. Motor RIP inalterado. [Notas](docs/releases/v0.8.102.md).
- **0.8.101:** **Contas de operador** (Gabriel, Thomas, Jhonatan…): login salvo na pasta do AutoRIP, celular entra já logado pelo QR e **Sair / trocar de conta**. O **índice** nas margens leva o nome da conta e ganhou **cor configurável**. A observação acompanha o PRT até o histórico de impressos. [Notas](docs/releases/v0.8.101.md).
- **0.8.100:** **Observação por trabalho** (cliente, pedido): escrita no envio ou no cartão, vai para o relatório CSV e as integrações. **Sair do painel** neste aparelho ou em todos (celular perdido), com a contagem de aparelhos conectados. Motor RIP inalterado. [Notas](docs/releases/v0.8.100.md).
- **0.8.99:** **Refazer em outro tamanho**: em *Concluídos*, ↻ RIP de novo copia a arte já processada para a fila com outra largura (o original fica arquivado). A pasta de erros também lista as artes salvas na pasta de recuperação e devolve o arquivo certo quando o nome tem caracteres trocados no rótulo. Motor RIP inalterado. [Notas](docs/releases/v0.8.99.md).
- **0.8.98:** **Pasta de erros no painel**: lista as artes da pasta de erros com ↻ Voltar para a fila (funciona mesmo depois de reiniciar), atalhos de teclado (? ajuda, U enviar, / buscar no histórico) e o agente PrintExp leva o `.meta.json` junto com o PRT impresso. Corrige o ↻ Tentar de novo quando o arquivamento foi adiado ou caiu na pasta de recuperação e a miniatura de cinza de 16 bits. Motor RIP inalterado. [Notas](docs/releases/v0.8.98.md).
- **0.8.97:** **Recuperar sem refazer tudo**: ↻ Tentar de novo devolve à fila a arte de um trabalho com erro ou cancelado (mesma largura), tempo estimado para esvaziar a fila de RIP, erros e cancelamentos no relatório e no resumo do dia. Corrige o cinza inteiro de 32 bits (faixa inteira em vez de saturar) e mantém o aviso de arte repetida quando a notificação é recuperada do journal. [Notas](docs/releases/v0.8.97.md).
- **0.8.96:** **Cinza de 16 bits corrigido**: PNG/TIFF em tons de cinza de 16 bits (ex.: "Grayscale 16 bits" do Photoshop) saíam brancos, sem tinta de cor; agora geram o mesmo PRT que o cinza de 8 bits. 🩺 Diagnóstico para o suporte (sem senhas nem tokens), busca no histórico de impressos e aviso de arte repetida também no webhook (`repeated_of`) e nos cartões de Trello/Notion/Jira. [Notas](docs/releases/v0.8.96.md).
- **0.8.95:** **Disco e histórico sob controle**: 💾 aviso de pouco espaço na pasta de saída/temporária, limpeza opcional de PRTs impressos com mais de N dias (padrão: nunca), resumo do dia no histórico (RIPs, impressos, reimpressões, m² de filme). O aviso de arte repetida sobrevive a reinício e volta a valer para reenvios pela hot folder; impressos do agente PrintExp levam medidas e o `.meta.json` junto. Motor RIP inalterado. [Notas](docs/releases/v0.8.95.md).
- **0.8.94:** **Avisos e acertos na produção**: ⚠ arte repetida (mesma arte e largura em 24 h, sem bloquear), custo estimado de tinta e filme em R$, impressos movidos pelo agente PrintExp entram no relatório, entrada em WebP, trabalho segurado mostra "aguardando liberação". Corrige a ordem do histórico de impressos, o dia do relatório baixado pelo celular, mL com volume de gota incompleto e a importação de configurações vazias. Motor RIP inalterado. [Notas](docs/releases/v0.8.94.md).
- **0.8.93:** **Fila no controle**: reordenar (⏭ Próximo, Antes, Depois) com a posição de cada trabalho, parar e liberar a fila inteira, segurar trabalhos novos até liberar (com horário programado), 💧 tinta e filme por PRT, histórico de impressos com reimpressão, relatório do dia em CSV e exportar/importar configurações. Motor RIP inalterado. [Notas](docs/releases/v0.8.93.md).
- **0.8.92:** **Sessões com limite e expiração**: cada login vale até 30 dias sem uso e o painel guarda no máximo 256 sessões (cai a usada há mais tempo); o controle de tentativas de senha não acumula IPs. **Acessibilidade** (branch `work`): link "Ir para o painel" ao apertar Tab. Motor RIP inalterado. [Notas](docs/releases/v0.8.92.md).
- **0.8.91:** **Envio experimental ao PrintExp por TCP**: opção (desligada por padrão) que põe o botão 📡 Enviar ao PrintExp nos trabalhos prontos; manda o PRT ao IPv4/porta configurados (aceita 127.0.0.1 para o PrintExp no mesmo computador) e registra a resposta no log, sem reenviar sozinho. Motor RIP inalterado. [Notas](docs/releases/v0.8.91.md).
- **0.8.90:** **PrintExp sempre na aba**: com o PrintExp aberto, ele fica encaixado na aba 🖨 PrintExp o tempo todo; a aba AutoRIP o deixa logo atrás, sem desencaixar (Desencaixar devolve a janela normal). Corrige a aba vazia: a janela certa do PrintExp é escolhida (programas Delphi têm uma janela de aplicação invisível de tamanho zero) e o encaixe é conferido. Botão Diagnóstico. Motor RIP inalterado. [Notas](docs/releases/v0.8.90.md).
- **0.8.89:** **PrintExp dentro do AutoRIP**: aba 🖨 PrintExp na janela do Windows com o PrintExp encaixado (sem fechar nem tornar filha a janela dele), aberto pelo atalho existente com os parâmetros salvos; restauração automática após uma queda. Motor RIP inalterado. [Notas](docs/releases/v0.8.89.md).
- **0.8.88:** modo **DTF UV**: verniz como cópia da camada de branco num plano configurável (padrão 5), espelho desligado ao escolher o modo; DTF continua igual (PRT idêntico). Estudo da fila do neoStampa Delta. [Notas](docs/releases/v0.8.88.md).
- **0.8.87:** PNG sem transparência de fato (RGBA com alfa todo 255, paleta, cinza, chave de cor sem uso) vai pelo caminho opaco; arte de 40 × 30 cm: ~33% mais rápida com 4 núcleos e ~42% com 1; PRT idêntico ao da arte RGB equivalente (e ao de antes). [Notas](docs/releases/v0.8.87.md).
- **0.8.86:** branco da tira toda coberta (arte opaca) sem máscara nem morfologia na tira: recuo das bordas fatorado em linhas × colunas; arte RGB 40 × 30 cm: ~8–11% mais rápida com 1, 2 e 4 núcleos; PRT idêntico. [Notas](docs/releases/v0.8.86.md).
- **0.8.85:** branco da arte opaca pelo ladrilho de níveis da tela (sem limiares float32 da tira inteira); arte RGB 40 × 30 cm: ~7–11% mais rápida com 1, 2 e 4 núcleos; PRT idêntico. [Notas](docs/releases/v0.8.85.md).
- **0.8.84:** cor da arte opaca em blocos de 32 linhas (CMYK e telas no cache); arte RGB 40 × 30 cm: ~5% mais rápida com 1, 2 e 4 núcleos e ~8% menos CPU; PRT idêntico. [Notas](docs/releases/v0.8.84.md).
- **0.8.83:** colunas com arte detectadas pela projeção do Pillow (sem copiar a faixa de origem) e espelho do alfa no NumPy; ~7% menos CPU com 1 núcleo na arte RGBA, sem ganho medível no relógio com 4 núcleos; PRT idêntico. [Notas](docs/releases/v0.8.83.md).
- **0.8.82:** branco só onde há arte: morfologia (fechamento + recuo) por grupos de colunas independentes e tela do branco nos blocos com máscara; faixa inversa da tela sem refazer o ladrilho a cada largura; num gang sheet o branco custa ~40% menos CPU; PRT idêntico. [Notas](docs/releases/v0.8.82.md).
- **0.8.81:** cor (CMYK, tabela e tela) calculada só nos blocos de colunas com alfa, colados na mesma fase da tela; num gang sheet a cor custa ~40% menos CPU e o RIP fica ~5–8% mais rápido; PRT idêntico. [Notas](docs/releases/v0.8.81.md).
- **0.8.80:** passada vertical de cada tira só nas colunas com arte (folhas com logos sobre fundo transparente); PRT idêntico, vertical ~45% mais rápida no gang sheet de teste, ~3–5% menos CPU no total. [Notas](docs/releases/v0.8.80.md).
- **0.8.79:** alfa de cada tira tirado da passada vertical já feita para a cor (só a horizontal é refeita na banda L); some a cópia da banda de alfa da arte inteira por trabalho (~48 MB num gang sheet 58 × 60 cm) e o lock que a protegia; PRT idêntico, ~3–5% menos CPU com transparência. [Notas](docs/releases/v0.8.79.md).
- **0.8.78:** menos tempo segurando o GIL por tira (alfa da arte extraído uma vez, conversão CMYK direto no array com `convert_into`, buffers sem `np.zeros` inteiro, PRT empacotado direto no bloco); PRT idêntico, arte com transparência ~9% mais rápida. [Notas](docs/releases/v0.8.78.md).
- **0.8.77:** reamostragem da tira em duas passadas: a horizontal RGBa (a mais cara) só nas linhas de cor e o halo do branco só com o alfa; PRT idêntico, arte opaca ~11% mais rápida. [Notas](docs/releases/v0.8.77.md).
- **0.8.76:** bordas de transparência achadas por índices planos (sem `np.nonzero` 2-D) e níveis de cor escritos direto no plano da tira (sem cópia do núcleo); PRT idêntico. [Notas](docs/releases/v0.8.76.md).
- **0.8.75:** fechamento de furos e recuo do branco em uma passada em bits (um empacotamento por tira em vez de três); PRT idêntico. [Notas](docs/releases/v0.8.75.md).
- **0.8.74:** limiar das bordas de transparência por índice uint16 na tela 256 × 256 (sem módulo por pixel em cada tinta); PRT idêntico. [Notas](docs/releases/v0.8.74.md).
- **0.8.73:** tela de limiares da tira só montada quando a tabela precisa (a grade inversa dispensa ~25 MiB por tira) e erosão do branco sem padding; PRT idêntico. [Notas](docs/releases/v0.8.73.md).
- **0.8.72:** menos conversões e buscas por tira (RGBa→RGB direto só nas linhas de cor, bordas com índices planos, máscara do branco por comparação de bytes); PRT idêntico. [Notas](docs/releases/v0.8.72.md).
- **0.8.71:** branco de artes com transparência calculado direto do alfa de 8 bits (grade inversa, sem alfa float32 da tira): cerca de 12% mais rápido, PRT idêntico. [Notas](docs/releases/v0.8.71.md).
- **0.8.70:** meio-tom sem busca em tabela: cada pixel é comparado com uma grade inversa de 8 bits; arte opaca cerca de 33% mais rápida e arte com transparência cerca de 8%, PRT idêntico. [Notas](docs/releases/v0.8.70.md).
- **0.8.69:** RIP cerca de 30% mais rápido em artes com transparência: tinta por tabela (alfa, cor) e morfologia do branco em bits; PRT idêntico byte a byte. [Notas](docs/releases/v0.8.69.md).
- **0.8.68:** giro automático: arte em pé (ex.: 15 × 20 cm) é deitada para usar a maior largura da folha, quando cabe na largura máxima de impressão (58 cm por padrão). [Notas](docs/releases/v0.8.68.md).
- **0.8.67:** padrões iguais aos do FlexiPrint, medidos no PRT: recuo do branco de 0,3 mm, branco proporcional à transparência, transparência aplicada antes da curva de tinta e preto na tela invertida do ciano. [Notas](docs/releases/v0.8.67.md).
- **0.8.66:** menos granulação em cinzas, peles e laranjas (tela de meio-tom deslocada por tinta, sem ponto sobre ponto) e configurações do branco em listas de opções. [Notas](docs/releases/v0.8.66.md).
- **0.8.65:** o instalador reconhece o AutoRIP já instalado e oferece atualizar (mantém tudo) ou remover a versão anterior e instalar do zero, com opção de apagar também a configuração. [Notas](docs/releases/v0.8.65.md).
- **0.8.64:** tamanho do ponto do branco nas Configurações (grande, médio ou pequeno), mesma cobertura com gotas menores. [Notas](docs/releases/v0.8.64.md).
- **0.8.63:** curva de tinta "FlexiPrint" (padrão): mesma quantidade de tinta CMYK do FlexiPrint, medida plano a plano no PRT dos dois RIPs (antes o AutoRIP depositava 1,7× a 3,4× mais tinta colorida); "Linear" volta ao comportamento anterior. [Notas](docs/releases/v0.8.63.md).
- **0.8.62:** "Modo rápido experimental" (desligado por padrão) junta cor antes da reamostragem e tiras altas (folha de 58 cm 10–14% mais rápida); uma prova de impressão cobre o modo inteiro. [Notas](docs/releases/v0.8.62.md).
- **0.8.60:** opção experimental (desligada por padrão) de converter a cor antes da reamostragem: 23% a 40% mais rápido com ICC; exige prova de impressão. [Notas](docs/releases/v0.8.60.md).
- **0.8.59:** correções da revisão de código (encerrar pelo painel, instância confirmada por identificador, pasta temporária, servidor lento, nova tentativa do observador e validação no instalador). [Notas](docs/releases/v0.8.59.md).
- **0.8.58:** tempo restante estimado no cartão do RIP e no título da janela; benchmark com artes realistas (logo, degradê e foto com ICC real: 6× a 9,5× mais rápidos que a v0.8.45). [Notas](docs/releases/v0.8.58.md).
- **0.8.57:** botões para abrir as pastas de entrada e saída no Explorer, só no próprio computador. [Notas](docs/releases/v0.8.57.md).
- **0.8.56:** a janela minimizada não sobrescreve mais o tamanho salvo e pywebview 6.2+ garante a mesma escala ao salvar e abrir. [Notas](docs/releases/v0.8.56.md).
- **0.8.55:** a janela nativa lembra tamanho, posição e estado maximizado, sem abrir fora da tela se um monitor for removido. [Notas](docs/releases/v0.8.55.md).
- **0.8.54:** andamento do RIP no título da janela (visível na barra de tarefas) e correção da contagem de memória do cache de limiares. [Notas](docs/releases/v0.8.54.md).
- **0.8.53:** grade de limiares do meio-tom reaproveitada entre tiras (ganho pequeno, ~3% na folha de 58 cm), PRT idêntico. [Notas](docs/releases/v0.8.53.md).
- **0.8.52:** fsync parcial do PRT em segundo plano durante o RIP: folha de 58 cm 6–9% mais rápida, mesma garantia de gravação antes da publicação. [Notas](docs/releases/v0.8.52.md).
- **0.8.51:** abrir o AutoRIP de novo mostra o painel da instância que já está trabalhando, sem a mensagem de instância duplicada. [Notas](docs/releases/v0.8.51.md).
- **0.8.50:** painel completo em janela nativa do Windows (WebView2), sem navegador, e pasta temporária do RIP configurável no painel e na instalação. [Notas](docs/releases/v0.8.50.md).
- **0.8.49:** cor e meio-tom do branco só nas linhas gravadas, meio-tom contíguo e uma tira a mais na fila: folha de 58 cm 26% mais rápida, PRT idêntico. [Notas](docs/releases/v0.8.49.md).
- **0.8.48:** base branca até 6× mais rápida com PRT idêntico (RIP de 30 cm 10,6 s → 6,3 s) e hot folder acordada por eventos do sistema (detecção 942 ms → 13 ms). [Notas](docs/releases/v0.8.48.md).
- **0.8.47:** RIP até 3,5× mais rápido com tiras altas, PRT idêntico em qualquer computador, atualização automática corrigida (limite de 100 MiB e releases sem instalador) e instalador menor. [Notas](docs/releases/v0.8.47.md).
- **0.8.45:** RIP usa todos os núcleos/threads (folha de 58 cm 1,8× mais rápida em 4 threads, PRT idêntico), instalador com uma única tela de configuração inicial e atualizações sem perguntas, fundo psicodélico de tinta CMYK + branco criado no Higgsfield e ativos do painel em cache. [Notas](docs/releases/v0.8.45.md).
- **0.8.44:** listagem da hot folder com uma leitura de metadados por arte e consultas coordenadas reduz o trabalho do servidor com vários celulares, preservando os dados e a atualização dos arquivos. [Notas](docs/releases/v0.8.44.md).
- **0.8.43:** atualizações de progresso preservam o cartão ativo da fila, seus controles e a prévia quando presente, reduzindo reconstruções no painel do computador e celular. [Notas](docs/releases/v0.8.43.md).
- **0.8.42:** leitura direta do canal alfa das faixas RGBA reduz o buffer intermediário e o pico de RAM em casos grandes, preservando os cálculos float32 e bytes PRT. [Notas](docs/releases/v0.8.42.md).
- **0.8.41:** extração RGB nativa das faixas RGBA elimina um buffer temporário e acelera dois casos sem branco com o motor aquecido, preservando bytes PRT e metadados. [Notas](docs/releases/v0.8.41.md).
- **0.8.40:** normalização CMYK direta nas regiões grandes reduz buffers temporários e o pico de RAM em RGBA, com a mesma precisão float32 e bytes PRT. [Notas](docs/releases/v0.8.40.md).
- **0.8.39:** seleção vetorial dos níveis de gota em RGB, RGBA e branco reduz o custo do meio-tom, mantendo os mesmos bytes PRT. [Notas](docs/releases/v0.8.39.md).
- **0.8.38:** máscara booleana e probabilidades uniformes na base branca de imagens opacas reduzem buffers e cálculos repetidos, com PRTs idênticos. [Notas](docs/releases/v0.8.38.md).
- **0.8.37:** limiares float32 exatos reduzem os buffers do meio-tom em RGBA e branco, preservando a retícula, os cálculos de tinta e os bytes PRT. [Notas](docs/releases/v0.8.37.md).
- **0.8.36:** tabelas exatas de meio-tom e limiares compactos para regiões RGB opacas grandes, preservando bytes PRT e perfis. [Notas](docs/releases/v0.8.36.md).
- **0.8.35:** SHA de recuperação calculado durante a escrita do PRT, evitando sua releitura integral em trabalhos arquivados. [Notas](docs/releases/v0.8.35.md).
- **0.8.34:** extração de tiras 1:1 evita reconverter toda a origem RGBA, preservando pixels e bytes PRT. [Notas](docs/releases/v0.8.34.md).
- **0.8.33:** planos PRT vazios dispensam cópia e multiplicação após a validação, com menos trabalho e memória temporária. [Notas](docs/releases/v0.8.33.md).
- **0.8.32:** empacotamento vetorial dos pontos PRT com multiplicação inteira, preservando bytes, padding e planos compartilhados. [Notas](docs/releases/v0.8.32.md).
- **0.8.31:** monitoramento seguro do PrintExp evita releituras, verifica estabilidade em lote e responde à parada durante o hash. [Notas](docs/releases/v0.8.31.md).
- **0.8.30:** interface nativa do agente PrintExp, configurações, início/parada e histórico preservado. [Notas](docs/releases/v0.8.30.md).
- **0.8.29:** contas de IA por provedor, QR para LAN, sessões sem teto, envio de artes pelo telefone e menos JavaScript inicial. [Notas](docs/releases/v0.8.29.md).
- **0.8.28:** CPU/RAM adaptativos, branco e ICC de entrada mais rápidos, tema Looney e novos pacotes móveis. [Notas](docs/releases/v0.8.28.md).
- **0.8.27:** agente acompanha mudanças de IPv4 e reconexões; painel descarta endereços antigos e confirmações de conexão desatualizadas. [Notas](docs/releases/v0.8.27.md).
- **0.8.26:** descoberta IPv4 do agente PrintExp na LAN, escolha de destino e teste TCP no painel. [Como configurar](docs/PRINTEXP-DESCOBERTA-IPV4.md).
- **0.8.25:** planejamento evita cópias de candidatos descartados; campanha de desempenho auditada. [Notas](docs/releases/v0.8.25.md).
- **0.8.24:** consulta de pendências evita reler uma outbox inalterada, com invalidação por identidade e cache limitado. [Notas](docs/releases/v0.8.24.md).
- **0.8.22:** consultas periódicas suspensas com o painel oculto e reaproveitamento dos cartões inalterados em filas grandes. [Notas](docs/releases/v0.8.22.md).
- **0.8.21:** menor pico de memória para imagens RGB opacas grandes, preservando ICC, pixels e arquivos de saída. [Notas](docs/releases/v0.8.21.md).
- **0.8.20:** prévias na fila reaproveitam a leitura do RIP em RGB/RGBA e cinza opaco, preservando pixels, ICC e o fallback para rasters mapeados. [Notas](docs/releases/v0.8.20.md).

- **0.8.19:** menos cópias e buffers em artes muito grandes, conversão ICC direta, liberação de rasters e prévias opacas mais leves. [Notas](docs/releases/v0.8.19.md).

- **0.8.18:** artes para RIP sem teto artificial de pixels, inclusive upload, hot folder, planejamento e prévias. [Notas da versão](docs/releases/v0.8.18.md).

- **0.8.17:** menos buffers na conversão RGBA com ICC; teste real de instalação Windows no CI. [Notas da versão](docs/releases/v0.8.17.md) e [medições e limites](docs/refinements/DIRECT-RGBA-ICC.md).

- **0.8.16:** QR autenticado para conexão móvel, Ajuda e QR de distribuição Android/iOS no instalador; atualização dos clientes de teste Android/iOS. [Notas da versão](docs/releases/v0.8.16.md).

- **0.8.15:** planejamento de folha no painel com MaxRects offline, prévia e exportação SVG/JSON; RIP com paralelismo limitado e menos buffers de imagem; caches limitados de ICC/prévias; admissão em lote e controles de fila estáveis. [Notas da versão](docs/releases/v0.8.15.md).

- **0.8.14:** fila manual com hot folder, pausa/retomada/cancelamento seguro entre tiras, upload sem quota artificial de bytes e interface psicodélica com animações pausáveis em segundo plano e ajustadas para touch.

- **0.8.13:** morfologia circular em unidades físicas por EDT, recuperação da largura manual, filas e miniaturas mais leves, painel acessível e acesso às configurações pela janela nativa. No benchmark sintético documentado, o RIP passou de 7,45 s para 1,70 s.

- **0.8.1:** journal com hash do PRT antes da publicação, recovery seguro do CLI posicional, sidecar/outbox recuperáveis e idempotentes, proteção contra PRT homônimo e liberação de locks antigos de saída após jobs ativos.
- **0.8.2:** modo `--headless`/`--no-browser` para rodar como worker local, sem abrir navegador; atalho de segundo plano e inicialização automática no Windows.
- **0.8.3:** encerramento seguro pelo painel e atalhos explícitos de modo direto no menu Iniciar e na área de trabalho.
- **0.8.4:** executável Windows nativo por padrão, integrações locais sem navegador e painel web apenas com `--web`.
- **0.8.5:** atualização automática opcional por releases do GitHub, com allowlist, limite de download e verificação SHA-256 antes do instalador.
- **0.8.6:** tratamento fail-safe quando a rede ou a API do GitHub falha antes do download.
- **0.8.7:** janela nativa informa quando o worker está ativo e mostra o motivo quando outra instância ou configuração impede a inicialização.
- **0.8.0:** publicação PRT/arquivos no-clobber por rename atômico ou criação exclusiva; locks de hot-folder/saída; histórico recuperável, retry/backoff e cópia cross-volume; limite de nomes, quota agregada de uploads e proteções do painel; sidecar de dimensões, URLs de miniaturas seguras, endpoint de logo confinado e CI.
- **0.7.0:** fila durável de notificações com retry parcial; isolamento de credenciais; URLs/redirects de integração protegidos; validação de configuração e do PRT; hot-folder recuperável e sem colisões; fila de impressão mais segura; limites de entrada/fila; testes automatizados portáteis.
- **0.6.0:** fila local de impressão com miniaturas, registro do trabalho e gravação do PRT em arquivo temporário antes da publicação.
