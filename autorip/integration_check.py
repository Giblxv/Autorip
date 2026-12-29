"""Ajuda a ligar as integrações: testa a conexão, acha as listas do Trello e explica a falha em português."""
import re
import urllib.error
import urllib.parse

from . import integrations

SERVICES = {"webhook": "webhook", "trello": "Trello", "notion": "Notion", "jira": "Jira"}
MAX_BOARDS_ONE_BY_ONE = 30
_NOTION_ID = re.compile(r"(?<![0-9a-f])([0-9a-f]{32})(?![0-9a-f])", re.IGNORECASE)
_WHAT = {"Trello": "a API key ou o token", "Notion": "o token", "Jira": "o e-mail ou o API token", "webhook": "o endereço"}
_MISSING = {"Trello": "A lista não existe mais ou esta conta não a enxerga.",
            "Notion": "O banco não foi achado. No Notion, abra o banco, toque em ••• › Conexões e adicione a sua integração.",
            "Jira": "O projeto não foi achado. Confira a chave (ex.: DTF) e se a conta tem acesso a ele.",
            "webhook": "O endereço respondeu que esta página não existe."}


def reason(name, exc):
    """Frase curta para o operador. Nunca inclui endereço, cabeçalho ou resposta, que podem ter credenciais."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 401 or exc.code == 403 and name in ("Trello", "Notion"):
            return f"{name} recusou a conta. Confira {_WHAT.get(name, 'os dados')}."
        if exc.code == 403:
            return f"{name}: a conta entrou, mas não tem permissão."
        if exc.code == 404:
            return _MISSING.get(name, "Não encontrado.")
        if exc.code == 400:
            return f"{name} não aceitou os dados. Confira os códigos digitados."
        if exc.code == 429:
            return f"{name} pediu para esperar um pouco. O AutoRIP tenta de novo sozinho."
        if exc.code >= 500:
            return f"{name} está fora do ar agora. O AutoRIP tenta de novo sozinho."
        if 300 <= exc.code < 400:
            return f"{name}: o endereço manda para outro lugar. Use o endereço final."
        return f"{name} respondeu com o erro {exc.code}."
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return f"Sem resposta de {name}. Confira a internet e o endereço."
    if isinstance(exc, ValueError):
        return f"{name} mandou uma resposta que não deu para entender."
    return f"{name}: falhou ({type(exc).__name__})."


def notion_id(text):
    """Aceita o link copiado do Notion no lugar do código do banco."""
    text = text.strip()
    if not text.lower().startswith(("http://", "https://")):
        return text
    # O link pode terminar com ?v=<visão>, que também tem 32 letras e não é o banco.
    try:
        path = urllib.parse.urlsplit(text).path.replace("-", "")
    except ValueError:
        return text
    found = _NOTION_ID.findall(path.rsplit("/", 1)[-1][-32:]) or _NOTION_ID.findall(path)
    return found[-1] if found else text


def tidy(settings):
    """Conserta o que se cola errado: espaços nas pontas, link do Notion e o endereço comprido do Jira."""
    for field in ("webhook_url", "trello_key", "trello_token", "trello_in_list", "trello_out_list", "notion_token",
                  "jira_url", "jira_email", "jira_token", "jira_project"):
        value = getattr(settings, field)
        if isinstance(value, str):
            setattr(settings, field, value.strip())
    if isinstance(settings.notion_db, str):
        settings.notion_db = notion_id(settings.notion_db)
    try:
        jira = urllib.parse.urlsplit(settings.jira_url)
        if (jira.hostname or "").endswith(".atlassian.net") and not jira.username and jira.scheme == "https":
            settings.jira_url = f"https://{jira.netloc}"
    except (TypeError, ValueError):
        pass                                           # a validação das Configurações explica
    return settings


def _need(settings, name, **fields):
    missing = [label for field, label in fields.items() if not getattr(settings, field)]
    if missing:
        raise ValueError(f"Para usar {name}, falta preencher: {', '.join(missing)}.")


def trello_lists(settings):
    """[(id, "Quadro › Lista")] dos quadros abertos da conta, para ninguém caçar código de lista."""
    _need(settings, "o Trello", trello_key="API key", trello_token="token")
    headers = integrations._trello_headers(settings)
    boards = integrations._req(integrations._trello(settings, "/members/me/boards", filter="open", fields="name",
                                                    lists="open"), headers=headers)
    found = []
    for number, board in enumerate(boards if isinstance(boards, list) else []):
        if not isinstance(board, dict) or not isinstance(board.get("id"), str):
            continue
        lists = board.get("lists")
        if not isinstance(lists, list) and number < MAX_BOARDS_ONE_BY_ONE:
            lists = integrations._req(integrations._trello(settings, f"/boards/{urllib.parse.quote(board['id'], safe='')}/lists",
                                                           filter="open", fields="name"), headers=headers)
        for item in lists if isinstance(lists, list) else []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("name"), str):
                found.append((item["id"], f"{str(board.get('name') or 'Quadro')[:80]} › {item['name'][:80]}"))
    return found


def check(settings, service):
    """Confere uma integração sem criar cartão, página nem tarefa. Devolve a frase de sucesso."""
    if settings.offline_mode:
        raise ValueError("O Modo offline está ligado. Desligue em Rede e salve para usar integrações.")
    name = SERVICES.get(service)
    if name is None:
        raise ValueError("Integração desconhecida.")
    if name == "Trello":
        lists = dict(trello_lists(settings))
        picked = []
        for field, label in (("trello_in_list", "entrada"), ("trello_out_list", "prontos")):
            code = getattr(settings, field)
            if not code:
                continue
            if code not in lists:
                raise ValueError(f"A conta do Trello entrou, mas a lista de {label} não está nos quadros abertos dela.")
            picked.append(f"{label} em {lists[code]}")
        return "Trello conectado: " + ("; ".join(picked) if picked else "agora escolha as listas") + "."
    if name == "Notion":
        _need(settings, "o Notion", notion_token="token", notion_db="ID do banco")
        title = integrations.notion_title(settings)
        return f"Notion conectado. O nome da arte vai na coluna {title}."
    if name == "Jira":
        _need(settings, "o Jira", jira_url="URL", jira_email="e-mail", jira_token="API token", jira_project="chave do projeto")
        project = integrations.jira_project(settings)
        kind = integrations.jira_issue_type(project)
        return f"Jira conectado ao projeto {str(project.get('name') or settings.jira_project)[:80]}. Cada arte pronta vira: {kind['name']}."
    _need(settings, "o webhook", webhook_url="URL")
    integrations._req(settings.webhook_url, {"event": "test", "name": "Teste do AutoRIP"})
    return "O webhook respondeu. Ele recebeu um aviso de teste (event: test)."

