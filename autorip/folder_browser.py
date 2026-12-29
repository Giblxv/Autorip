"""Navega pelas pastas deste computador para o operador escolher uma sem digitar o caminho."""
import os

MAX_FOLDERS = 1000


def _roots():
    if os.name != "nt":
        return ["/"]
    return [f"{letter}:\\" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(f"{letter}:\\")]


def shortcuts():
    home = os.path.expanduser("~")
    places = [("Área de Trabalho", "Desktop"), ("Documentos", "Documents"), ("Imagens", "Pictures"), ("Downloads", "Downloads")]
    found = [{"name": label, "path": os.path.join(home, name)} for label, name in places
             if os.path.isdir(os.path.join(home, name))]
    return found + [{"name": f"Disco {root}" if os.name == "nt" else root, "path": root} for root in _roots()]


def listing(path=""):
    """Pastas dentro de ``path``. Se ela não existe mais, abre a primeira de cima que existe."""
    wanted = os.path.abspath(os.path.expanduser(path)) if path else os.path.expanduser("~")
    current = wanted
    while not os.path.isdir(current):
        above = os.path.dirname(current)
        if above == current:
            current = os.path.expanduser("~")
            break
        current = above
    names = []
    try:
        with os.scandir(current) as entries:
            for entry in entries:
                try:
                    if entry.is_dir() and not entry.name.startswith((".", "$")):
                        names.append(entry.name)
                except OSError:
                    continue
    except OSError as exc:
        raise ValueError("O Windows não deixou abrir esta pasta. Escolha outra.") from exc
    names.sort(key=str.casefold)
    above = os.path.dirname(current)
    return {"path": current, "parent": above if above != current else "", "shortcuts": shortcuts(),
            "folders": [{"name": name, "path": os.path.join(current, name)} for name in names[:MAX_FOLDERS]],
            "more": max(0, len(names) - MAX_FOLDERS)}


def create(parent, name):
    """Cria ``name`` dentro de ``parent`` e devolve o caminho."""
    name = str(name).strip()
    if not name or name in (".", "..") or len(name) > 120 or any(char in '\\/:*?"<>|' or ord(char) < 32 for char in name):
        raise ValueError("Use um nome de pasta sem estes sinais: \\ / : * ? \" < > |")
    if not isinstance(parent, str) or not os.path.isdir(parent):
        raise ValueError("A pasta de cima não existe mais.")
    path = os.path.join(os.path.abspath(parent), name.rstrip(" ."))
    try:
        os.mkdir(path)
    except FileExistsError:
        if not os.path.isdir(path):
            raise ValueError("Já existe um arquivo com esse nome.") from None
    except OSError as exc:
        raise ValueError("O Windows não deixou criar a pasta aqui. Escolha outro lugar.") from exc
    return path
