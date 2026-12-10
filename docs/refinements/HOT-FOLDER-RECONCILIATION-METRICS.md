# Métricas de reconciliação da hot-folder

O observador da hot-folder usa uma varredura completa quando o watchdog informa que perdeu eventos. O diagnóstico local expõe `hot_folder.events_lost`, `hot_folder.reconciliation_scans` e `hot_folder.last_reconciliation_at`.

`events_lost` conta callbacks de perda recebidos do watchdog. `reconciliation_scans` conta as varreduras do painel que consumiram pelo menos um pedido pendente de reconciliação. Vários callbacks recebidos antes do próximo ciclo contam como perdas separadas, mas acionam uma única varredura. `last_reconciliation_at` guarda o instante UTC da última varredura consumida, ou `null` antes da primeira.

Os contadores são monotônicos durante a vida do processo. O instante é substituído a cada nova reconciliação. Todos os dados são protegidos por lock e não registram caminho, nome de arquivo, IP, payload ou conteúdo. A troca da hot-folder descarta um pedido pendente da pasta anterior, assim como já descarta o evento de despertar correspondente.

A métrica serve para diferenciar o funcionamento normal do polling de uma recuperação após overflow do buffer nativo do watchdog. Ela não altera a fila, o RIP, a geração de PRT nem a política de reconciliação.
