from agent.window_layout import display_time, initial_window_size


def test_janela_do_agente_preserva_tamanho_normal_em_telas_grandes():
    assert initial_window_size(1920, 1080) == (1180, 790, 860, 600)


def test_janela_e_minimos_se_ajustam_a_tela_compacta():
    assert initial_window_size(720, 500) == (620, 400, 620, 400)


def test_janela_nao_ultrapassa_telas_muito_pequenas():
    assert initial_window_size(100, 80) == (1, 1, 1, 1)


def test_data_iso_fora_do_intervalo_local_permanece_visivel_sem_quebrar_ui():
    value = "0001-01-01T00:00:00+14:00"
    assert display_time(value) == value
