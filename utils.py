import re
import html
import logging
import os
import warnings
from urllib.parse import urlparse, urlunparse

# Silenciar cualquier warning interno de Streamlit en ejecuciones CLI / Cron
warnings.filterwarnings("ignore", message=".*missing ScriptRunContext.*")
for _lg in (
    "streamlit",
    "streamlit.runtime.scriptrunner",
    "streamlit.runtime.scriptrunner.script_runner",
    "streamlit.runtime.scriptrunner_utils",
    "streamlit.runtime.scriptrunner_utils.script_run_context",
):
    logging.getLogger(_lg).setLevel(logging.CRITICAL)


def es_modo_cli() -> bool:
    return (
        os.environ.get("COBY_CLI_MODE") == "1"
        or os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("CI") == "true"
    )


def obtener_secret(nombre_key: str, default: str = "") -> str:
    """Prioriza variables de entorno y solo consulta st.secrets fuera de modo CLI."""
    valor = os.environ.get(nombre_key)
    if valor and str(valor).strip():
        return str(valor).strip()

    if not es_modo_cli():
        try:
            import streamlit as st
            if hasattr(st, "secrets") and nombre_key in st.secrets:
                val_st = st.secrets.get(nombre_key)
                if val_st is not None and str(val_st).strip():
                    return str(val_st).strip()
        except Exception:
            pass

    return default


def extraer_clave_modelo(nombre_producto) -> str:
    """
    Normaliza el nombre del producto para extraer marca y modelo clave,
    permitiendo seguimiento multitienda.
    Ejemplo: 'OECHSLE - TABLET LENOVO TAB M11 WIFI 128GB' -> 'LENOVO TAB M11'
    """
    if not nombre_producto:
        return ""

    clean = re.sub(
        r"^(?:SHOPSTAR|FALABELLA|RIPLEY|OECHSLE|PROMART|CARSA|EFE|LA\s+CURACAO|CURACAO|"
        r"PLAZA[_\s]VEA|HIRAOKA|COOLBOX|JBL|ADIDAS|NIKE|THN|JUNTOZ|ESTILOS|PLATANITOS|"
        r"FOOTLOOSE|TRIATHLON|BELCORP|CYZONE|ESIKA|LBEL|TOTTUS|METRO|MARATHON|PUMA|HM|"
        r"SAMSUNG|NATURA|GENERAL)\s*[-:]?\s*",
        "",
        str(nombre_producto),
        flags=re.I,
    )
    clean = re.sub(r"[^\w\s]", " ", clean)

    palabras_ignorar = {
        "NUEVO", "NUEVA", "OFERTA", "INCLUYE", "FUNDA", "LAPIZ", "WIFI", "CON",
        "ENVIO", "GRATIS", "EN", "DE", "LA", "EL", "PARA", "COLOR", "NEGRO",
        "BLANCO", "AZUL", "ROJO", "GRIS", "PACK", "COMBO", "OFERTON", "DESCUENTO",
        "HERRAMIENTA", "HERRAMIENTAS", "TIENDA", "ORIGINAL",
    }
    tokens = [p for p in clean.upper().split() if p not in palabras_ignorar and len(p) > 1]
    return " ".join(tokens[:4])


def analizar_producto_con_gemini(texto_oferta, historial_precios=None):
    """Analiza el texto de una oferta enviada a Telegram usando google-genai."""
    try:
        from google import genai
    except ImportError:
        return "⚠️ <i>Librería 'google-genai' no instalada en el entorno. Revisa requirements.txt.</i>"

    api_key = obtener_secret("GEMINI_API_KEY")
    if not api_key:
        return "⚠️ <i>Falta configurar GEMINI_API_KEY en variables de entorno o secrets.</i>"

    modelo = obtener_secret("GEMINI_MODEL", "gemini-3.6-flash")

    try:
        client = genai.Client(api_key=api_key)

        contexto_historial = ""
        if historial_precios:
            contexto_historial = f"\nHISTORIAL DE PRECIOS REGISTRADOS ANTERIORMENTE:\n{historial_precios}\n"

        prompt = f"""
        Actúa como un cazador de ofertas e-commerce en Perú.
        Analiza el siguiente producto extraído de una tienda:

        {texto_oferta}
        {contexto_historial}

        Responde en MÁXIMO 2 ORACIONES:
1. Evalúa si el "Precio Regular" parece inflado artificialmente o si el descuento es real, tomando en cuenta el historial de precios anteriores si lo hubiera.
2. Di claramente si CONVIENE COMPRAR O NO por ese valor en soles.
        Sé directo, crítico y no saludes. No utilices caracteres HTML como < o >.
        """

        res = client.models.generate_content(model=modelo, contents=prompt)
        if not res or not res.text:
            return "⚠️ <i>Error de conexión con Gemini.</i>"

        veredicto_clean = html.escape(res.text.strip())
        return (
            f"🧠 <b>VEREDICTO IA + HISTORIAL:</b>\n"
            f"<blockquote><i>{veredicto_clean}</i></blockquote>"
        )
    except Exception as e:
        return f"⚠️ <i>Error al consultar a Gemini: {html.escape(str(e))}</i>"


