"""PrintExp dentro da janela do AutoRIP, com um Win32 falso."""
import json
from pathlib import Path

import pytest

from autorip import printexp_embed as pe

HOST, TARGET, OTHER, DIALOG = 100, 200, 300, 400
ORIGINAL_STYLE = 0x14CF0000          # WS_OVERLAPPEDWINDOW | WS_VISIBLE | WS_CLIPCHILDREN


class FakeWin32:
    def __init__(self, elevated=False):
        self.procs = {1: r"C:\Program Files\AutoRIP\AutoRIP.exe", 2: r"C:\PrintExp\PrintExp.exe",
                      3: r"C:\Windows\notepad.exe", 4: r"C:\AutoRIP\PrintExpAgent.exe"}
        self.wins = {HOST: dict(pid=1, visible=True, owned=False, rect=(50, 60, 1200, 800), style=0x16CF0000),
                     TARGET: dict(pid=2, visible=True, owned=False, rect=(10, 20, 1024, 700), style=ORIGINAL_STYLE),
                     DIALOG: dict(pid=2, visible=True, owned=True, rect=(0, 0, 3000, 3000), style=0),
                     OTHER: dict(pid=4, visible=True, owned=False, rect=(0, 0, 2000, 2000), style=0)}
        self.calls, self.elevated, self.fg, self.minimized = [], elevated, HOST, set()
        self.client = (58, 91, 1184, 761)

    def windows(self):
        return [(h, w["pid"], w["visible"], w["owned"]) for h, w in self.wins.items()]

    def process_name(self, pid):
        return self.procs.get(pid, "")

    def get_style(self, hwnd):
        return self.wins[hwnd]["style"]

    def set_style(self, hwnd, style):
        if self.elevated and self.wins[hwnd]["pid"] == 2:
            raise OSError(5, "SetWindowLongPtrW")
        self.wins[hwnd]["style"] = style
        self.calls.append(("style", hwnd, style))

    def window_rect(self, hwnd):
        return self.wins[hwnd]["rect"]

    def client_origin_size(self, hwnd):
        return self.client

    def set_pos(self, hwnd, after, x, y, w, h, flags):
        self.calls.append(("pos", hwnd, after, x, y, w, h, flags))
        if not flags & pe.SWP_NOMOVE:
            self.wins[hwnd]["rect"] = (x, y, w, h)

    def show(self, hwnd, command):
        self.calls.append(("show", hwnd, command))

    def is_window(self, hwnd):
        return hwnd in self.wins

    def is_minimized(self, hwnd):
        return hwnd in self.minimized

    def foreground(self):
        return self.fg


@pytest.fixture
def overlay(tmp_path):
    win = FakeWin32()
    o = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    o.POLL_SECONDS = 3600            # sem a thread de acompanhamento nos testes
    yield o, win
    o.release()


def test_acha_a_janela_principal_do_printexp_e_nao_a_do_agente(overlay):
    o, _ = overlay
    assert o.find_window() == TARGET           # sem dono; ignora diálogo e PrintExpAgent
    assert o.find_own_window(pid=1) == HOST


def test_encaixa_sem_titulo_sobre_a_area_e_devolve_tudo(overlay, tmp_path):
    o, win = overlay
    o.show(HOST, (0, 60, 1184, 700))
    style = win.wins[TARGET]["style"]
    assert style & pe.FRAME_STYLES == 0 and style | pe.FRAME_STYLES == ORIGINAL_STYLE | pe.FRAME_STYLES
    assert win.wins[TARGET]["rect"] == (58, 151, 1184, 700)        # origem do cliente + área
    # AutoRIP em primeiro plano: o PrintExp sobe para o topo; o AutoRIP nunca é rebaixado.
    pos = [call for call in win.calls if call[0] == "pos"]
    assert pos[-1][1:3] == (TARGET, pe.HWND_TOP) and not pos[-1][7] & pe.SWP_NOZORDER
    assert all(call[1] != HOST for call in pos)
    marker = json.loads((tmp_path / pe.MARKER_FILE).read_text())
    assert marker["hwnd"] == TARGET and marker["style"] == ORIGINAL_STYLE
    assert o.status() == dict(supported=True, embedded=True, running=True)
    o.release()
    assert win.wins[TARGET]["style"] == ORIGINAL_STYLE
    assert win.wins[TARGET]["rect"] == (10, 20, 1024, 700)
    assert not (tmp_path / pe.MARKER_FILE).exists()
    assert o.status()["embedded"] is False


def test_nunca_fecha_nem_vira_filha(overlay):
    o, win = overlay
    o.show(HOST, (0, 0, 800, 600))
    o.release()
    assert all(call[0] in ("style", "pos", "show") for call in win.calls)
    assert all(call[2] != pe.SW_HIDE for call in win.calls if call[0] == "show")


