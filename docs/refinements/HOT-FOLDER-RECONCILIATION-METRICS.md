# Métricas de reconciliação da hot-folder

O observador da hot-folder usa uma varredura completa quando o watchdog informa que perdeu eventos. O diagnóstico local agora expõe `hot_folder.events_lost` e `hot_folder.reconciliation_scans`.

`events_lost` conta callbacks de perda recebidos do watchdog. `reconciliation_scans` conta as varreduras do painel que consumiram pelo menos um pedido pendente de reconciliação. Vários callbacks recebidos antes do próximo ciclo contam como perdas separadas, mas acionam uma única varredura.

Os contadores são monotônicos durante a vida do processo. São protegidos por lock e não registram caminho, nome de arquivo, IP, payload ou conteúdo. A troca da hot-folder descarta um pedido pendente da pasta anterior, assim como já descarta o evento de despertar correspondente.

A métrica serve para diferenciar o funcionamento normal do polling de uma recuperação após overflow do buffer nativo do watchdog. Ela não altera a fila, o RIP, a geração de PRT nem a política de reconciliação.