def safe_log(mensaje, tipo="info"):
    """Imprime en consola y solo usa Streamlit UI si realmente existe una sesión web."""
    print(f"[{tipo.upper()}] {mensaje}", flush=True)
    if es_modo_cli():
        return
    try:
        import streamlit as st
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        try:
            ctx = get_script_run_ctx(suppress_warning=True)
        except TypeError:
            ctx = get_script_run_ctx()
        if ctx is not None:
            if tipo == "caption":
                st.caption(mensaje)
            elif tipo == "error":
                st.error(mensaje)
            elif tipo == "warning":
                st.warning(mensaje)
            elif tipo == "success":
                st.success(mensaje)
            else:
                st.info(mensaje)
    except Exception:
        pass


def sanitizar_url(url):
    """Limpia y normaliza URLs para evitar errores de formato."""
    if not url:
        return ""
    url = str(url).strip()
    if url.startswith("//"):
        url = "https:" + url
    elif not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    return urlunparse(parsed)


def safe_float(val):
    """Convierte de forma segura cualquier valor a float."""
    if val is None or isinstance(val, bool):
        return 0.0
    try:
        return float(val)
    except (ValueError, TypeError):
        return limpiar_precio_pnp(val)


def limpiar_precio_pnp(texto):
    """Extrae y convierte precios en soles peruanos a float (soporta 1,299.00, 1.299,00 y 1.299)."""
    if not texto:
        return 0.0
    texto_str = str(texto).replace("\xa0", " ").replace("&nbsp;", " ")
    match = re.search(r"\d+(?:[.,]\d+)*", texto_str)
    if not match:
        return 0.0

    raw_num = match.group(0)
    if "," in raw_num and "." in raw_num:
        if raw_num.rfind(",") > raw_num.rfind("."):
            # Formato 1.299,50
            raw_num = raw_num.replace(".", "").replace(",", ".")
        else:
            # Formato 1,299.50
            raw_num = raw_num.replace(",", "")
    elif "," in raw_num:
        partes = raw_num.split(",")
        if len(partes[-1]) == 2:
            raw_num = raw_num.replace(",", ".")
        else:
            raw_num = raw_num.replace(",", "")
    elif "." in raw_num and re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw_num):
        # Formato de miles sin decimales: 1.299 -> 1299
        raw_num = raw_num.replace(".", "")

    try:
        return float(raw_num)
    except ValueError:
        return 0.0


def es_error_de_precio(precio, precio_regular=0.0, precio_anterior=0.0):
    """Valida si un precio es un error evidente o irreal."""
    try:
        p_oferta = safe_float(precio)
        p_reg = safe_float(precio_regular)
        if p_oferta <= 0 or p_oferta < 5.0:
            return True
        if p_reg > 0 and (p_oferta / p_reg) < 0.05:
            return True
        return False
    except Exception:
        return False


def extraer_productos_json_universal(data):
    """Recorre recursivamente un objeto JSON buscando estructuras de productos."""
    productos = []
    if isinstance(data, dict):
        if any(k in data for k in ["displayName", "productName", "title"]) and any(
            k in data for k in ["prices", "price", "salePrice", "url", "link"]
        ):
            productos.append(data)
        for clave in ["products", "results", "items", "elements", "itemListElement", "mainEntity"]:
            if clave in data and isinstance(data[clave], list):
                for item in data[clave]:
                    productos.extend(extraer_productos_json_universal(item))
        for k, v in data.items():
            if k not in ["products", "results", "items", "elements", "itemListElement"]:
                productos.extend(extraer_productos_json_universal(v))
    elif isinstance(data, list):
        for item in data:
            productos.extend(extraer_productos_json_universal(item))

    unicos = []
    vistos = set()
    for p in productos:
        if isinstance(p, dict):
            ident = p.get("id") or p.get("productId") or p.get("displayName") or p.get("productName")
            if ident and ident not in vistos:
                vistos.add(ident)
                unicos.append(p)
            elif not ident:
                unicos.append(p)
    return unicos


def extraer_numeros_dict(d, lista_salida):
    if isinstance(d, dict):
        for _, v in d.items():
            if isinstance(v, (int, float)) and v > 0:
                lista_salida.append(float(v))
            elif isinstance(v, (dict, list)):
                extraer_numeros_dict(v, lista_salida)
    elif isinstance(d, list):
        for item in d:
            extraer_numeros_dict(item, lista_salida)


def encontrar_foto_fala(prod_dict):
    if not isinstance(prod_dict, dict):
        return ""
    for key in ["mediaUrls", "images", "image", "primaryImageUrl", "iconUrl"]:
        val = prod_dict.get(key)
        if isinstance(val, list) and len(val) > 0:
            img = val[0]
            if isinstance(img, dict):
                return img.get("url") or img.get("src") or ""
            return str(img)
        elif isinstance(val, str) and len(val) > 10:
            return val
        elif isinstance(val, dict):
            return val.get("url") or val.get("src") or ""
    return ""
