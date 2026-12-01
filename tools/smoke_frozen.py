"""Exercita o executável real: inicialização, login, upload, PRT e encerramento."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import subprocess
import struct
import tempfile
import time
import zlib
from urllib.request import Request, urlopen

from PIL import Image, ImageCms


def write_large_artwork(path):
    """PNG válido de 400 MP para inspecionar cabeçalho no executável real."""
    with path.open("wb") as target:
        target.write(b"\x89PNG\r\n\x1a\n")

        def chunk(kind, data):
            target.write(struct.pack(">I", len(data)) + kind + data)
            target.write(struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff))

        chunk(b"IHDR", struct.pack(">IIBBBBB", 20000, 20000, 1, 0, 0, 0, 0))
        compressor = zlib.compressobj(level=1)
        for _ in range(20000):
            data = compressor.compress(b"\0" * 2501)
            if data:
                chunk(b"IDAT", data)
        chunk(b"IDAT", compressor.flush())
        chunk(b"IEND", b"")


def smoke(executable, expected_version):
    with tempfile.TemporaryDirectory(prefix="autorip-smoke-") as folder:
        home = Path(folder)
        mark=home / "smoke-watermark.png"
        Image.new("RGBA",(128,128),(230,40,70,127)).save(mark)
        config = dict(auto_mode=False, offline_mode=True, auto_update=False,
                      label_enabled=False, dpi_x=720, dpi_y=2400,
                      margin_top_in=0, margin_bottom_in=0, poll_seconds=.25,
                      watermark_path=str(mark), watermark_opacity=.35)
        (home / "autorip.json").write_text(json.dumps(config), encoding="utf-8")
        env = dict(os.environ, AUTORIP_HOME=str(home), AUTORIP_NOBROWSER="1")
        # O bootloader Windows pode manter stdout válido quando o chamador o
        # redireciona. Nesse caso main() não cria autorip.log: capture ambos.
        with (home / "console.log").open("wb") as capture:
            process = subprocess.Popen([str(Path(executable).resolve()), "--web"], env=env,
                                       stdout=capture, stderr=subprocess.STDOUT)
            token = ""
            base = None

            def logs():
                return "\n".join(path.read_text(encoding="utf-8", errors="replace")
                                 for path in (home / "autorip.log", home / "console.log")
                                 if path.exists())

            def api(path, data=None, raw=None):
                payload = raw if raw is not None else json.dumps(data).encode() if data is not None else None
                headers = {"X-Token": token}
                if payload is not None:
                    headers["Content-Type"] = "application/octet-stream" if raw is not None else "application/json"
                request = Request(base + path, data=payload, headers=headers)
                with urlopen(request, timeout=10) as response:
                    return json.load(response)

            try:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(f"Executavel encerrou antes de iniciar: {process.returncode}")
                    match = re.search(r"AutoRIP em (http://127\.0\.0\.1:\d+)/", logs())
                    if match:
                        base = match.group(1)
                        break
                    time.sleep(.25)
                if base is None:
                    raise TimeoutError("Executavel nao informou endereco local em 90 segundos")
                state = api("/api/state")
                if state.get("version") != expected_version:
                    raise RuntimeError(f"Versao do executavel inesperada: {state.get('version')}")
                token = api("/api/setpass", {"new": "Smoke-test-only-123"})["token"]
                # watchdog empacotado: a hot folder precisa reagir por eventos do sistema.
                panel_log = "\n".join(api("/api/state").get("log") or [])
                if "Hot folder: eventos do sistema ativos" not in panel_log:
                    raise RuntimeError("Observador de eventos da hot folder ausente do pacote")
                network = api('/api/printexp/network')
                if not isinstance(network.get('local_ipv4s'), list):
                    raise RuntimeError('Consulta IPv4 ausente do pacote')
                with urlopen(base + '/printexp-network.js', timeout=10) as response:
                    if b'renderPrintExpNetwork' not in response.read():
                        raise RuntimeError('JavaScript de configuração IPv4 ausente do pacote')
                artwork = Image.new("RGBA", (72, 72), (20, 140, 210, 255))
                alpha = Image.new("L", artwork.size)
                alpha.putdata([x * 255 // 71 for _ in range(72) for x in range(72)])
                artwork.putalpha(alpha)
                alpha.close()
                embedded = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
                # Exercite o algoritmo e os assets do planejador no pacote real.
                hot = Path(api("/api/settings")["hot_folder"])
                planned_source = hot / "planejamento.png"
                artwork.save(planned_source, dpi=(300, 300))
                planned_bytes = planned_source.read_bytes()
                plan = api("/api/layout/plan", {"items": [{"name": planned_source.name,
                           "width_cm": 3, "quantity": 2}], "allow_rotation": True})
                if (len(plan["items"]) != 2 or not 0 < plan["utilization"] <= 1
                        or "<svg" not in plan["svg"] or planned_source.read_bytes() != planned_bytes):
                    raise RuntimeError("Planejador do executável não preservou as peças e a fonte")
                with urlopen(base + "/planner.js", timeout=10) as response:
                    if b"computeSheetPlan" not in response.read():
                        raise RuntimeError("JavaScript do planejador ausente do pacote")
                planned_source.unlink()
                # O planejador lê só metadados: valide o antigo teto do RIP e
                # o teto interno do Pillow sem alocar um RGBA de 400 MP no CI.
                large_source = hot / "large-artwork.png"
                write_large_artwork(large_source)
                large_plan = api("/api/layout/plan", {"items": [{"name": large_source.name,
                                 "width_cm": 3, "quantity": 1}]})
                if (len(large_plan["items"]) != 1
                        or large_plan["items"][0]["source_width_px"] != 20000
                        or large_plan["items"][0]["source_height_px"] != 20000):
                    raise RuntimeError("Executável não aceitou o cabeçalho da arte de 400 MP")
                large_source.unlink()
                # Um controle sem ICC e duas artes com o mesmo perfil exercitam
                # a primeira compilação e a reutilização dentro do executável.
                jobs=[]
                for name, profile in [("smoke", b""), ("icc-first", embedded), ("icc-reused", embedded)]:
                    image = io.BytesIO()
                    artwork.save(image, format="PNG", icc_profile=profile)
                    job = api(f"/api/upload?name={name}.png&width=2.54", raw=image.getvalue())
                    jobs.append(job["id"])
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        state = api("/api/state")
                        result = next((item for item in state["jobs"] if item["id"] == job["id"]), None)
                        if result and result["status"] == "erro":
                            raise RuntimeError(f"RIP do executavel falhou: {result.get('error')}")
                        if result and result["status"] == "pronto":
                            break
                        time.sleep(.25)
                    else:
                        raise TimeoutError("RIP nao terminou em 60 segundos")
                artwork.close()
                prints = api("/api/prints")
                if len(prints) != 3 or any(abs(item["width_cm"] - 2.54) > .01 for item in prints):
                    raise RuntimeError("Os três PRTs nao apareceram na fila com a medida esperada")
                files = list((home / "saida").glob("*.PRT"))
                if len(files) != 3 or any(path.stat().st_size <= 48 for path in files):
                    raise RuntimeError("Executavel nao publicou três PRTs completos")
                if len({path.read_bytes() for path in files}) != 1:
                    raise RuntimeError("Os PRTs sem ICC e com o mesmo perfil sRGB divergiram")
                previews=[(home / "thumbs" / (job_id + ".jpg")).read_bytes() for job_id in jobs]
                if len(set(previews)) != 1 or not previews[0]:
                    raise RuntimeError("Prévias com a mesma marca divergiram entre trabalhos")
                api("/api/shutdown", {})
                process.wait(timeout=20)
                if process.returncode:
                    raise RuntimeError(f"Executavel encerrou com codigo {process.returncode}")
                print(f"Smoke test aprovado: AutoRIP {expected_version}, login, planejamento de duas peças e arte de 400 MP, assets, três uploads com alfa variável, PRTs 2.54 cm idênticos sem ICC/com ICC repetido, prévias idênticas com marca e encerramento.")
            except BaseException:
                print(logs()[-5000:])
                raise
            finally:
                if process.poll() is None:
                    if os.name == "nt":
                        # Encerre também o filho do bootloader one-file, que mantém
                        # os locks e o diretório temporário abertos no Windows.
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=15, check=False)
                    else:
                        process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("expected_version")
    args = parser.parse_args()
    smoke(args.executable, args.expected_version)