def test_reposiciona_e_esconde_com_o_autorip_minimizado(overlay):
    o, win = overlay
    o.show(HOST, (0, 0, 800, 600))
    win.client = (300, 200, 900, 700)
    with o.lock:
        o._place()
    assert win.wins[TARGET]["rect"] == (300, 200, 800, 600)
    win.minimized.add(HOST)
    with o.lock:
        o._place()
    assert win.calls[-1] == ("show", TARGET, pe.SW_SHOWMINNOACTIVE)
    win.minimized.clear()
    with o.lock:
        o._place()
    shown = [call for call in win.calls if call[0] == "show"]
    assert shown[-1] == ("show", TARGET, pe.SW_SHOWNOACTIVATE) and not o.hidden


def test_printexp_como_administrador_explica_o_que_fazer(tmp_path):
    win = FakeWin32(elevated=True)
    o = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    with pytest.raises(pe.EmbedError, match="Executar como administrador"):
        o.show(HOST, (0, 0, 800, 600))
    assert o.target is None and not (tmp_path / pe.MARKER_FILE).exists()


def test_printexp_fechado(tmp_path):
    win = FakeWin32()
    del win.wins[TARGET]
    o = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    assert o.status() == dict(supported=True, embedded=False, running=False)
    with pytest.raises(pe.EmbedError, match="não está aberto"):
        o.show(HOST, (0, 0, 800, 600))


def test_printexp_fechado_pelo_usuario_durante_o_encaixe(overlay, tmp_path):
    o, win = overlay
    o.show(HOST, (0, 0, 800, 600))
    del win.wins[TARGET]
    o.release()                                  # não falha e limpa o marcador
    assert not (tmp_path / pe.MARKER_FILE).exists()


def test_restaura_depois_de_uma_queda_do_autorip(tmp_path):
    win = FakeWin32()
    first = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    first.show(HOST, (0, 0, 800, 600))
    first._stop.set()                            # "queda": sem release
    assert win.wins[TARGET]["style"] & pe.WS_CAPTION == 0
    pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    assert win.wins[TARGET]["style"] == ORIGINAL_STYLE
    assert win.wins[TARGET]["rect"] == (10, 20, 1024, 700)
    assert not (tmp_path / pe.MARKER_FILE).exists()


def test_marcador_invalido_e_descartado(tmp_path):
    (tmp_path / pe.MARKER_FILE).write_text("{quebrado")
    pe.PrintExpOverlay(win32=FakeWin32(), home=str(tmp_path))
    assert not (tmp_path / pe.MARKER_FILE).exists()


def test_area_pequena_e_rejeitada(overlay):
    o, _ = overlay
    with pytest.raises(pe.EmbedError):
        o.show(HOST, (0, 0, 20, 600))


def test_area_em_pixels_usa_a_escala_da_janela():
    assert pe.area_in_pixels((10, 20, 300, 400), 1000, 1500) == (15, 30, 450, 600)
    with pytest.raises(pe.EmbedError):
        pe.area_in_pixels((0, 0, 1, 1), 0, 1500)


def _shortcuts(tmp_path):
    env = {"USERPROFILE": str(tmp_path / "u"), "PUBLIC": str(tmp_path / "p"),
           "APPDATA": str(tmp_path / "a"), "PROGRAMDATA": str(tmp_path / "d")}
    desktop = tmp_path / "p" / "Desktop"
    desktop.mkdir(parents=True)
    (desktop / "PrintExp V5.7.lnk").write_text("x")
    (desktop / "PrintExpAgent.lnk").write_text("x")
    menu = tmp_path / "d" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Hosonsoft"
    menu.mkdir(parents=True)
    (menu / "printexp.lnk").write_text("x")
    (menu / "Outro.lnk").write_text("x")
    return env


def test_procura_atalhos_existentes_do_printexp(tmp_path):
    env = _shortcuts(tmp_path)
    found = [Path(p).name for p in pe.launcher_candidates("", env)]
    assert found == ["PrintExp V5.7.lnk", "printexp.lnk"]         # sem o agente nem outros
    exe = tmp_path / "PrintExp.exe"
    exe.write_text("x")
    assert pe.launcher_candidates(str(exe), env)[0] == str(exe)    # configurado vem primeiro
    assert pe.launcher_candidates(str(tmp_path / "nao.exe"), env)[0].endswith("PrintExp V5.7.lnk")


def test_abre_pelo_atalho_configurado(tmp_path, monkeypatch):
    win = FakeWin32()
    del win.wins[TARGET]
    started = []
    exe = tmp_path / "PrintExp.lnk"
    exe.write_text("x")
    monkeypatch.setattr(pe, "launcher_candidates", lambda configured: [configured])
    settings = type("S", (), {"printexp_exe": str(exe)})()
    o = pe.PrintExpOverlay(win32=win, home=str(tmp_path), settings=lambda: settings, start_file=started.append)
    assert o.launch() == str(exe) and started == [str(exe)]


def test_nao_abre_outro_se_ja_esta_aberto(tmp_path):
    started = []
    o = pe.PrintExpOverlay(win32=FakeWin32(), home=str(tmp_path), start_file=started.append)
    assert o.launch() is None and started == []


