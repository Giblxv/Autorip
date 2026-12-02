"""PRT de diagnóstico de canais: uma faixa por plano, sem misturar canais."""
import numpy as np

from autorip.prt import read_header, read_rows
from tools import channel_test_prt


def test_cada_faixa_usa_somente_o_seu_plano(tmp_path, monkeypatch):
    monkeypatch.setattr(channel_test_prt, "WIDTH_CM", 2.0)
    monkeypatch.setattr(channel_test_prt, "BAND_CM", 0.4)
    monkeypatch.setattr(channel_test_prt, "GAP_CM", 0.1)
    path = str(tmp_path / "canais.prt")
    rows, dots = channel_test_prt.build(path, 360, 720, channels=12)
    header = read_header(path)
    assert (header["n_rows"], header["n_dots"], header["n_channels"]) == (rows, dots, 12)
    planes = read_rows(path, 0, rows)
    band = round(0.4 / 2.54 * 720)
    gap = round(0.1 / 2.54 * 720)
    for channel, plane in enumerate(planes):
        used = np.nonzero(plane.any(axis=1))[0]
        start = gap + channel * (band + gap)
        assert used.min() >= start and used.max() < start + band
        assert set(np.unique(plane)) == {0, channel_test_prt.LEVEL}
        # O número fica vazado: a faixa não é um retângulo cheio.
        assert 0.3 < (plane[start:start + band] > 0).mean() < 1.0


def test_espelhamento_inverte_a_faixa(tmp_path, monkeypatch):
    monkeypatch.setattr(channel_test_prt, "WIDTH_CM", 1.0)
    monkeypatch.setattr(channel_test_prt, "BAND_CM", 0.3)
    mirrored, plain = str(tmp_path / "a.prt"), str(tmp_path / "b.prt")
    rows, _ = channel_test_prt.build(mirrored, 360, 360, channels=4, mirror=True)
    channel_test_prt.build(plain, 360, 360, channels=4, mirror=False)
    a, b = read_rows(mirrored, 0, rows), read_rows(plain, 0, rows)
    assert all(np.array_equal(x, y[:, ::-1]) for x, y in zip(a, b))
