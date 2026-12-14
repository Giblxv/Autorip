import json
import errno

import logging
from types import SimpleNamespace

import pytest

from autorip import paths
import agent.print_agent as print_agent
from agent.print_agent import Config, PrintExpDriver, State, UIPICompatibilityError, ensure_uipi_compatible, move_unique, sha256


def test_sha256_and_move_unique(tmp_path):
    source = tmp_path / "pedido.PRT"
    source.write_bytes(b"prt-test")
    assert sha256(source)

    target = tmp_path / "impressos"
    target.mkdir()
    (target / source.name).write_bytes(b"old")
    moved = move_unique(source, target)

    assert moved.name == "pedido_1.PRT"
    assert moved.read_bytes() == b"prt-test"


def test_move_unique_nao_substitui_arquivo_criado_durante_publicacao(tmp_path, monkeypatch):
    source = tmp_path / "pedido.PRT"
    destination = tmp_path / "impressos"
    source.write_bytes(b"novo")
    competitor = destination / source.name
    original_rename = paths._rename_noreplace
    created = False

    def competing_rename(source_path, destination_path):
        nonlocal created
        if destination_path == str(competitor) and not created:
            destination.mkdir(exist_ok=True)
            competitor.write_bytes(b"concorrente")
            created = True
        return original_rename(source_path, destination_path)

    monkeypatch.setattr(print_agent.os, "link", lambda *_args: (_ for _ in ()).throw(OSError(errno.EXDEV, "cross-device")))
    monkeypatch.setattr(paths, "_rename_noreplace", competing_rename)
    moved = print_agent.move_unique(source, destination)

    assert competitor.read_bytes() == b"concorrente"
    assert moved == destination / "pedido_1.PRT"
    assert moved.read_bytes() == b"novo"
    assert not source.exists()


def test_state_is_persistent(tmp_path):
    db = tmp_path / "state.sqlite3"
    source = tmp_path / "pedido.PRT"
    source.write_bytes(b"data")
    digest = sha256(source)

    state = State(db)
    state.set(source, digest, "detectado")
    state.close()

    reopened = State(db)
    assert reopened.state_for(source.name, digest) == "detectado"
    reopened.close()


def test_state_limita_historico_final_mas_preserva_trabalhos_ativos(tmp_path):
    db = tmp_path / "state.sqlite3"
    state = State(db)
    terminal = [
        (f"final-{index}.PRT", f"digest-{index}", "concluido")
        for index in range(print_agent.MAX_TERMINAL_HISTORY + 17)
    ]
    state.connection.executemany(
        "INSERT INTO jobs(filename,path,sha256,state) VALUES(?,?,?,?)",
        [(name, str(tmp_path / name), digest, status) for name, digest, status in terminal],
    )
    state.connection.execute(
        "INSERT INTO jobs(filename,path,sha256,state) VALUES(?,?,?,?)",
        ("ativo.PRT", str(tmp_path / "ativo.PRT"), "ativo", "carregado"),
    )
    state.connection.commit()
    state.close()

    reopened = State(db)
    terminal_count = reopened.connection.execute(
        "SELECT COUNT(*) FROM jobs WHERE state IN ('concluido', 'revisao_manual')"
    ).fetchone()[0]
    assert terminal_count == print_agent.MAX_TERMINAL_HISTORY
    assert reopened.state_for("ativo.PRT", "ativo") == "carregado"
    assert reopened.state_for("final-0.PRT", "digest-0") is None
    reopened.close()


def test_config_defaults_to_safe_mode(tmp_path, monkeypatch):
    appdata = tmp_path / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    folders = [tmp_path / name for name in ("out", "printed", "error")]
    config_path = tmp_path / "print-agent.json"
    config_path.write_text(
        json.dumps(
            {
                "program_dir": str(tmp_path),
                "agent_exe": str(tmp_path / "PrintExpAgent.exe"),
                "printexp_exe": "",
                "output_folder": str(folders[0]),
                "printed_folder": str(folders[1]),
                "error_folder": str(folders[2]),
            }
        ),
        encoding="utf-8",
    )

    config = Config.load(config_path)
    assert config.state_db.parent == appdata / "AutoRIP"
    assert config.log_file.parent == appdata / "AutoRIP"
    assert config.auto_print is False
    assert config.dry_run is False
    assert config.uipi_guard is True
    assert all(folder.exists() for folder in folders)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_config_rejeita_constantes_json_nao_finitas(tmp_path, constant):
    folders = [tmp_path / name for name in ("out", "printed", "error")]
    path = tmp_path / "print-agent.json"
    path.write_text(json.dumps({
        "program_dir": str(tmp_path),
        "agent_exe": str(tmp_path / "PrintExpAgent.exe"),
        "output_folder": str(folders[0]),
        "printed_folder": str(folders[1]),
        "error_folder": str(folders[2]),
        "custom_option": None,
    }).replace("null", constant), encoding="utf-8")
    with pytest.raises(ValueError, match="Constante JSON nao finita"):
        Config.load(path)


