"""Atualizador opcional do AutoRIP baseado em releases do GitHub.

O atualizador só aceita a API/release do repositório configurado, baixa o
instalador e confirma seu SHA-256. Ele nunca instala sozinho: o painel avisa
que há versão nova e o instalador só roda quando o operador aceita
(``install_staged``). Em código-fonte ou modo offline não faz chamadas externas.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from .net_safety import NoRedirect

REPOSITORY = "Giblxv/Autorip"
# Lista recente, não /latest: uma release publicada sem instalador (por
# exemplo, quando o build falha) não pode travar as atualizações dos clientes.
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=20"
MAX_JSON_BYTES = 2 * 1024 * 1024
# O instalador passou de 100 MiB na v0.8.34; o teto antigo fazia todo
# download abortar. O SHA-256 do manifesto continua obrigatório.
MAX_INSTALLER_BYTES = 512 * 1024 * 1024
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
RECHECK_SECONDS = 6 * 60 * 60          # com o programa aberto, procura de novo a cada 6 h
RELEASE_PAGE = f"https://github.com/{REPOSITORY}/releases/tag/{{tag}}"
_ALLOWED_DOWNLOAD_HOSTS = {
    "github.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com",
    "release-assets.githubusercontent.com",
}


class _SafeReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        if not _allowed_download_redirect_url(newurl):
            return None
        return super().redirect_request(request, response, code, message, headers, newurl)


def _version(value):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", str(value or "").strip())
    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


def _safe_release_tag(tag):
    """Release tag SemVer curta; nunca permite separadores de caminho."""
    return (type(tag) is str and len(tag) <= 80
            and re.fullmatch(r"v?\d{1,6}\.\d{1,6}\.\d{1,6}(?:[-+][A-Za-z0-9][A-Za-z0-9.+-]*)?", tag) is not None)


def _allowed_download_url(url):
    parsed = urllib.parse.urlsplit(url)
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and (parsed.hostname or "").lower().rstrip(".") in _ALLOWED_DOWNLOAD_HOSTS)


def _allowed_download_redirect_url(url):
    """Aceita CDN autorizada ou o caminho de download do repositório no GitHub."""
    if not _allowed_download_url(url):
        return False
    parsed = urllib.parse.urlsplit(url)
    if (parsed.hostname or "").lower().rstrip(".") != "github.com":
        return True
    return (parsed.port is None and not parsed.query and not parsed.fragment
            and parsed.path.startswith(f"/{REPOSITORY}/releases/download/"))


def _release_asset_url(url, tag, filename):
    """A API deve apontar para artefatos publicados no proprio repositorio.

    CDNs autorizados continuam validos apenas como redirects de _download().
    """
    if (type(url) is not str or type(tag) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]{0,79}", tag)):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname == "github.com"
                and parsed.port is None and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment
                and parsed.path == f"/{REPOSITORY}/releases/download/{tag}/{filename}")
    except ValueError:
        return False


def _asset_digest(asset):
    """Retorna o SHA-256 imutável informado pelo GitHub, ou ``None``."""
    if not isinstance(asset, dict) or type(asset.get("digest")) is not str:
        return None
    match = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", asset["digest"].strip())
    return match.group(1).lower() if match else None


def _read_limited(response, limit):
    length = response.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > limit:
        raise ValueError("Resposta de atualização acima do limite permitido.")
    raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Resposta de atualização acima do limite permitido.")
    return raw


def _latest_release(timeout=15):
    request = urllib.request.Request(API_URL, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "AutoRIP-updater/0.8",
    })
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(_read_limited(response, MAX_JSON_BYTES))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    releases = data if isinstance(data, list) else [data]
    candidates = [release for release in map(_release_candidate, releases) if release]
    return max(candidates, key=lambda release: release["version"], default=None)


def _release_candidate(data):
    """Release estável com instalador e manifesto do próprio repositório, ou None."""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = data.get("tag_name")
    assets = data.get("assets")
    if not _safe_release_tag(tag) or not isinstance(assets, list):
        return None
    by_name = {asset.get("name"): asset for asset in assets if isinstance(asset, dict)}
    installer = by_name.get("AutoRIP_Setup.exe")
    manifest = by_name.get("SHA256SUMS.txt")
    if not isinstance(installer, dict) or not isinstance(manifest, dict):
        return None
    installer_url = installer.get("browser_download_url")
    manifest_url = manifest.get("browser_download_url")
    installer_digest = _asset_digest(installer)
    if not (installer_digest
            and _release_asset_url(installer_url, tag, "AutoRIP_Setup.exe")
            and _release_asset_url(manifest_url, tag, "SHA256SUMS.txt")):
        return None
    return {"tag": tag, "version": _version(tag), "installer_url": installer_url,
            "manifest_url": manifest_url, "github_sha256": installer_digest,
            "published_at": data.get("published_at", "")}


def _download(url, path, limit, timeout=120):
    if not _allowed_download_url(url):
        raise ValueError("URL de atualização fora da allowlist do GitHub.")
    request = urllib.request.Request(url, headers={"User-Agent": "AutoRIP-updater/0.8"})
    opener = urllib.request.build_opener(_SafeReleaseRedirect())
    total = 0
    with opener.open(request, timeout=timeout) as response, open(path, "wb") as target:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError("Arquivo de atualização acima do limite permitido.")
            target.write(chunk)
        target.flush()
        os.fsync(target.fileno())
    if total <= 0:
        raise ValueError("Arquivo de atualização vazio.")
    return total


def _manifest_hash(raw, filename):
    for line in raw.decode("utf-8", "strict").splitlines():
        fields = line.strip().split()
        if len(fields) >= 2 and fields[-1].replace("\\", "/").rsplit("/", 1)[-1] == filename:
            digest = fields[0].lower()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
    return None


def _state_path(home):
    return os.path.join(home, "update_state.json")


def _write_state(home, value):
    os.makedirs(home, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".update.", suffix=".tmp", dir=home)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=False)
            target.flush(); os.fsync(target.fileno())
        os.replace(temporary, _state_path(home))
    except BaseException:
        try: os.close(fd)
        except OSError: pass
        try: os.remove(temporary)
        except OSError: pass
        raise


def _read_state(home):
    try:
        with open(_state_path(home), encoding="utf-8") as source:
            value = json.load(source)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _inside_updates(home, path):
    """O instalador guardado só vale (e só é apagado) dentro de <home>/updates."""
    folder = os.path.realpath(os.path.join(home, "updates"))
    return os.path.dirname(os.path.realpath(path)) == folder


def _remove_old_installers(home, keep=None):
    """Apaga instaladores de versões anteriores (dezenas de MB cada) deixados em <home>/updates."""
    folder = os.path.join(home, "updates")
    if os.path.islink(folder):
        return
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        path = os.path.join(folder, name)
        if (re.fullmatch(r"AutoRIP_Setup-v?\d+(?:\.\d+)*\.exe", name) and _inside_updates(home, path)
                and not os.path.islink(path) and os.path.isfile(path)
                and (keep is None or os.path.normcase(path) != os.path.normcase(keep))):
            try: os.remove(path)
            except OSError: pass


def pending_update(home, current_version):
    """Atualização já baixada e conferida, mais nova que a versão atual, ou None.

    Se a versão pendente já está instalada (ou é mais velha), o instalador
    guardado é apagado e o estado esquecido.
    """
    state = _read_state(home)
    path, tag, digest = state.get("pending"), state.get("version"), state.get("sha256")
    if not (isinstance(path, str) and isinstance(digest, str) and _safe_release_tag(tag)) or not _inside_updates(home, path):
        return None
    if _version(tag) <= _version(current_version):
        _remove_old_installers(home)
        for key in ("pending", "version", "sha256"):
            state.pop(key, None)
        try: _write_state(home, state)
        except OSError: pass
        return None
    if _verified_staged_path(state, home) is None:
        return None
    return {"pending": path, "version": tag, "sha256": digest, "notes_url": RELEASE_PAGE.format(tag=tag)}


def stage_latest(home, current_version, *, offline=False, force=False, log=lambda _message: None):
    """Baixa e prepara o instalador; retorna estado ou None. Nunca executa sozinho."""
    if offline or not getattr(__import__("sys"), "frozen", False):
        return None
    state_file = _state_path(home)
    staged = pending_update(home, current_version)
    if not force:
        if staged:
            return staged
        try:
            with open(state_file, encoding="utf-8") as source:
                previous = json.load(source)
            if isinstance(previous, dict) and "checked_at" in previous:
                # Um instalador pendente válido já voltou acima (staged). Pendente
                # inválido não vale como cache: permite procurar de novo agora.
                if not previous.get("pending"):
                    age = time.time() - float(previous["checked_at"])
                    if 0 <= age < CHECK_INTERVAL_SECONDS:
                        return None
        except (OSError, ValueError, TypeError, OverflowError):
            pass
    checked = {"checked_at": time.time(), "current": str(current_version)}
    manifest_path = installer_path = None
    try:
        release = _latest_release()
        if not release:
            _write_state(home, checked)
            return None
        if not _safe_release_tag(release.get("tag")):
            raise ValueError("Tag de atualização inválida ou insegura.")
        if release["version"] <= _version(current_version):
            _write_state(home, checked)
            return None
        if staged and _version(staged["version"]) == release["version"]:
            # A mesma versão já está baixada e conferida: não baixa de novo.
            checked.update({"pending": staged["pending"], "version": staged["version"], "sha256": staged["sha256"]})
            _write_state(home, checked)
            return staged
        update_dir = os.path.join(home, "updates")
        os.makedirs(update_dir, mode=0o700, exist_ok=True)
        manifest_path = os.path.join(update_dir, ".SHA256SUMS.txt.part")
        installer_path = os.path.join(update_dir, ".AutoRIP_Setup.exe.part")
        _download(release["manifest_url"], manifest_path, MAX_JSON_BYTES)
        expected = _manifest_hash(open(manifest_path, "rb").read(), "AutoRIP_Setup.exe")
        if not expected:
            raise ValueError("Manifesto da release não contém hash do instalador.")
        _download(release["installer_url"], installer_path, MAX_INSTALLER_BYTES)
        digest = hashlib.sha256()
        with open(installer_path, "rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        actual = digest.hexdigest()
        if actual != expected or actual != release.get("github_sha256"):
            raise ValueError("SHA-256 do instalador não confere com o manifesto ou o digest do GitHub.")
        final_path = os.path.join(update_dir, f"AutoRIP_Setup-{release['tag']}.exe")
        os.replace(installer_path, final_path)
        try: os.remove(manifest_path)
        except OSError: pass
        checked.update({"pending": final_path, "version": release["tag"], "sha256": actual})
        _write_state(home, checked)
        _remove_old_installers(home, keep=final_path)
        log(f"Atualização AutoRIP {release['tag']} baixada e conferida; o painel pede para instalar.")
        return dict(checked, notes_url=RELEASE_PAGE.format(tag=release["tag"]))
    except Exception as exc:
        for path in (manifest_path, installer_path):
            try:
                if path:
                    os.remove(path)
            except OSError: pass
        checked["error"] = type(exc).__name__
        if staged:
            # Falha de rede não apaga a atualização já baixada.
            checked.update({"pending": staged["pending"], "version": staged["version"], "sha256": staged["sha256"]})
        try: _write_state(home, checked)
        except OSError: pass
        log(f"Procura de atualização indisponível ({type(exc).__name__}).")
        return staged


def install_staged(state, home, *, log=lambda _message: None):
    """Inicia o instalador já verificado; o processo atual deve encerrar depois."""
    verified = _verified_staged_path(state, home)
    if verified is None:
        # Arquivo alterado depois de conferido: apaga (só dentro de updates) para a próxima procura baixar de novo.
        path = state.get("pending") if isinstance(state, dict) else None
        if isinstance(path, str) and _inside_updates(home, path) and os.path.isfile(path):
            try: os.remove(path)
            except OSError: pass
            log("Atualização pendente descartada: SHA-256 não confere.")
        return False
    path = verified
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([path, "/VERYSILENT", "/NORESTART", "/RELAUNCH=1"], close_fds=True,
                     creationflags=flags, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def _verified_staged_path(state, home):
    """Retorna o instalador pendente apenas se caminho, tipo e hash conferirem."""
    if not isinstance(state, dict):
        return None
    path = state.get("pending")
    expected = state.get("sha256")
    version = state.get("version")
    if (not isinstance(path, str) or not _safe_release_tag(version)
            or os.path.basename(path) != f"AutoRIP_Setup-{version}.exe"
            or os.path.basename(os.path.dirname(path)) != "updates"
            or not isinstance(expected, str)
            or re.fullmatch(r"[0-9a-fA-F]{64}", expected) is None):
        return None
    # O nome e o diretório-pai são insuficientes: um estado alterado poderia
    # apontar para qualquer outro diretório chamado ``updates``. Aceite apenas
    # o filho direto de <home>/updates desta instalação.
    try:
        home_dir = os.path.realpath(home)
        expected_dir = os.path.realpath(os.path.join(home_dir, "updates"))
        actual_dir = os.path.realpath(os.path.dirname(path))
        if (os.path.commonpath((home_dir, expected_dir)) != home_dir
                or os.path.normcase(actual_dir) != os.path.normcase(expected_dir)):
            return None
    except (OSError, TypeError, ValueError):
        return None
    try:
        file_info = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    if not stat.S_ISREG(file_info.st_mode):
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        return None
    return path
