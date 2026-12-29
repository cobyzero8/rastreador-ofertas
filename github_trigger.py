import requests
from utils import obtener_secret

def obtener_config_github():
    token = obtener_secret("GITHUB_PAT") or obtener_secret("GITHUB_TOKEN_ACTIONS")
    repo = obtener_secret("GITHUB_REPO", "cobyzero8/rastreador-ofertas")
    workflow = obtener_secret("GITHUB_WORKFLOW", "cron.yml")
    branch = obtener_secret("GITHUB_BRANCH", "main")
    return token, repo, workflow, branch


def github_configurado() -> bool:
    token, _, _, _ = obtener_config_github()
    return bool(token)


def disparar_workflow_github(filtro: str = "TODOS"):
    """
    Dispara cron.yml en GitHub Actions mediante workflow_dispatch.
    Retorna: (ok: bool, mensaje: str, url_actions: str)
    """
    token, repo, workflow, branch = obtener_config_github()
    url_actions = f"https://github.com/{repo}/actions/workflows/{workflow}"

    if not token:
        return (
            False,
            "Falta configurar el secret GITHUB_PAT (con permiso Actions: Read and write).",
            url_actions,
        )

    filtro_clean = str(filtro or "TODOS").upper().strip()
    api_url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    payload = {
        "ref": branch,
        "inputs": {"filtro": filtro_clean},
    }

    try:
        resp = requests.post(api_url, headers=headers, json=payload, timeout=12)
        if resp.status_code == 204:
            return (
                True,
                f"Escaneo [{filtro_clean}] iniciado en GitHub Actions. Puedes cerrar la app o bloquear tu celular.",
                url_actions,
            )
        if resp.status_code in (401, 403):
            return (
                False,
                f"GITHUB_PAT inválido o sin permiso 'Actions: Read and write' (HTTP {resp.status_code}).",
                url_actions,
            )
        if resp.status_code == 422:
            return (
                False,
                f"Verifica que cron.yml ya esté subido con 'inputs.filtro' en la rama '{branch}' (HTTP 422).",
                url_actions,
            )
        return (
            False,
            f"GitHub devolvió HTTP {resp.status_code}: {resp.text[:200]}",
            url_actions,
        )
    except Exception as e:
        return False, f"Error conectando con GitHub API: {e}", url_actions


def obtener_ultimas_ejecuciones(limit: int = 5):
    """Consulta el estado reciente de cron.yml (solo lectura)."""
    token, repo, workflow, _ = obtener_config_github()
    if not token:
        return []
    api_url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?per_page={limit}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        resp = requests.get(api_url, headers=headers, timeout=10)
        if resp.status_code != 200:
            return []
        runs = resp.json().get("workflow_runs", [])
        return [
            {
                "id": r.get("id"),
                "titulo": r.get("display_title") or r.get("name"),
                "estado": r.get("status"),
                "resultado": r.get("conclusion"),
                "evento": r.get("event"),
                "inicio": r.get("created_at"),
                "url": r.get("html_url"),
            }
            for r in runs
        ]
    except Exception:
        return []