@pytest.mark.parametrize(
    ("agent_level", "target_level"),
    [(0x2000, 0x2000), (0x3000, 0x2000), (None, 0x4000), (0x2000, None)],
)
def test_uipi_allows_equal_lower_or_unknown_levels(agent_level, target_level):
    ensure_uipi_compatible(agent_level, target_level)


def test_uipi_blocks_lower_integrity_agent():
    with pytest.raises(UIPICompatibilityError, match="mesmo nível de privilégio"):
        ensure_uipi_compatible(0x2000, 0x3000)


@pytest.mark.parametrize(
    ("level", "expected"),
    [(0x1000, "low"), (0x2000, "medium"), (0x3000, "high"), (0x4000, "system"), (0x5000, "unknown"), (None, "unknown")],
)
def test_integrity_level_names_cover_windows_boundaries(level, expected):
    assert print_agent.integrity_level_name(level) == expected


def test_process_integrity_level_is_unavailable_off_windows(monkeypatch):
    monkeypatch.setattr(print_agent.os, "name", "posix")
    assert print_agent.process_integrity_level() is None


def test_process_integrity_level_handles_token_api_failure(monkeypatch):
    class Function:
        def __init__(self, result):
            self.result = result
            self.argtypes = None
            self.restype = None

        def __call__(self, *_args):
            return self.result

    kernel32 = SimpleNamespace(
        OpenProcess=Function(0),
        GetCurrentProcess=Function(1),
        GetSidSubAuthorityCount=Function(0),
        GetSidSubAuthority=Function(0),
        CloseHandle=Function(True),
    )
    advapi32 = SimpleNamespace(
        OpenProcessToken=Function(False),
        GetTokenInformation=Function(False),
    )
    monkeypatch.setattr(print_agent.os, "name", "nt")
    monkeypatch.setattr(print_agent.ctypes, "windll", SimpleNamespace(kernel32=kernel32, advapi32=advapi32), raising=False)
    assert print_agent.process_integrity_level(9999) is None


def test_driver_blocks_when_windows_integrity_check_is_inconclusive(tmp_path, monkeypatch):
    folders = [tmp_path / name for name in ("out", "printed", "error")]
    config = Config(
        program_dir=tmp_path,
        agent_exe=tmp_path / "agent.exe",
        printexp_exe=None,
        output_folder=folders[0],
        printed_folder=folders[1],
        error_folder=folders[2],
        state_db=tmp_path / "state.sqlite3",
        log_file=tmp_path / "agent.log",
    )
    config.validate()
    driver = PrintExpDriver(config, logging.getLogger("test-print-agent-fail-closed"))

    class Window:
        def process_id(self):
            return 321

    driver.window = Window()
    monkeypatch.setattr(print_agent.os, "name", "nt")
    monkeypatch.setattr(print_agent, "process_integrity_level", lambda _pid=None: None)
    with pytest.raises(UIPICompatibilityError, match="verificar os níveis de integridade"):
        driver._check_uipi()


