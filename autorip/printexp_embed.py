"""PrintExp dentro da janela do AutoRIP (Windows).

A janela principal do PrintExp é encaixada sobre a área da aba "PrintExp" do
painel: perde a barra de título, acompanha a posição e o tamanho do AutoRIP,
some quando o AutoRIP é minimizado ou a aba é fechada, e volta ao normal
(título, bordas e posição originais) ao sair da aba ou fechar o AutoRIP.

Ela NÃO vira janela-filha do AutoRIP (SetParent): se o AutoRIP fechasse ou
travasse, o Windows destruiria a janela do PrintExp junto e uma impressão em
andamento poderia parar. Encaixada por cima, ela continua sendo do PrintExp;
no pior caso fica sem a barra de título até o AutoRIP abrir de novo, que a
restaura pelo arquivo ``printexp_overlay.json``.

O PrintExp é aberto pelo atalho ou executável que já existe no computador
(configuração ``printexp_exe`` ou um atalho "PrintExp" da Área de Trabalho ou
do menu Iniciar), com os parâmetros salvos dele (Project.ini e afins na pasta
do PrintExp). O AutoRIP nunca fecha o PrintExp.

O Windows só deixa um programa mover a janela de outro com o mesmo nível de
privilégio (UIPI): se o PrintExp roda como administrador, o AutoRIP também
precisa rodar.
"""
from __future__ import annotations

import json
import os
import threading
import time

WINDOW_NAMES = ("printexp",)
GWL_STYLE = -16
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
FRAME_STYLES = WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
SWP_FRAMECHANGED, SWP_SHOWWINDOW, SWP_NOOWNERZORDER = 0x20, 0x40, 0x200
HWND_TOP = 0
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
DWMWA_CLOAKED = 14
# Menor janela aceita como "a janela do PrintExp". Programas em Delphi têm uma
# janela de aplicação visível de tamanho zero, dona da janela principal real.
MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT = 200, 150
SW_HIDE, SW_SHOWNOACTIVATE, SW_SHOW, SW_SHOWMINNOACTIVE, SW_RESTORE = 0, 4, 5, 7, 9
ERROR_ACCESS_DENIED = 5
MARKER_FILE = "printexp_overlay.json"
ADMIN_MESSAGE = ("O Windows bloqueou o acesso à janela do PrintExp: ele está aberto como "
                 "administrador. Feche o AutoRIP e abra-o com \"Executar como administrador\" "
                 "(o PrintExp continua aberto).")


class EmbedError(RuntimeError):
    """Mensagem para o painel: o encaixe não foi possível."""