def test_sem_atalho_explica_onde_configurar(tmp_path, monkeypatch):
    win = FakeWin32()
    del win.wins[TARGET]
    monkeypatch.setattr(pe, "launcher_candidates", lambda configured: [])
    o = pe.PrintExpOverlay(win32=win, home=str(tmp_path), start_file=lambda p: None)
    with pytest.raises(pe.EmbedError, match="Conexão PrintExp"):
        o.launch()


def test_api_do_painel_nunca_lanca(tmp_path):
    win = FakeWin32(elevated=True)
    api = pe.PanelApi(pe.PrintExpOverlay(win32=win, home=str(tmp_path)))
    api._overlay.find_own_window = lambda pid=None: HOST
    result = api.printexp_show(0, 50, 800, 600, 1184)
    assert result["ok"] is False and "administrador" in result["error"]
    assert api.printexp_status() == dict(ok=True, supported=True, embedded=False, running=True)
    assert api.printexp_hide() == dict(ok=True)


def test_api_encaixa_na_escala_da_janela(tmp_path):
    win = FakeWin32()
    o = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    o.POLL_SECONDS = 3600
    api = pe.PanelApi(o)
    o.find_own_window = lambda pid=None: HOST
    assert api.printexp_show(0, 50, 592, 300, 592)["ok"] is True       # cliente 1184 px = escala 2
    assert win.wins[TARGET]["rect"] == (58, 191, 1184, 600)
    o.release()


def test_fora_do_windows_nao_faz_nada(monkeypatch):
    monkeypatch.setattr(pe.os, "name", "posix")  # no CI Windows, simula outro sistema
    o = pe.PrintExpOverlay(win32=None)
    assert o.status() == dict(supported=False, embedded=False, running=False)
    with pytest.raises(pe.EmbedError, match="Windows"):
        o.show(HOST, (0, 0, 800, 600))
    o.release()


def test_painel_tem_a_aba_printexp():
    ui = Path(__file__).resolve().parents[1] / "autorip" / "ui"
    html = (ui / "index.html").read_text(encoding="utf-8")
    script = (ui / "printexp-panel.js").read_text(encoding="utf-8")
    assert 'id="openPrintExp" hidden' in html and 'id="pePanel" hidden' in html and 'id="peArea"' in html
    assert '<script src="/printexp-panel.js"></script>' in html and "initPrintExpPanel();" in html
    assert '["printexp_exe","Atalho ou PrintExp.exe' in html
    for name in ("printexp_status", "printexp_show", "printexp_hide", "printexp_open", "pywebviewready"):
        assert name in script


def test_fora_de_foco_nao_mexe_na_ordem_das_janelas(overlay):
    o, win = overlay
    o.show(HOST, (0, 0, 800, 600))
    win.fg = 999                                 # outro programa em primeiro plano
    with o.lock:
        o._place()
    last = [call for call in win.calls if call[0] == "pos"][-1]
    assert last[1] == TARGET and last[7] & pe.SWP_NOZORDER and last[7] & pe.SWP_NOACTIVATE


def test_reencaixe_logo_depois_de_soltar_mantem_o_acompanhamento(tmp_path):
    import threading
    win = FakeWin32()
    o = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    o.POLL_SECONDS = 0.01
    gate = threading.Event()
    original = o._follow

    def slow_follow(stop):                       # thread antiga ainda saindo
        gate.wait(1)
        original(stop)
    o._follow = slow_follow
    o.show(HOST, (0, 0, 800, 600))
    old = o._thread
    o.release()
    o.show(HOST, (0, 0, 800, 600))               # a thread antiga ainda está viva
    assert o._thread is not old and not o._stop.is_set()
    gate.set()
    old.join(1)
    assert o._thread.is_alive()
    o.release()
    o._thread.join(1)
    assert not o._thread.is_alive()


def test_restaura_depois_de_queda_mesmo_com_outro_printexp_maior(tmp_path):
    win = FakeWin32()
    first = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    first.show(HOST, (0, 0, 800, 600))           # 1024x700 encolhe para 800x600
    first._stop.set()                            # "queda": sem release
    win.wins[500] = dict(pid=2, visible=True, owned=False, rect=(0, 0, 900, 650), style=ORIGINAL_STYLE)
    assert first.find_window() == 500
    pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    assert win.wins[TARGET]["style"] == ORIGINAL_STYLE
    assert win.wins[TARGET]["rect"] == (10, 20, 1024, 700)


def test_queda_com_identificador_reutilizado_por_outro_programa(tmp_path):
    win = FakeWin32()
    first = pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    first.show(HOST, (0, 0, 800, 600))
    first._stop.set()
    win.wins[TARGET]["pid"] = 3                  # o handle agora é do Bloco de Notas
    calls = len(win.calls)
    pe.PrintExpOverlay(win32=win, home=str(tmp_path))
    assert len(win.calls) == calls               # não mexe em janela alheia
    assert not (tmp_path / pe.MARKER_FILE).exists()


def test_painel_reenvia_redimensionamento_durante_sincronizacao():
    js = (Path(__file__).resolve().parents[1] / "autorip/ui/printexp-panel.js").read_text(encoding="utf-8")
    assert "if(peBusy){if(force)pePending=true;return}" in js
    assert "if(pePending&&peOpen){pePending=false;peSync(true)}" in js