def test_invalid_uipi_guard_is_rejected(tmp_path):
    folders = [tmp_path / name for name in ("out", "printed", "error")]
    config_path = tmp_path / "print-agent.json"
    config_path.write_text(
        json.dumps(
            {
                "program_dir": str(tmp_path),
                "agent_exe": str(tmp_path / "PrintExpAgent.exe"),
                "output_folder": str(folders[0]),
                "printed_folder": str(folders[1]),
                "error_folder": str(folders[2]),
                "uipi_guard": "false",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="uipi_guard"):
        Config.load(config_path)


def test_driver_checks_uipi_before_focus(tmp_path, monkeypatch):
    folders = [tmp_path / name for name in ("out", "printed", "error")]
    config = Config(
        program_dir=tmp_path,
        agent_exe=tmp_path / "agent.exe",
        printexp_exe=None,
        output_folder=folders[0],
        printed_folder=folders[1],
        error_folder=folders[2],
        state_db=tmp_path / "state.sqlite3",
        log_file=tmp_path / "agent.log",
    )
    config.validate()
    driver = PrintExpDriver(config, logging.getLogger("test-print-agent"))

    class Window:
        def wait(self, *_args, **_kwargs):
            return None

        def process_id(self):
            return 321

        def set_focus(self):
            raise AssertionError("set_focus não deve ocorrer após bloqueio UIPI")

    driver.window = Window()
    monkeypatch.setattr(print_agent, "process_integrity_level", lambda pid=None: 0x3000 if pid == 321 else 0x2000)
    with pytest.raises(UIPICompatibilityError):
        driver._check_uipi()


def test_metadados_acompanham_o_prt_impresso(tmp_path):
    log = logging.getLogger("teste-agente")
    out, printed = tmp_path / "saida", tmp_path / "impressos"
    out.mkdir()
    prt = out / "arte.PRT"
    prt.write_bytes(b"prt")
    (out / "arte.PRT.meta.json").write_text("{}")
    moved = move_unique(prt, printed)
    assert print_agent.move_sidecar(prt, moved, log) is True
    assert (printed / "arte.PRT.meta.json").is_file() and not (out / "arte.PRT.meta.json").exists()
    # nome repetido no destino: o sidecar segue o nome novo
    prt.write_bytes(b"prt2")
    (out / "arte.PRT.meta.json").write_text("{}")
    second = move_unique(prt, printed)
    assert second.name == "arte_1.PRT" and print_agent.move_sidecar(prt, second, log)
    assert (printed / "arte_1.PRT.meta.json").is_file()
    # sem sidecar: nada a fazer, sem erro
    assert print_agent.move_sidecar(out / "nada.PRT", printed / "nada.PRT", log) is False


def test_falha_no_sidecar_nao_derruba_impressao(tmp_path, monkeypatch, caplog):
    out = tmp_path / "saida"
    out.mkdir()
    (out / "a.PRT.meta.json").write_text("{}")
    monkeypatch.setattr(print_agent.os, "link", lambda *a: (_ for _ in ()).throw(PermissionError("preso")))
    with caplog.at_level(logging.WARNING):
        assert print_agent.move_sidecar(out / "a.PRT", tmp_path / "a.PRT", logging.getLogger("t")) is False
    assert "não acompanharam" in caplog.text


def test_sidecar_nao_substitui_destino_criado_concorrentemente(tmp_path, monkeypatch):
    out, printed = tmp_path / "saida", tmp_path / "impressos"
    out.mkdir(); printed.mkdir()
    source = out / "arte.PRT"
    sidecar = out / "arte.PRT.meta.json"
    destination = printed / "arte.PRT"
    target = printed / "arte.PRT.meta.json"
    source.write_bytes(b"prt")
    sidecar.write_text("novo", encoding="utf-8")
    original_link = print_agent.os.link
    created = False

    def competing_link(source_path, destination_path):
        nonlocal created
        if not created:
            target.write_text("concorrente", encoding="utf-8")
            created = True
        return original_link(source_path, destination_path)

    monkeypatch.setattr(print_agent.os, "link", competing_link)
    assert print_agent.move_sidecar(source, destination, logging.getLogger("t")) is False
    assert target.read_text(encoding="utf-8") == "concorrente"
    assert sidecar.read_text(encoding="utf-8") == "novo"


def test_sidecar_cross_volume_publica_temporario_sem_sobrescrever(tmp_path, monkeypatch):
    out, printed = tmp_path / "saida", tmp_path / "impressos"
    out.mkdir(); printed.mkdir()
    source = out / "arte.PRT"
    sidecar = out / "arte.PRT.meta.json"
    destination = printed / "arte.PRT"
    source.write_bytes(b"prt")
    sidecar.write_bytes(b"metadata")
    original_rename = paths._rename_noreplace
    seen = []

    def cross_device(*_args):
        raise OSError(errno.EXDEV, "cross-device")

    def observed_rename(part, final):
        seen.append((part, final))
        assert open(part, "rb").read() == b"metadata"
        return original_rename(part, final)

    monkeypatch.setattr(print_agent.os, "link", cross_device)
    monkeypatch.setattr(paths, "_rename_noreplace", observed_rename)
    assert print_agent.move_sidecar(source, destination, logging.getLogger("t")) is True
    target = destination.with_name(destination.name + ".meta.json")
    assert target.read_bytes() == b"metadata"
    assert not sidecar.exists()
    assert len(seen) == 1
    assert not list(printed.glob(".print-agent-meta-*.part"))


@pytest.mark.parametrize(
    "texts",
    [["Print completed", "Error: media jam"], ["Impressão concluída", "Falha ao imprimir"]],
)
def test_confirmacao_do_print_exp_prioriza_erro_sobre_texto_de_sucesso(texts, monkeypatch):
    driver = PrintExpDriver.__new__(PrintExpDriver)
    driver.config = SimpleNamespace(confirm_timeout=5, confirmation_regexes=(r"completed", r"conclu[ií]do"))
    driver._visible_texts = lambda: texts
    monkeypatch.setattr(print_agent.time, "monotonic", lambda: 0)
    with pytest.raises(RuntimeError, match="mensagem de erro"):
        driver.wait_confirmation()


def test_confirmacao_do_print_exp_aceita_sucesso_sem_erro(monkeypatch):
    driver = PrintExpDriver.__new__(PrintExpDriver)
    driver.config = SimpleNamespace(confirm_timeout=5, confirmation_regexes=(r"completed",))
    driver._visible_texts = lambda: ["Print completed"]
    monkeypatch.setattr(print_agent.time, "monotonic", lambda: 0)
    assert driver.wait_confirmation() is True
