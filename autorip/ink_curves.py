"""Curvas de linearização de tinta por canal (volume ICC -> volume impresso).

A saída do ICC diz quanto de cada tinta a cor pede (0..1). A curva converte
esse valor no volume de tinta realmente depositado, antes do meio-tom
(gota pequena/grande). Sem curva ("linear"), o volume é o próprio valor ICC.

"flexiprint": medida em 03/12/2026 comparando, plano a plano, o PRT do
FlexiPrint com o do AutoRIP para o mesmo PNG de teste
(tools/rip_comparison_chart.py), mesma impressora (720 x 2400, 12 canais) e o
mesmo perfil "Sublinks_DTF_E602 LM720x2400 8Pass". 270 regiões por canal;
erro médio de 0,1 a 2 pontos de volume. O FlexiPrint deposita bem menos tinta
que a saída ICC direta: até ~0,5 só com gotas pequenas, gotas grandes apenas
nos tons mais fortes. O branco não usa curva (é igual nos dois RIPs).
"""
import numpy as np

KNOTS = tuple(i / 20 for i in range(21))

PRESETS = {
    "linear": None,
    "flexiprint": {
        "C": (0.000, 0.004, 0.012, 0.021, 0.032, 0.046, 0.063, 0.081, 0.108, 0.138, 0.165,
              0.194, 0.227, 0.280, 0.352, 0.411, 0.456, 0.497, 0.534, 0.579, 0.630),
        "M": (0.000, 0.009, 0.018, 0.029, 0.043, 0.058, 0.076, 0.095, 0.117, 0.150, 0.190,
              0.227, 0.261, 0.299, 0.354, 0.433, 0.541, 0.643, 0.717, 0.801, 0.899),
        "Y": (0.000, 0.012, 0.024, 0.037, 0.053, 0.071, 0.091, 0.115, 0.143, 0.178, 0.224,
              0.267, 0.295, 0.333, 0.394, 0.454, 0.512, 0.617, 0.750, 0.850, 0.948),
        "K": (0.000, 0.005, 0.015, 0.028, 0.040, 0.054, 0.070, 0.087, 0.105, 0.126, 0.151,
              0.179, 0.215, 0.267, 0.342, 0.433, 0.509, 0.580, 0.660, 0.741, 0.822),
    },
}
DEFAULT = "flexiprint"


def curve(name):
    """Pontos da curva (dict canal -> 21 valores) ou None para linear."""
    if name not in PRESETS:
        raise ValueError(f"curva de tinta desconhecida: {name!r}")
    return PRESETS[name]


def _validate_values(values):
    """Rejeita volumes que poderiam ser truncados ou contaminar o RIP."""
    if not isinstance(values, np.ndarray) or not np.issubdtype(values.dtype, np.floating):
        raise ValueError("volumes de tinta precisam ser um array NumPy de ponto flutuante.")
    if not np.isfinite(values).all() or np.any((values < 0) | (values > 1)):
        raise ValueError("volumes de tinta precisam ser finitos e estar entre 0 e 1.")
    return values


def apply_values(name, values, channel):
    """Aplica a curva a valores 0..1 (np.interp exato; para LUTs pequenas)."""
    values = _validate_values(values)
    points = curve(name)
    if points is None:
        return values
    return np.interp(values, KNOTS, points[channel]).astype(values.dtype, copy=False)


def apply_cmyk(name, cmyk):
    """Aplica a curva no lugar a um array float32 (..., 4) em C, M, Y, K.

    Usa a mesma interpolação de apply_values: o caminho por tabela de 256
    valores e o caminho direto produzem exatamente os mesmos volumes.
    """
    if not isinstance(cmyk, np.ndarray) or cmyk.ndim < 1 or cmyk.shape[-1] != 4:
        raise ValueError("CMYK deve ser um array com quatro canais no último eixo.")
    _validate_values(cmyk)
    points = curve(name)
    if points is None:
        return cmyk
    for channel, key in enumerate("CMYK"):
        values = cmyk[..., channel]
        values[...] = np.interp(values, KNOTS, points[key])
    return cmyk
