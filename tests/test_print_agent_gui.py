from agent.window_layout import initial_window_size


def test_janela_do_agente_preserva_tamanho_normal_em_telas_grandes():
    assert initial_window_size(1920, 1080) == (1180, 790, 860, 600)


def test_janela_e_minimos_se_ajustam_a_tela_compacta():
    assert initial_window_size(720, 500) == (620, 400, 620, 400)


def test_janela_nao_ultrapassa_telas_muito_pequenas():
    assert initial_window_size(100, 80) == (1, 1, 1, 1)
