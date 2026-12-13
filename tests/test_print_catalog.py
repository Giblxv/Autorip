import os
import stat
from pathlib import Path
from urllib.parse import parse_qs,urlsplit

import numpy as np
import pytest
from PIL import Image

from autorip import prints
from autorip.prt import PrtWriter


def output(app, name='art.PRT', dots=32):
    path = Path(app.s.output_folder)/name
    writer = PrtWriter(path,300,300,20,dots)
    writer.write_block([np.zeros((20,dots),dtype=np.uint8)]*12)
    writer.close()
    return path


def test_consultas_sem_mudancas_nao_reabrem_cabecalhos_nem_sidecars(app,monkeypatch):
    output(app)
    calls=[]
    original=prints.read_header
    def load(path): calls.append(path);return original(path)
    monkeypatch.setattr(prints,'read_header',load)
    metadata=[]
    original_metadata=app._read_output_metadata
    def read_meta(path): metadata.append(path);return original_metadata(path)
    monkeypatch.setattr(app,'_read_output_metadata',read_meta)
    first=app.list_prints()
    assert all(app.list_prints()==first for _ in range(5))
    assert len(calls)==len(metadata)==1


def test_mudanca_de_metadados_nao_reabre_prt(app,monkeypatch):
    path = output(app)
    app.list_prints()
    calls = []
    original = prints.read_header

    def load(value):
        calls.append(value)
        return original(value)

    monkeypatch.setattr(prints, 'read_header', load)
    before = path.stat()
    original_mode = stat.S_IMODE(before.st_mode)
    changed_mode = original_mode ^ stat.S_IXUSR
    os.chmod(path, changed_mode)
    try:
        if path.stat().st_ctime_ns == before.st_ctime_ns:
            pytest.skip('o sistema não atualiza ctime ao alterar metadados')
        assert app.list_prints()
        assert calls == []
    finally:
        os.chmod(path, original_mode)


def test_sidecar_novo_e_alterado_invalidam_cache(app):
    path=output(app)
    assert app.list_prints()[0]['width_cm'] != 8
    app._write_output_metadata(str(path),dict(width_cm=8,height_cm=4))
    assert app.list_prints()[0]['width_cm']==8
    app._write_output_metadata(str(path),dict(width_cm=7,height_cm=3))
    assert app.list_prints()[0]['width_cm']==7
    Path(str(path)+'.meta.json').unlink()
    assert app.list_prints()[0]['width_cm'] != 7


def test_prt_substituido_ou_truncado_e_revalidado(app):
    path=output(app)
    assert app.list_prints()[0]['width_cm']==.27
    staged=output(app,'replacement.PRT',300)
    os.replace(staged,path)
    assert app.list_prints()[0]['width_cm']==2.54
    path.write_bytes(b'invalid')
    assert app.list_prints()==[]


def test_prt_invalido_nao_e_reaberto_ate_a_assinatura_mudar(app, monkeypatch):
    path = Path(app.s.output_folder) / "incompleto.PRT"
    path.write_bytes(b"cabecalho incompleto")
    calls = []
    original = prints.read_header

    def read(path_value):
        calls.append(path_value)
        return original(path_value)

    monkeypatch.setattr(prints, "read_header", read)
    assert app.list_prints() == []
    assert app.list_prints() == []
    assert calls == [str(path)]

    path.write_bytes(b"cabecalho incompleto e mais dados")
    assert app.list_prints() == []
    assert calls == [str(path), str(path)]

    staged = output(app, "incompleto-novo.PRT", 8)
    os.replace(staged, path)
    listed = app.list_prints()
    assert [item["name"] for item in listed] == ["incompleto.PRT"]
    assert len(calls) == 3


def test_cache_de_prt_invalido_remove_caminho_de_arquivo_excluido(app):
    path = Path(app.s.output_folder) / "incompleto.PRT"
    path.write_bytes(b"cabecalho incompleto")

    assert app.list_prints() == []
    assert str(path) in app.print_catalog._invalid

    path.unlink()
    assert app.list_prints() == []
    assert str(path) not in app.print_catalog._invalid


def test_margens_alteradas_recalculam_fallback_sem_reler_prt(app):
    output(app)
    app.s.margin_top_in=app.s.margin_bottom_in=0
    before=app.list_prints()[0]['height_cm']
    app.s.margin_top_in=.05
    assert app.list_prints()[0]['height_cm']<before


@pytest.mark.parametrize('metadata', [('invalido', 4), (float('nan'), 4), (2, 0), True])
def test_sidecar_malformado_nao_oculta_prt_valido(app, monkeypatch, metadata):
    output(app)
    monkeypatch.setattr(app, '_read_output_metadata', lambda _path: metadata)

    listed = app.list_prints()

    assert len(listed) == 1
    assert listed[0]['width_cm'] == pytest.approx(.27)


def test_miniatura_nova_no_mesmo_nome_altera_url_do_cache(app):
    output(app)
    first=app.list_prints()[0]['thumb']
    folder=Path(app.home)/'thumbs'/'by_name'
    folder.mkdir(parents=True,exist_ok=True)
    thumb=folder/'art.jpg'
    Image.new('RGB',(16,16),'red').save(thumb)
    second=app.list_prints()[0]['thumb']
    replacement=folder/'new.jpg'
    Image.new('RGB',(16,16),'blue').save(replacement)
    os.replace(replacement,thumb)
    third=app.list_prints()[0]['thumb']
    assert len({first,second,third})==3
    assert parse_qs(urlsplit(third).query)['name']==['art']


def test_miniatura_nao_regular_nao_vira_versao_de_cache(app):
    output(app)
    first = app.list_prints()[0]['thumb']
    folder = Path(app.home) / 'thumbs' / 'by_name'
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / 'art.jpg'
    target.mkdir()
    assert app.list_prints()[0]['thumb'] == first

    target.rmdir()
    try:
        target.symlink_to(Path(app.home) / 'nao-existe.jpg')
    except (OSError, NotImplementedError):
        pytest.skip('Symlink indisponível neste ambiente')
    assert app.list_prints()[0]['thumb'] == first


def test_fifo_preserva_ordem_dentro_do_mesmo_segundo(app):
    # Cria primeiro o mais novo para que ordem de listagem não decida a fila.
    newer=output(app,'newer.PRT');older=output(app,'older.PRT')
    base=1700000000*10**9
    os.utime(newer,ns=(base+900_000_000,base+900_000_000))
    os.utime(older,ns=(base+100_000_000,base+100_000_000))
    assert [p['name'] for p in app.list_prints()]==['older.PRT','newer.PRT']


def test_limite_cache_e_remocao_de_arquivos(app,monkeypatch):
    monkeypatch.setattr(prints,'MAX_CACHED_PRINTS',2)
    for i in range(4):output(app,f'art{i}.PRT')
    assert len(app.list_prints())==4 and len(app.print_catalog._cache)==2
    for path in Path(app.s.output_folder).glob('*.PRT'):path.unlink()
    assert app.list_prints()==[] and app.print_catalog._cache=={}


def test_consultas_concorrentes_compartilham_cache(app,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    output(app)
    calls=[]
    original=prints.read_header
    def read(path):calls.append(path);return original(path)
    monkeypatch.setattr(prints,'read_header',read)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:app.list_prints(),range(12)))
    assert all(result==results[0] for result in results)
    assert len(calls)==1
