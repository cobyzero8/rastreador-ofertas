import os
from supabase import create_client, Client

def _leer_config(clave: str) -> str:
    val = os.environ.get(clave, "")
    if val and str(val).strip():
        return str(val).strip()
    if os.environ.get("COBY_CLI_MODE") == "1" or os.environ.get("GITHUB_ACTIONS") == "true":
        return ""
    try:
        import streamlit as st
        if hasattr(st, "secrets") and clave in st.secrets:
            return str(st.secrets.get(clave, "")).strip()
    except Exception:
        pass
    return ""

SUPABASE_URL = _leer_config("SUPABASE_URL")
SUPABASE_KEY = _leer_config("SUPABASE_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    print("🚨 ERROR CRÍTICO: 'SUPABASE_URL' o 'SUPABASE_KEY' no están configuradas.")
    supabase = None
else:
    supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

LISTA_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
]
