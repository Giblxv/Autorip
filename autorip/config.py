"""Configuração validada do AutoRIP.

O arquivo pode conter tokens de integrações; ele é gravado atomicamente e com
permissões privadas quando o sistema operacional suporta chmod POSIX.
"""
import json
import math
import re
import os
import tempfile
from dataclasses import dataclass, asdict, field
from urllib.parse import urlsplit

from . import ink_curves
from .paths import patiently, sync_directory
from .net_safety import is_loopback_host

# Padrões antigos que mudaram, por versão. Uma configuração gravada antes da
# mudança e ainda no padrão antigo passa ao novo; valor escolhido pelo usuário
# é mantido. v2 (0.8.67): recuo do branco igual ao do FlexiPrint.
PREVIOUS_DEFAULTS = {2: {"white_choke_mm": 0.10}}

# A configuração é local e pode conter segredos, mas não deve permitir que um
# arquivo acidentalmente gigantesco consuma memória durante a inicialização.
# O limite é aplicado aos bytes armazenados, antes da decodificação JSON.
MAX_CONFIG_BYTES = 8 * 1024 * 1024

# Nível 2-bit do PRT para cada tamanho de gota do branco (None = meio-tom padrão).
WHITE_DROP_LEVELS = {"large": None, "medium": 2, "small": 1}

# Tipos de impressão. "dtf": filme para tecido (branco atrás da cor, espelhado).
# "dtf_uv": adesivo UV (filme A + B): branco, cor e verniz por cima; o verniz
# é uma cópia da camada de branco gravada no canal ``varnish_plane``.
PRINT_MODES = ("dtf", "dtf_uv")
# Cor do índice (nome, medidas e conta) -> canais que recebem a gota cheia.
LABEL_COLORS = {"K": "K", "C": "C", "M": "M", "Y": "Y",
                "R": "MY", "G": "CY", "B": "CM"}


