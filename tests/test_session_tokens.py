"""Sessões do painel: limite, expiração por inatividade e memória do limite de login."""
import threading

from autorip import server
from autorip.server import SessionTokens


class Clock:
    def __init__(self): self.now = 1000.0
    def __call__(self): return self.now


def test_token_expira_depois_de_inativo_e_uso_renova():
    clock = Clock()
    tokens = SessionTokens(limit=10, idle_seconds=100, clock=clock)
    tokens.add("a"); tokens.add("b")
    clock.now += 90
    assert "a" in tokens                      # usado: renova
    clock.now += 90
    assert "a" in tokens and "b" not in tokens  # b ficou 180 s parado
    assert len(tokens) == 1


def test_limite_derruba_o_usado_ha_mais_tempo():
    clock = Clock()
    tokens = SessionTokens(limit=3, idle_seconds=10**9, clock=clock)
    for name in "abc":
        tokens.add(name); clock.now += 1
    assert "a" in tokens                      # a vira o mais recente
    tokens.add("d")
    assert "b" not in tokens and {"a", "c", "d"} == {t for t in "acd" if t in tokens}
    assert len(tokens) == 3
    tokens.clear()
    assert not tokens and "a" not in tokens


def test_sessoes_sao_seguras_com_acessos_concorrentes():
    tokens = SessionTokens(limit=32, idle_seconds=10**9)
    errors = []

    def exercise(index):
        try:
            for attempt in range(200):
                token = f"{index}-{attempt % 40}"
                tokens.add(token)
                token in tokens
                tokens.active_count()
                if attempt % 3 == 0:
                    tokens.discard(token)
        except Exception as error:  # a corrida no dict não deve escapar ao handler
            errors.append(error)

    threads = [threading.Thread(target=exercise, args=(index,)) for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(tokens) <= tokens.limit


def test_padrao_do_app_tem_limite(app):
    assert isinstance(app.tokens, SessionTokens)
    assert app.tokens.limit == server.MAX_SESSIONS
    assert server.SESSION_IDLE_SECONDS >= 7 * 24 * 3600   # celular não cai toda semana


def test_tentativas_de_login_nao_acumulam_ips(app, monkeypatch):
    class Handler:
        def __init__(self, ip): self.client_address = (ip, 1)
    monkeypatch.setattr(server, "APP", app)
    monkeypatch.setattr(server, "MAX_LOGIN_TRACKED_IPS", 5)
    for index in range(20):
        handler = Handler(f"192.168.0.{index}")
        server.H._login_limited(handler)                 # consulta sem tentativa
    assert app.login_attempts == {}
    for index in range(20):
        server.H._record_login(Handler(f"192.168.1.{index}"), False)
    assert len(app.login_attempts) == 5                  # teto rígido mesmo com todas recentes
    app.login_attempts.clear()
    for index in range(4):
        server.H._record_login(Handler(f"192.168.1.{index}"), False)
    blocked = Handler("192.168.2.1")
    for _ in range(5):
        server.H._record_login(blocked, False)
    for key, (times, until) in list(app.login_attempts.items()):
        if key != "192.168.2.1":
            app.login_attempts[key] = ([stamp - 120 for stamp in times], until)
    server.H._record_login(Handler("192.168.3.1"), False)
    assert set(app.login_attempts) == {"192.168.2.1", "192.168.3.1"}
    assert server.H._login_limited(blocked)


def test_rajada_de_ips_respeita_teto_rigido(app, monkeypatch):
    class Handler:
        def __init__(self, ip): self.client_address = (ip, 1)
    monkeypatch.setattr(server, "APP", app)
    monkeypatch.setattr(server, "MAX_LOGIN_TRACKED_IPS", 10)
    blocked = Handler("10.0.0.1")
    for _ in range(5):
        server.H._record_login(blocked, False)
    for index in range(50):                               # todas recentes, sem bloqueio
        server.H._record_login(Handler(f"10.1.0.{index}"), False)
    assert len(app.login_attempts) == 10
    assert "10.0.0.1" in app.login_attempts               # bloqueio ativo mantido
    assert "10.1.0.49" in app.login_attempts              # o mais recente fica
    assert server.H._login_limited(blocked)