class Win32:
    """Chamadas Win32 usadas aqui (ctypes); os testes trocam por uma versão falsa."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes, self.wintypes = ctypes, wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32, self.kernel32 = user32, kernel32
        LONG_PTR = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = LONG_PTR
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
        user32.SetWindowLongPtrW.restype = LONG_PTR
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
        user32.GetWindow.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        try:
            self.dwmapi = ctypes.WinDLL("dwmapi")
            self.dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                                          ctypes.c_void_p, wintypes.DWORD]
        except OSError:
            self.dwmapi = None
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                         ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def windows(self):
        """Janelas de nível superior: lista de (hwnd, pid, visível, dono ou 0)."""
        ctypes, wintypes = self.ctypes, self.wintypes
        found = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def collect(hwnd, _):
            pid = wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            found.append((hwnd, pid.value, bool(self.user32.IsWindowVisible(hwnd)),
                          self.user32.GetWindow(hwnd, 4) or 0))        # GW_OWNER
            return True

        self.user32.EnumWindows(callback_type(collect), 0)
        return found

    def process_name(self, pid):
        ctypes, wintypes = self.ctypes, self.wintypes
        handle = self.kernel32.OpenProcess(0x1000, False, pid)     # QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not self.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return buffer.value
        finally:
            self.kernel32.CloseHandle(handle)

    def get_style(self, hwnd):
        return int(self.user32.GetWindowLongPtrW(hwnd, GWL_STYLE)) & 0xFFFFFFFF

    def ex_style(self, hwnd):
        return int(self.user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF

    def is_visible(self, hwnd):
        return bool(self.user32.IsWindowVisible(hwnd))

    def is_cloaked(self, hwnd):
        if self.dwmapi is None:
            return False
        value = self.wintypes.DWORD(0)
        result = self.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, self.ctypes.byref(value),
                                                   self.ctypes.sizeof(value))
        return result == 0 and value.value != 0

    def title(self, hwnd):
        buffer = self.ctypes.create_unicode_buffer(256)
        self.user32.GetWindowTextW(hwnd, buffer, 256)
        return buffer.value

    def class_name(self, hwnd):
        buffer = self.ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, buffer, 256)
        return buffer.value

    def is_elevated(self):
        try:
            return bool(self.ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return None

    def set_style(self, hwnd, style):
        self.ctypes.set_last_error(0)
        self.user32.SetWindowLongPtrW(hwnd, GWL_STYLE, style if style < 0x80000000 else style - 0x100000000)
        error = self.ctypes.get_last_error()
        if error:
            raise OSError(error, "SetWindowLongPtrW")

    def window_rect(self, hwnd):
        rect = self.wintypes.RECT()
        self.user32.GetWindowRect(hwnd, self.ctypes.byref(rect))
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top

    def client_origin_size(self, hwnd):
        rect = self.wintypes.RECT()
        self.user32.GetClientRect(hwnd, self.ctypes.byref(rect))
        point = self.wintypes.POINT(0, 0)
        self.user32.ClientToScreen(hwnd, self.ctypes.byref(point))
        return point.x, point.y, rect.right - rect.left, rect.bottom - rect.top

    def set_pos(self, hwnd, after, x, y, width, height, flags):
        if not self.user32.SetWindowPos(hwnd, after, x, y, width, height, flags):
            raise OSError(self.ctypes.get_last_error(), "SetWindowPos")

    def show(self, hwnd, command):
        self.user32.ShowWindow(hwnd, command)

    def is_window(self, hwnd):
        return bool(self.user32.IsWindow(hwnd))

    def is_minimized(self, hwnd):
        return bool(self.user32.IsIconic(hwnd))

    def foreground(self):
        return self.user32.GetForegroundWindow()


def default_win32():
    return Win32() if os.name == "nt" else None


def _is_printexp(path):
    name = (path or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return any(name.startswith(prefix) for prefix in WINDOW_NAMES) and not name.startswith("printexpagent")


def launcher_candidates(configured="", environ=None):
    """Atalhos e executáveis do PrintExp já existentes no computador, em ordem.

    1. ``printexp_exe`` configurado (.exe ou atalho .lnk);
    2. atalhos "PrintExp*" da Área de Trabalho e do menu Iniciar (do usuário e
       públicos): mantêm a pasta de trabalho e os argumentos salvos.
    """
    environ = os.environ if environ is None else environ
    found = []
    if configured and os.path.isfile(configured):
        found.append(configured)
    roots = []
    for variable, parts in (("USERPROFILE", ("Desktop",)), ("PUBLIC", ("Desktop",)),
                            ("APPDATA", ("Microsoft", "Windows", "Start Menu", "Programs")),
                            ("PROGRAMDATA", ("Microsoft", "Windows", "Start Menu", "Programs"))):
        base = environ.get(variable)
        if base:
            roots.append(os.path.join(base, *parts))
    for root in roots:
        for folder, _dirs, files in sorted(os.walk(root))[:200]:
            for name in sorted(files):
                if name.lower().endswith(".lnk") and _is_printexp(name):
                    path = os.path.join(folder, name)
                    if path not in found:
                        found.append(path)
    return found


class PrintExpOverlay:
    """Encaixa a janela do PrintExp sobre uma área da janela do AutoRIP."""

    POLL_SECONDS = 0.05
    RESTORE_SECONDS = 0.4

    def __init__(self, win32=None, home=None, settings=None, start_file=None):
        self.win32 = default_win32() if win32 is None else win32
        self.home = home
        self.settings = settings
        self.start_file = start_file or getattr(os, "startfile", None)
        self.lock = threading.RLock()
        self.host = None
        self.target = None
        self.original = None            # (estilo, retângulo) antes do encaixe
        self.area = None                # (x, y, largura, altura) em pixels do cliente do host
        self.hidden = False
        self.front = True               # aba PrintExp aberta (False: atrás do AutoRIP)
        self._thread = None
        self._stop = threading.Event()
        self.restore_leftover()

    # ---------- procura e abertura ----------
    def supported(self):
        return self.win32 is not None

    def _app_window_area(self, hwnd, owner):
        """Área da janela se ela é uma janela principal de programa; senão None.

        Fica de fora: janela invisível, encoberta (cloaked), de ferramenta,
        pequena demais (a janela de aplicação de tamanho zero do Delphi) e
        diálogo (dono visível de tamanho normal). Uma janela cujo dono é
        invisível ou de tamanho zero (Delphi, VB) conta como principal.
        Minimizada conta com área mínima: qualquer janela normal ganha dela.
        """
        win32 = self.win32
        if not win32.is_visible(hwnd) or win32.is_cloaked(hwnd) or win32.ex_style(hwnd) & WS_EX_TOOLWINDOW:
            return None
        if owner and win32.is_window(owner):
            if win32.is_minimized(owner):
                return None                     # diálogo de uma janela minimizada
            if win32.is_visible(owner):
                _ox, _oy, owner_width, owner_height = win32.window_rect(owner)
                if owner_width >= MIN_WINDOW_WIDTH and owner_height >= MIN_WINDOW_HEIGHT:
                    return None                 # diálogo de uma janela normal
        if win32.is_minimized(hwnd):
            return 1
        _x, _y, width, height = win32.window_rect(hwnd)
        if width < MIN_WINDOW_WIDTH or height < MIN_WINDOW_HEIGHT:
            return None
        return width * height

    def _largest_window(self, accept_pid):
        best, best_area = None, 0
        names = {}
        for hwnd, pid, visible, owner in self.win32.windows():
            if not visible:
                continue
            if pid not in names:
                names[pid] = accept_pid(pid)
            if not names[pid]:
                continue
            area = self._app_window_area(hwnd, owner)
            if area is not None and area > best_area:
                best, best_area = hwnd, area
        return best

    def find_window(self):
        """Janela principal do PrintExp (a maior janela de programa de um processo PrintExp)."""
        if self.win32 is None:
            return None
        return self._largest_window(lambda pid: _is_printexp(self.win32.process_name(pid)))

    def launch(self):
        """Abre o PrintExp pelo atalho/executável existente. Devolve o caminho usado."""
        if self.find_window() is not None:
            return None
        settings = self.settings() if callable(self.settings) else self.settings
        configured = getattr(settings, "printexp_exe", "") if settings is not None else ""
        candidates = launcher_candidates(configured)
        if not candidates:
            raise EmbedError("Não encontrei o PrintExp. Em Configurações › Conexão PrintExp, informe o "
                             "atalho ou o PrintExp.exe que você já usa.")
        if self.start_file is None:
            raise EmbedError("Abrir programas só funciona no Windows.")
        path = candidates[0]
        try:
            # ShellExecute: respeita o atalho (pasta e argumentos salvos) e o
            # pedido de administrador do PrintExp (o Windows pergunta).
            self.start_file(path)
        except OSError as exc:
            raise EmbedError(f"Não foi possível abrir o PrintExp ({path}): {exc}") from exc
        return path

    def find_own_window(self, pid=None):
        """Janela principal do AutoRIP (a maior janela de programa deste processo)."""
        if self.win32 is None:
            return None
        pid = os.getpid() if pid is None else pid
        return self._largest_window(lambda owner_pid: owner_pid == pid)

    def diagnose(self):
        """Texto com as janelas dos processos PrintExp, para o operador enviar ao suporte."""
        win32 = self.win32
        if win32 is None:
            return "Diagnóstico só no Windows."
        lines = [f"AutoRIP como administrador: {win32.is_elevated()}"]
        chosen = self.find_window()
        with self.lock:
            lines.append(f"Encaixada agora: {self.target}  área: {self.area}")
        names = {}
        for hwnd, pid, visible, owner in win32.windows():
            if pid not in names:
                names[pid] = win32.process_name(pid)
            if not _is_printexp(names[pid]):
                continue
            try:
                x, y, width, height = win32.window_rect(hwnd)
                details = (f"{'>>' if hwnd == chosen else '  '} hwnd={hwnd} pid={pid} "
                           f"exe={names[pid].replace(chr(92), '/').rsplit('/', 1)[-1]} "
                           f"classe={win32.class_name(hwnd)!r} título={win32.title(hwnd)!r} "
                           f"visível={visible} dono={owner} min={win32.is_minimized(hwnd)} "
                           f"cloaked={win32.is_cloaked(hwnd)} ex=0x{win32.ex_style(hwnd):08X} "
                           f"estilo=0x{win32.get_style(hwnd):08X} ret=({x},{y},{width}x{height})")
            except Exception as exc:  # noqa: BLE001 - diagnóstico não pode falhar
                details = f"   hwnd={hwnd} erro={exc!r}"
            lines.append(details)
        if len(lines) == 2:
            lines.append("Nenhuma janela de processo PrintExp encontrada.")
        return "\n".join(lines)

    # ---------- encaixe ----------
    def status(self):
        with self.lock:
            embedded = self.target is not None and self.win32 is not None and self.win32.is_window(self.target)
            # O operador trouxe o PrintExp para a frente (barra de tarefas, Alt+Tab)
            # com a aba do AutoRIP aberta: o painel troca para a aba PrintExp.
            wants_front = bool(embedded and not self.front and self.win32.foreground() == self.target)
            return dict(supported=self.supported(), embedded=bool(embedded), front=bool(embedded and self.front),
                        wants_front=wants_front,
                        running=self.find_window() is not None if not embedded else True)

    def send_back(self):
        """Aba AutoRIP: o PrintExp continua encaixado, logo atrás da janela do AutoRIP."""
        with self.lock:
            self.front = False
            if self.target is not None and self.win32 is not None and self.win32.is_window(self.target):
                self._place()

    def show(self, host, area, front=True):
        """Encaixa (ou reposiciona) o PrintExp sobre ``area`` da janela ``host``.

        ``front`` False: encaixa atrás do AutoRIP (aba AutoRIP aberta).
        """
        if self.win32 is None:
            raise EmbedError("O PrintExp dentro do AutoRIP só funciona no Windows, com a janela do AutoRIP.")
        x, y, width, height = (int(round(value)) for value in area)
        if width < 50 or height < 50:
            raise EmbedError("Área pequena demais para o PrintExp.")
        with self.lock:
            if self.target is not None and not self.win32.is_window(self.target):
                self._forget()
            if self.target is None:
                target = self.find_window()
                if target is None:
                    raise EmbedError("O PrintExp não está aberto.")
                if self.win32.is_minimized(target):
                    # Restaure antes de escolher: no Delphi, a janela minimizada é a
                    # da aplicação; a principal só reaparece depois de restaurar.
                    self.win32.show(target, SW_RESTORE)
                    time.sleep(self.RESTORE_SECONDS)
                    target = self.find_window()
                    if target is None or self.win32.is_minimized(target):
                        raise EmbedError("O PrintExp está minimizado. Restaure a janela dele e tente de novo.")
                style = self.win32.get_style(target)
                rect = self.win32.window_rect(target)
                try:
                    self.win32.set_style(target, style & ~FRAME_STYLES)
                except OSError as exc:
                    raise EmbedError(ADMIN_MESSAGE if exc.args and exc.args[0] == ERROR_ACCESS_DENIED
                                     else f"Não foi possível encaixar o PrintExp: {exc}") from exc
                self.host, self.target, self.original = host, target, (style, rect)
                self._write_marker()
            self.host = host
            self.area = (x, y, width, height)
            self.hidden = False
            self.front = bool(front)
            self._place(activate=self.front)
            if not self._placed_ok():
                self.release()
                raise EmbedError("A janela do PrintExp não apareceu na aba (o Windows não deixou "
                                 "mover ou mostrar). Clique em “Diagnóstico” e envie o texto ao suporte.")
            if self._thread is None or not self._thread.is_alive() or self._stop.is_set():
                # Cada thread tem o próprio sinal de parada: uma thread antiga que
                # ainda está saindo (release logo antes) não leva a nova junto.
                self._stop = threading.Event()
                self._thread = threading.Thread(target=self._follow, args=(self._stop,),
                                                name="autorip-printexp", daemon=True)
                self._thread.start()

    def _placed_ok(self):
        """A janela encaixada está visível e cobre a maior parte da área."""
        target, area = self.target, self.area
        if target is None or area is None or not self.win32.is_window(target):
            return False
        if self.win32.is_minimized(self.host):
            return True
        _x, _y, width, height = self.win32.window_rect(target)
        return (self.win32.is_visible(target) and width * 2 >= area[2] and height * 2 >= area[3])

    def release(self):
        """Devolve o PrintExp ao normal (título, bordas, posição original)."""
        self._stop.set()
        with self.lock:
            target, original = self.target, self.original
            self._forget()
            if target is None or self.win32 is None or not self.win32.is_window(target):
                self._remove_marker()
                return
            style, (x, y, width, height) = original
            try:
                self.win32.set_style(target, style)
                self.win32.set_pos(target, 0, x, y, width, height,
                                   SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
                self.win32.show(target, SW_SHOW)
            except OSError:
                pass
            self._remove_marker()

    close = release

    def _forget(self):
        self.host = self.target = self.original = self.area = None
        self.hidden = False
        self.front = True

    def _place(self, activate=False):
        """Com o lock: posiciona o PrintExp sobre a área, logo acima do AutoRIP."""
        host, target, area = self.host, self.target, self.area
        if host is None or target is None or area is None:
            return
        if not self.win32.is_window(host) or self.win32.is_minimized(host):
            if not self.hidden:
                # Minimizado (não escondido): mesmo se o AutoRIP cair agora, o
                # PrintExp continua na barra de tarefas.
                self.win32.show(target, SW_SHOWMINNOACTIVE)
                self.hidden = True
            return
        if self.hidden:
            self.win32.show(target, SW_SHOWNOACTIVATE)
        cx, cy, _cw, _ch = self.win32.client_origin_size(host)
        x, y, width, height = area
        flags = SWP_NOOWNERZORDER | SWP_SHOWWINDOW | SWP_FRAMECHANGED | (0 if activate else SWP_NOACTIVATE)
        if self.win32.foreground() == host and self.front:
            # AutoRIP em primeiro plano: suba o PrintExp para o topo (logo acima
            # do AutoRIP), sem ativá-lo. Baixar o AutoRIP até o PrintExp o
            # deixaria atrás de outros programas.
            after = HWND_TOP
        elif self.win32.foreground() == host:
            # Aba AutoRIP: o PrintExp fica encaixado logo abaixo do AutoRIP,
            # escondido por ele, sem minimizar (troca de aba instantânea).
            after = host
        else:
            flags |= SWP_NOZORDER
            after = 0
        try:
            self.win32.set_pos(target, after, cx + x, cy + y, width, height, flags)
        except OSError:
            pass
        self.hidden = False

    def _follow(self, stop):
        last = None
        while not stop.wait(self.POLL_SECONDS):
            with self.lock:
                if stop.is_set() or self.target is None:
                    return
                if not self.win32.is_window(self.target):
                    self._forget()
                    self._remove_marker()
                    return
                state = (self.win32.client_origin_size(self.host) if self.win32.is_window(self.host) else None,
                         self.win32.is_minimized(self.host) if self.host else True,
                         self.win32.foreground(), self.area, self.front)
                if state != last:
                    self._place()
                    last = state

    # ---------- recuperação depois de uma queda ----------
    def _marker_path(self):
        return os.path.join(self.home, MARKER_FILE) if self.home else None

    def _write_marker(self):
        path = self._marker_path()
        if not path:
            return
        style, rect = self.original
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(dict(hwnd=int(self.target), style=int(style), rect=list(rect), time=time.time()), handle)
        except OSError:
            pass

    def _remove_marker(self):
        path = self._marker_path()
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def _belongs_to_printexp(self, hwnd):
        """A janela ainda é de um processo PrintExp (o identificador pode ter sido reutilizado)."""
        for handle, pid, _visible, _owner in self.win32.windows():
            if handle == hwnd:
                return _is_printexp(self.win32.process_name(pid))
        return False

    def restore_leftover(self):
        """O AutoRIP caiu com o PrintExp encaixado: devolva título e posição."""
        path = self._marker_path()
        if not path or self.win32 is None or not os.path.exists(path):
            return False
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            hwnd, style, rect = int(data["hwnd"]), int(data["style"]), [int(v) for v in data["rect"]]
        except (OSError, ValueError, KeyError, TypeError):
            self._remove_marker()
            return False
        restored = False
        if self.win32.is_window(hwnd) and self._belongs_to_printexp(hwnd):
            try:
                self.win32.set_style(hwnd, style)
                self.win32.set_pos(hwnd, 0, *rect, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
                self.win32.show(hwnd, SW_SHOW)
                restored = True
            except OSError:
                pass
        self._remove_marker()
        return restored


def area_in_pixels(rect, inner_width, client_width):
    """Retângulo CSS da aba (x, y, largura, altura) em pixels do cliente do host.

    A escala vem da própria janela (largura do cliente / largura CSS da página),
    o que cobre o zoom do painel e o DPI do monitor sem depender de como o
    processo declarou o DPI.
    """
    if not inner_width or inner_width <= 0 or client_width <= 0:
        raise EmbedError("Tamanho da janela indisponível.")
    scale = client_width / float(inner_width)
    return tuple(float(value) * scale for value in rect)


class PanelApi:
    """Funções chamadas pelo painel (window.pywebview.api) na janela nativa.

    Nunca lançam exceção para o JavaScript: devolvem ``{"ok": False, "error": ...}``.
    """

    def __init__(self, overlay):
        self._overlay = overlay

    def _call(self, function):
        try:
            result = function()
        except EmbedError as exc:
            return dict(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - o painel mostra a mensagem
            return dict(ok=False, error=f"Erro inesperado: {exc!r}")
        return dict(ok=True, **(result or {}))

    def printexp_status(self):
        return self._call(self._overlay.status)

    def printexp_open(self):
        return self._call(lambda: dict(launched=self._overlay.launch()))

    def printexp_back(self):
        return self._call(self._overlay.send_back)

    def printexp_show(self, x, y, width, height, inner_width, front=True):
        def show():
            host = self._overlay.find_own_window()
            if host is None:
                raise EmbedError("Janela do AutoRIP não encontrada.")
            _cx, _cy, client_width, _ch = self._overlay.win32.client_origin_size(host)
            self._overlay.show(host, area_in_pixels((x, y, width, height), inner_width, client_width),
                               front=bool(front))
        return self._call(show)

    def printexp_hide(self):
        return self._call(self._overlay.release)

    def printexp_diagnose(self):
        return self._call(lambda: dict(text=self._overlay.diagnose()))
