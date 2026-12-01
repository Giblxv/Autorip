# Repositórios de código aberto avaliados para o AutoRIP (dezembro/2026)

Critérios para incorporar algo ao programa:

1. **PRT idêntico byte a byte** ao da versão anterior (ou diferença documentada).
2. **Instalador abaixo de 100 MiB**: clientes até a v0.8.45 não baixam acima disso.
3. **Licença compatível** com distribuição em `.exe` sem abrir o código do AutoRIP
   (MIT, BSD, Apache; LGPL só com cuidado; GPL/AGPL não).
4. Ganho **medido** no pipeline real, não em microbenchmark isolado.

## Implementados na v0.8.48

| Projeto / técnica | Licença | Resultado medido |
|---|---|---|
| **Morfologia por deslocamentos** (técnica clássica de decomposição do disco, sobre NumPy/SciPy já presentes) | — | Branco: fechar furos + recuo de 892 ms → 139 ms por tira (6,4×). RIP de 30 cm: 10,6 s → 6,3 s. PRT idêntico em todos os cenários testados e 40 casos aleatórios contra a EDT. A EDT continua para raios grandes. |
| **[watchdog](https://pypi.org/project/watchdog/)** | Apache-2.0 | Reação a arquivo novo na hot folder: média 942 ms → 13 ms (pior caso 1,8 s → 96 ms). Polling continua como reserva (rede, falhas, ausência da biblioteca). |

## Avaliados e não implementados agora

| Projeto | Licença | Motivo |
|---|---|---|
| **Numba** | BSD | Ganho possível no meio-tom (hoje ~39% do render), mas `llvmlite` adiciona dezenas de MiB e estouraria o limite de 100 MiB do instalador. Reavaliar quando os clientes estiverem na v0.8.47+ (limite de 512 MiB). |
| **OpenCV** (`distanceTransform`) | Apache-2.0 | Não aceita amostragem anisotrópica (720 × 2400 dpi), então não reproduz o disco físico atual; também adicionaria ~40 MiB. A morfologia por deslocamentos resolveu o mesmo gargalo sem dependência nova. |
| **libvips / pyvips** | LGPL | Útil para artes gigantes com pouca RAM, mas exige DLLs nativas grandes e mudança de arquitetura na leitura/reamostragem; o Lanczos por tiras precisaria ser revalidado byte a byte. Candidato a projeto próprio. |
| **BiRefNet** (ONNX) | MIT | Remoção de fundo de alta qualidade, mas o modelo tem centenas de MiB e o `onnxruntime` também é grande. Pode entrar como download opcional configurado pelo usuário em `autorip/bgremove.py`, fora do instalador. |
| **Real-ESRGAN ncnn-vulkan** | MIT | Ampliação de artes pequenas por GPU. Executável externo opcional; não cabe no instalador junto com os modelos. |
| **SVGnest / Deepnest** | MIT | Encaixe irregular economizaria filme, mas são projetos JavaScript; exigiria porte do algoritmo. |
| **libnest2d / pynest2d** | LGPL-3.0 | Mesmo objetivo; LGPL e binários nativos exigem cuidado no empacotamento. |
| **Gutenprint (EvenTone)** | GPL + patente | Incompatível com o AutoRIP fechado. Apenas referência. |

As licenças acima vêm de PyPI, Hugging Face e páginas dos projetos; confira o
arquivo LICENSE de cada repositório antes de incorporar qualquer um.
