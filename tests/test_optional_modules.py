import sys
from types import SimpleNamespace

import pytest
from PIL import Image
from autorip.nesting import nest, Placements
from autorip.bgremove import remove_background


def test_nesting_respeita_folha_quantidades_e_nao_sobrepoe():
    placed = nest([("a", 10.0001, 4.0001, 8), ("grande", 99, 99, 1)], 20.5, 20, gap_cm=.2)
    assert len(placed) == 8 and placed.unplaced == ["grande"]
    for i, a in enumerate(placed):
        assert a['x_cm'] + a['largura_cm'] <= 20.5
        assert a['y_cm'] + a['altura_cm'] <= 20
        for b in placed[i+1:]:
            if a['folha'] != b['folha']:
                continue
            assert (a['x_cm']+a['largura_cm'] <= b['x_cm'] or
                    b['x_cm']+b['largura_cm'] <= a['x_cm'] or
                    a['y_cm']+a['altura_cm'] <= b['y_cm'] or
                    b['y_cm']+b['altura_cm'] <= a['y_cm'])


def test_nesting_rotacao_e_resultados_independentes():
    placed = nest([("rotacionada", 8.0001, 3.0001, 1)], 4, 9, gap_cm=0)
    assert placed[0]['girado'] and placed[0]['largura_cm'] == 3.0001
    a, b = Placements(), Placements()
    a.unplaced.append('x')
    assert b.unplaced == []


@pytest.mark.parametrize("items", [[('a',0,3,1)], [('a',3,3,1.5)], [('a',float('inf'),3,1)]])
def test_nesting_rejeita_medidas_e_quantidades_invalidas(items):
    with pytest.raises(ValueError):
        nest(items, 20, 20)


@pytest.mark.parametrize("items", [
    [("grande", 10**1000, 1, 1)],
    [("grande", 1e100, 1, 1)],
])
def test_nesting_rejeita_medidas_fora_da_faixa_decimal_com_erro_de_validacao(items):
    with pytest.raises(ValueError):
        nest(items, 20, 20)


def test_nesting_rejeita_inteiros_enormes_em_largura_da_folha_e_espacamento():
    with pytest.raises(ValueError, match="Largura da folha"):
        nest([], 10**1000, 20)
    with pytest.raises(ValueError, match="espacamento"):
        nest([], 20, 20, gap_cm=10**1000)


def test_bgremove_exige_modelo_local_antes_de_importar_rembg(tmp_path):
    with pytest.raises(ValueError, match='model_path'):
        remove_background('origem', 'destino')
    with pytest.raises(FileNotFoundError):
        remove_background('origem', 'destino', str(tmp_path/'ausente.onnx'))


def test_bgremove_rejeita_modelo_vazio_antes_de_importar_rembg(tmp_path, monkeypatch):
    model = tmp_path / 'vazio.onnx'
    model.write_bytes(b'')
    monkeypatch.setitem(sys.modules, 'rembg', SimpleNamespace(
        new_session=lambda *args, **kwargs: pytest.fail('o modelo não deveria ser carregado'),
        remove=lambda *args, **kwargs: pytest.fail('a arte não deveria ser carregada')))

    with pytest.raises(ValueError, match='modelo ONNX local está vazio'):
        remove_background('origem', 'destino', str(model))


def test_bgremove_rejeita_origem_ausente_ou_link_antes_de_carregar_modelo(tmp_path, monkeypatch):
    model = tmp_path / 'local.onnx'
    model.write_bytes(b'session mock')
    monkeypatch.setitem(sys.modules, 'rembg', SimpleNamespace(
        new_session=lambda *args, **kwargs: pytest.fail('o modelo não deveria ser carregado'),
        remove=lambda *args, **kwargs: pytest.fail('a arte não deveria ser carregada')))
    with pytest.raises(FileNotFoundError):
        remove_background(str(tmp_path / 'ausente.png'), str(tmp_path / 'result.png'), str(model))
    source = tmp_path / 'source.png'
    Image.new('RGBA', (2, 2), (1, 2, 3, 255)).save(source)
    link = tmp_path / 'source-link.png'
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip('Symlink indisponível')
    with pytest.raises(FileNotFoundError):
        remove_background(str(link), str(tmp_path / 'result-link.png'), str(model))


def test_bgremove_publica_png_sem_sobrescrever_e_aplica_alpha(tmp_path, monkeypatch):
    source, target = tmp_path/'source.png', tmp_path/'result.png'
    Image.new('RGBA',(10,10),(10,20,30,80)).save(source)
    target.write_bytes(b'original')
    model = tmp_path/'local.onnx'
    model.write_bytes(b'session mock')
    sessions = []
    prepared_images = []
    def new_session(name, **kwargs):
        sessions.append((name,kwargs));return 'local'
    def remove(image, session):
        prepared_images.append(image)
        return image
    monkeypatch.setitem(sys.modules,'rembg',SimpleNamespace(
        new_session=new_session, remove=remove))
    output = remove_background(str(source), str(target), str(model), alpha_cut=100)
    assert target.read_bytes() == b'original'
    assert len(prepared_images) == 1
    with pytest.raises(ValueError, match='closed image'):
        prepared_images[0].getpixel((0, 0))
    with Image.open(output) as image:
        assert image.mode == 'RGBA' and image.getchannel('A').getextrema() == (0,0)
    assert sessions == [('u2net_custom',{'model_path':str(model)})]
    assert not list(tmp_path.glob('*.part'))


def test_bgremove_fecha_imagem_preparada_quando_inferencia_falha(tmp_path, monkeypatch):
    source, model = tmp_path/'source.png', tmp_path/'local.onnx'
    Image.new('RGB', (2, 2), 'white').save(source)
    model.write_bytes(b'model')
    prepared_images = []

    def remove(image, session):
        prepared_images.append(image)
        raise RuntimeError('falha simulada da inferência')

    monkeypatch.setitem(sys.modules, 'rembg', SimpleNamespace(
        new_session=lambda *args, **kwargs: object(), remove=remove))
    with pytest.raises(RuntimeError, match='falha simulada'):
        remove_background(str(source), str(tmp_path/'out.png'), str(model))
    assert len(prepared_images) == 1
    with pytest.raises(ValueError, match='closed image'):
        prepared_images[0].getpixel((0, 0))