def _reject_duplicate_keys(pairs):
    """Evita que a última ocorrência de uma chave JSON esconda as anteriores."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Configuração inválida: chave JSON duplicada: {key}")
        result[key] = value
    return result


def _reject_non_finite(value):
    """JSON estrito não aceita NaN/Infinity, que não fazem parte do padrão."""
    raise ValueError(f"Configuração inválida: constante JSON não finita: {value}")


@dataclass
class Settings:
    icc_path: str = ""                 # perfil ICC CMYK
    intent: int = 1                    # 0 perceptual, 1 relativo, 2 saturacao, 3 absoluto
    black_point_comp: bool = True
    # Sem perfil ICC: usa tinta preta nos tons escuros em vez de C+M+Y (o perfil, quando há, já decide isso).
    generic_black: bool = False
    channel_order: list = field(default_factory=lambda: ["K", "C", "M", "Y"])
    dpi_x: int = 720
    dpi_y: int = 2400
    mirror: bool = True
    # Modo rápido experimental: ICC na resolução da arte (antes da reamostragem)
    # e tiras mais altas. PRT ligeiramente diferente; exige prova de impressão.
    experimental_fast_rip: bool = False
    # Gira a arte 90° quando ela é mais alta que larga (e a altura cabe na
    # largura máxima de impressão), ou quando só cabe deitada: usa a maior
    # largura da folha e gasta menos filme.
    auto_rotate: bool = True
    max_print_width_cm: float = 58.0
    margin_top_in: float = 0.5
    margin_bottom_in: float = 0.5
    ink_limit: dict = field(default_factory=lambda: {"C": 100, "M": 100, "Y": 100, "K": 100})
    # Linearização de tinta por canal (autorip/ink_curves.py): "flexiprint"
    # reproduz o volume de tinta do FlexiPrint; "linear" = saída ICC direta.
    ink_curve: str = "flexiprint"
    # Tela de meio-tom deslocada por tinta (evita ponto sobre ponto e granulação).
    # False = mesma tela em C, M, Y e K, como até a v0.8.65.
    channel_screens: bool = True
    # Bordas e transparência como até a v0.8.66 (branco 0,5·alfa/0,9 e curva de
    # tinta antes do alfa). False = como o FlexiPrint: branco proporcional ao
    # alfa e alfa antes da curva.
    legacy_edges: bool = False
    # Versão dos padrões gravada no autorip.json; ver PREVIOUS_DEFAULTS.
    defaults_version: int = 2
    # Branco automatico
    white_enabled: bool = True
    white_alpha_threshold: float = 0.02
    white_choke_mm: float = 0.30   # medido no PRT do FlexiPrint (4 pontos x 11 linhas)
    small_drop_ratio: float = 0.40
    white_density: float = 1.0
    # Tamanho da gota do branco: "large" = gotas grandes (padrão; abaixo de 100%
    # de densidade mistura pequenas e grandes), "medium" = toda gota do branco
    # no nível 2 do PRT, "small" = toda gota do branco no nível 1.
    white_drop_size: str = "large"
    white_fill_holes_mm: float = 0.30
    white_planes: list = field(default_factory=lambda: [4])
    # Tipo de impressão (ver PRINT_MODES). No DTF UV, o verniz recebe a mesma
    # camada do branco (mesmo recuo, furos fechados, densidade e gota) no plano
    # ``varnish_plane`` do PRT.
    print_mode: str = "dtf"
    varnish_plane: int = 5
    offline_mode: bool = True
    printexp_host: str = ""
    printexp_port: int = 9100
    # Experimental: botão "Enviar ao PrintExp" nos trabalhos prontos, que manda o
    # PRT para printexp_host:printexp_port por TCP (protocolo do PrintExp não é
    # público; veja docs/PRINTEXP-TCP.md). Desligado por padrão.
    printexp_tcp_send: bool = False
    # Volume de cada gota (picolitros) para estimar tinta: níveis 1, 2 e 3 do
    # PRT (pequena, média, grande). Zero: mostra só gotas e cobertura.
    ink_drop_small_pl: float = 0.0
    ink_drop_medium_pl: float = 0.0
    ink_drop_large_pl: float = 0.0
    # Preços para o custo estimado do 💧 (0 = não mostrar custo).
    ink_price_per_liter: float = 0.0
    film_price_per_m2: float = 0.0
    # Quanto a loja cobra pelo metro de rolo (0 = não mostrar o valor a cobrar).
    sale_price_per_m: float = 0.0
    sale_minimum: float = 0.0
    # Metros de rolo por hora que a impressora faz (0 = não estimar o tempo da fila de impressão).
    print_speed_m_h: float = 0.0
    # Atalho (.lnk) ou PrintExp.exe já existente, aberto pela aba "PrintExp" com
    # os parâmetros salvos dele. Vazio: procura um atalho "PrintExp" na Área de
    # Trabalho e no menu Iniciar.
    printexp_exe: str = ""
    mobile_enabled: bool = False
    mobile_host: str = ""
    # Marca e aparencia
    brand_name: str = "AutoRIP"
    brand_logo: str = ""
    watermark_path: str = ""
    watermark_opacity: float = 0.25
    label_enabled: bool = True
    label_color: str = "K"     # cor do índice nas margens (ver LABEL_COLORS)
    # Integracoes
    backup_folder: str = ""             # cópia de segurança semanal; vazio = desligada
    webhook_url: str = ""
    trello_key: str = ""
    trello_token: str = ""
    trello_base: str = "https://api.trello.com/1"
    trello_in_list: str = ""
    trello_out_list: str = ""
    notion_token: str = ""
    notion_db: str = ""
    notion_base: str = "https://api.notion.com/v1"
    jira_url: str = ""
    jira_email: str = ""
    jira_token: str = ""
    jira_project: str = ""
    # Agente opcional: apenas sugere
    anthropic_key: str = ""
    anthropic_model: str = "claude-sonnet-4-6"
    anthropic_base: str = "https://api.anthropic.com"
    ai_accounts: list = field(default_factory=list)
    # Pastas
    hot_folder: str = "hot_folder"
    output_folder: str = "saida"
    printed_folder: str = "impressos"
    # Apaga PRTs impressos (e o .meta.json) com mais de N dias; 0 = nunca apagar.
    printed_retention_days: int = 0
    done_folder: str = "feito"
    error_folder: str = "erro"
    # PRT em produção (.part). Vazio: a própria pasta de saída. Em outro disco
    # (ex.: SSD rápido), o PRT pronto é copiado e publicado sem sobrescrita.
    temp_folder: str = ""
    auto_mode: bool = True
    # Segura cada trabalho novo como pausado até o operador liberar (ativação
    # manual, como a caixa Active do neoStampa). Desligado: processa ao chegar.
    hold_new_jobs: bool = False
    # Som no painel quando a fila termina ou uma arte dá erro.
    sound_alerts: bool = False
    # Com hold_new_jobs: libera sozinho, uma vez por dia, os trabalhos segurados
    # neste horário ("HH:MM", hora local). Vazio: só pelo botão.
    hold_release_time: str = ""
    auto_update: bool = True
    poll_seconds: float = 2.0

    def canonicalize_folders(self, base=None):
        """Converte pastas em caminhos físicos, resolvendo symlinks antes de segmentos `..`."""
        for name in ("hot_folder", "output_folder", "printed_folder", "done_folder", "error_folder"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Configuração inválida: {name} não pode ficar vazio.")
            if base is not None and not os.path.isabs(value):
                value = os.path.join(base, value)
            setattr(self, name, os.path.realpath(value))
        if isinstance(self.temp_folder, str) and not self.temp_folder.strip():
            self.temp_folder = ""
        if isinstance(self.temp_folder, str) and self.temp_folder.strip():
            value = self.temp_folder
            if base is not None and not os.path.isabs(value):
                value = os.path.join(base, value)
            self.temp_folder = os.path.realpath(value)
        if isinstance(self.backup_folder, str):
            self.backup_folder = self.backup_folder.strip()
        return self

    def validate(self):
        """Valida todos os valores que influenciam tinta, geometria e recursos."""
        def number(name, minimum, maximum, integer=False):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"Configuração inválida: {name} precisa ser numérico.")
            if integer and not isinstance(value, int):
                raise ValueError(f"Configuração inválida: {name} precisa ser inteiro.")
            if value < minimum or value > maximum:
                raise ValueError(f"Configuração inválida: {name} precisa estar entre {minimum} e {maximum}.")

        for name in ("black_point_comp", "generic_black", "mirror", "white_enabled", "offline_mode", "label_enabled", "auto_mode", "auto_update", "mobile_enabled", "experimental_fast_rip", "channel_screens", "legacy_edges", "auto_rotate", "printexp_tcp_send", "hold_new_jobs", "sound_alerts"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"Configuração inválida: {name} precisa ser verdadeiro ou falso.")

        number("dpi_x", 72, 9600, integer=True)
        from .printexp_network import printer_endpoint
        if self.printexp_host:
            printer_endpoint(self.printexp_host, self.printexp_port)
        elif type(self.printexp_host) is not str:
            raise ValueError("O IPv4 PrintExp precisa ser texto.")
        if self.mobile_host:
            from .mobile_access import private_ipv4
            private_ipv4(self.mobile_host)
        elif self.mobile_enabled:
            raise ValueError("Escolha o IPv4 local antes de ativar o acesso do celular.")
        if type(self.printexp_port) is not int or not 1 <= self.printexp_port <= 65535:
            raise ValueError("A porta PrintExp precisa estar entre 1 e 65535.")
        number("dpi_y", 72, 9600, integer=True)
        number("intent", 0, 3, integer=True)
        number("max_print_width_cm", 1, 300)
        number("margin_top_in", 0, 10)
        number("margin_bottom_in", 0, 10)
        number("white_alpha_threshold", 0, 1)
        if (not isinstance(self.hold_release_time, str)
                or (self.hold_release_time and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", self.hold_release_time))):
            raise ValueError("Configuração inválida: hold_release_time precisa ser HH:MM (ex.: 22:30) ou vazio.")
        for name in ("ink_drop_small_pl", "ink_drop_medium_pl", "ink_drop_large_pl"):
            number(name, 0, 200)
        number("ink_price_per_liter", 0, 1_000_000)
        number("film_price_per_m2", 0, 1_000_000)
        number("sale_price_per_m", 0, 1_000_000)
        number("sale_minimum", 0, 1_000_000)
        number("print_speed_m_h", 0, 1000)
        number("printed_retention_days", 0, 3650, integer=True)
        number("white_choke_mm", 0, 2)
        number("small_drop_ratio", 0.05, 0.95)
        number("white_density", 0, 1)
        number("white_fill_holes_mm", 0, 2)
        number("watermark_opacity", 0, 1)
        number("poll_seconds", 0.25, 120)

        if (not isinstance(self.channel_order, list) or len(self.channel_order) != 4
                or any(type(channel) is not str for channel in self.channel_order)
                or set(self.channel_order) != {"K", "C", "M", "Y"}):
            raise ValueError("Configuração inválida: channel_order precisa ser uma permutacao de K, C, M e Y.")
        if not isinstance(self.white_planes, list) or any(type(p) is not int or p < 4 or p > 11 for p in self.white_planes) or len(set(self.white_planes)) != len(self.white_planes):
            raise ValueError("Configuração inválida: white_planes aceita canais únicos de 4 a 11.")
        if self.white_enabled and not self.white_planes:
            raise ValueError("Configuração inválida: selecione pelo menos um canal de branco ou desative o branco automático.")
        if not isinstance(self.label_color, str) or self.label_color not in LABEL_COLORS:
            raise ValueError("Configuração inválida: label_color precisa ser uma das cores do índice.")
        if not isinstance(self.print_mode, str) or self.print_mode not in PRINT_MODES:
            raise ValueError("Configuração inválida: print_mode precisa ser dtf ou dtf_uv.")
        if type(self.varnish_plane) is not int or not 4 <= self.varnish_plane <= 11:
            raise ValueError("Configuração inválida: varnish_plane aceita um canal de 4 a 11.")
        if self.print_mode == "dtf_uv":
            if not self.white_enabled:
                raise ValueError("Configuração inválida: o DTF UV copia a camada de branco para o verniz; ative o branco automático.")
            if self.varnish_plane in self.white_planes:
                raise ValueError("Configuração inválida: o canal do verniz precisa ser diferente dos canais de branco.")
        if type(self.defaults_version) is not int or self.defaults_version < 1:
            raise ValueError("Configuração inválida: defaults_version precisa ser inteiro positivo.")
        if not isinstance(self.white_drop_size, str) or self.white_drop_size not in WHITE_DROP_LEVELS:
            raise ValueError("Configuração inválida: white_drop_size precisa ser large, medium ou small.")
        if not isinstance(self.ink_curve, str) or self.ink_curve not in ink_curves.PRESETS:
            raise ValueError("Configuração inválida: ink_curve precisa ser " + " ou ".join(sorted(ink_curves.PRESETS)) + ".")
        if not isinstance(self.ink_limit, dict) or set(self.ink_limit) != {"K", "C", "M", "Y"}:
            raise ValueError("Configuração inválida: ink_limit precisa ter K, C, M e Y.")
        for channel, value in self.ink_limit.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or value > 100:
                raise ValueError(f"Configuração inválida: limite de tinta {channel} precisa estar entre 0 e 100%.")

        string_fields = (
            "icc_path", "backup_folder", "brand_name", "brand_logo", "watermark_path", "webhook_url",
            "trello_key", "trello_token", "trello_base", "trello_in_list", "trello_out_list",
            "notion_token", "notion_db", "notion_base", "jira_url", "jira_email", "jira_token",
            "jira_project", "anthropic_key", "anthropic_model", "anthropic_base", "mobile_host", "printexp_exe", "hot_folder",
            "output_folder", "printed_folder", "done_folder", "error_folder", "temp_folder"
        )
        for name in string_fields:
            value = getattr(self, name)
            if not isinstance(value, str) or "\x00" in value:
                raise ValueError(f"Configuração inválida: {name} precisa ser texto válido.")

        # Tokens são enviados em headers e parâmetros de autenticação; caracteres
        # de controle podem quebrar o protocolo ou alterar a interpretação remota.
        for name in ("trello_key", "trello_token", "notion_token", "jira_token", "anthropic_key"):
            if any(ord(char) < 32 or ord(char) == 127 for char in getattr(self, name)):
                raise ValueError(f"Configuração inválida: {name} não pode conter caracteres de controle.")

        folders = ("hot_folder", "output_folder", "printed_folder", "done_folder", "error_folder")
        canonical = {}
        for name in folders:
            value = getattr(self, name)
            if not value.strip():
                raise ValueError(f"Configuração inválida: {name} não pode ficar vazio.")
            canonical[name] = os.path.normcase(os.path.realpath(value))
        for index, left in enumerate(folders):
            for right in folders[index + 1:]:
                a, b = canonical[left], canonical[right]
                try:
                    common = os.path.commonpath((a, b))
                except ValueError:  # unidades/volumes diferentes no Windows
                    continue
                if common == a or common == b:
                    raise ValueError(f"Configuração inválida: as pastas {left} e {right} precisam ser distintas e não sobrepostas.")

        if not self.temp_folder.strip():
            self.temp_folder = ""   # só espaços = usar a pasta de saída
        if self.temp_folder:
            # Pode ser a saída ou outro disco; nunca dentro das pastas monitoradas/arquivadas.
            temp = os.path.normcase(os.path.realpath(self.temp_folder))
            for name in ("hot_folder", "printed_folder", "done_folder", "error_folder"):
                try:
                    common = os.path.commonpath((temp, canonical[name]))
                except ValueError:
                    continue
                if common in (temp, canonical[name]):
                    raise ValueError(f"Configuração inválida: a pasta temporária não pode coincidir ou se sobrepor a {name}.")

        def endpoint(name, value, hosts=None):
            if not value:
                return
            try:
                parsed = urlsplit(value)
                host = (parsed.hostname or "").lower().rstrip(".")
                _ = parsed.port
            except ValueError as exc:
                raise ValueError(f"Configuração inválida: URL {name} malformada.") from exc
            if not host or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError(f"Configuração inválida: URL {name} não deve conter credenciais, query ou fragmento.")
            if hosts and not any(host == allowed or host.endswith("." + allowed) for allowed in hosts):
                if not (parsed.scheme == "http" and is_loopback_host(host)):
                    raise ValueError(f"Configuração inválida: host de {name} fora da allowlist.")
            if parsed.scheme == "https":
                return
            if parsed.scheme == "http" and is_loopback_host(host):
                return
            raise ValueError(f"Configuração inválida: {name} precisa usar HTTPS.")

        endpoint("webhook_url", self.webhook_url)
        endpoint("trello_base", self.trello_base, ("trello.com",))
        endpoint("notion_base", self.notion_base, ("notion.com",))
        endpoint("jira_url", self.jira_url)
        endpoint("anthropic_base", self.anthropic_base, ("anthropic.com",))
        from .ai_accounts import normalize
        self.ai_accounts = normalize(self.ai_accounts)
        if len(self.brand_name) > 100:
            raise ValueError("Configuração inválida: brand_name pode ter no máximo 100 caracteres.")
        return self

    @staticmethod
    def load(path, base=None):
        settings = Settings()
        if os.path.exists(path):
            with open(path, "rb") as source:
                raw = source.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise ValueError("Configuração inválida: arquivo acima do limite de 8 MiB.")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys,
                              parse_constant=_reject_non_finite)
            if not isinstance(data, dict):
                raise ValueError("O arquivo de configuração precisa conter um objeto JSON.")
            for key, value in data.items():
                if key in settings.__dataclass_fields__:
                    setattr(settings, key, value)
            stored = data.get("defaults_version", 1)
            if type(stored) is int:
                current = Settings.__dataclass_fields__["defaults_version"].default
                for version in range(stored + 1, current + 1):
                    for key, old in PREVIOUS_DEFAULTS.get(version, {}).items():
                        if key in data and data[key] == old:
                            setattr(settings, key, Settings.__dataclass_fields__[key].default)
                settings.defaults_version = max(stored, current)
        if base is not None:
            settings.canonicalize_folders(base)
        return settings.validate()

    def save(self, path):
        self.validate()
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=directory)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                json.dump(asdict(self), target, indent=2, ensure_ascii=False, allow_nan=False)
                target.flush()
                os.fsync(target.fileno())
            patiently(os.replace, temporary, path)
            sync_directory(directory)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise
