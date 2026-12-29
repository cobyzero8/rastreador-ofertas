import re
import time
import requests
import urllib3
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from utils import sanitizar_url, safe_log, limpiar_precio_pnp, obtener_secret

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    from curl_cffi import requests as curl_requests
    CURL_DISPONIBLE = True
except ImportError:
    CURL_DISPONIBLE = False


def obtener_keys_platanitos():
    keys = []
    for name in ("SCRAPERAPI_PLATANITOS_KEY", "SCRAPERAPI_PLATANITOS_KEY_2"):
        val = obtener_secret(name)
        if val and len(val) > 10 and "tu_clave" not in val and val not in keys:
            keys.append(val)
    return keys


def consultar_platanitos_con_cascada(url_destino):
    # Paso 1: Conexión directa con fingerprint coherente de curl_cffi (sin sec-ch-ua manual contradictorio)
    try:
        safe_log("📡 [PLATANITOS] Intentando conexión directa...", "info")
        if CURL_DISPONIBLE:
            with curl_requests.Session(impersonate="chrome") as session:
                r = session.get(
                    url_destino,
                    headers={"Accept-Language": "es-PE,es-419;q=0.9,es;q=0.8"},
                    timeout=15,
                )
        else:
            with requests.Session() as session:
                r = session.get(
                    url_destino,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
                        "Accept-Language": "es-PE,es;q=0.9",
                    },
                    timeout=15,
                    verify=False,
                )

        if r.status_code == 200 and len(r.text) > 1500 and any(x in r.text.lower() for x in ("/pe/producto/", "product", "platanitos")):
            safe_log("✅ [PLATANITOS] Conexión directa exitosa (0 créditos consumidos).", "success")
            return r
        safe_log(f"⚠️ [PLATANITOS] Conexión directa rebotó (HTTP {r.status_code}). Activando ScraperAPI...", "warning")
    except Exception as ex:
        safe_log(f"⚠️ [PLATANITOS] Error en conexión directa: {ex}", "warning")

    # Paso 2: Cascada ScraperAPI por HTTPS
    keys = obtener_keys_platanitos()
    if not keys:
        safe_log("🛑 [PLATANITOS] No se encontraron claves SCRAPERAPI_PLATANITOS_KEY.", "error")
        return None

    with requests.Session() as session_std:
        for idx, key in enumerate(keys, start=1):
            for intento in range(1, 3):
                try:
                    safe_log(f"🛡️ [PLATANITOS] Probando ScraperAPI Key #{idx} (Intento {intento})...", "info")
                    payload = {
                        "api_key": key,
                        "url": url_destino,
                        "render": "false",
                    }
                    r_sc = session_std.get("https://api.scraperapi.com", params=payload, timeout=35)
                    if r_sc.status_code == 200 and len(r_sc.text) > 1000:
                        safe_log(f"✅ [PLATANITOS] Petición exitosa con Key #{idx}.", "success")
                        return r_sc
                    if r_sc.status_code in (500, 502, 504):
                        safe_log(f"⚠️ [PLATANITOS] ScraperAPI HTTP {r_sc.status_code}. Reintentando...", "warning")
                        time.sleep(2)
                    elif r_sc.status_code in (401, 403, 429):
                        safe_log(f"⚠️ [PLATANITOS] Key #{idx} sin créditos o bloqueada (HTTP {r_sc.status_code}).", "warning")
                        break
                except Exception as e:
                    safe_log(f"⚠️ [PLATANITOS] Error con Key #{idx}: {e}", "warning")
                    time.sleep(1.5)

    safe_log("🛑 [PLATANITOS] Se agotaron las claves de ScraperAPI para Platanitos.", "error")
    return None


def motor_platanitos(url, limite=999999.0, headers=None):
    productos_map = {}
    url_base = sanitizar_url(url)

    resp = consultar_platanitos_con_cascada(url_base)
    if not resp or resp.status_code != 200 or not resp.text:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    enlaces_prod = soup.find_all("a", href=lambda h: h and ("/pe/producto/" in str(h).lower() or "/producto/" in str(h).lower()))

    for a_tag in enlaces_prod:
        try:
            href = a_tag["href"].strip()
            link_final = urljoin("https://platanitos.com", href).split("?")[0].split("#")[0].rstrip("/")

            card = a_tag.find_parent(["div", "article", "li"]) or a_tag
            texto_card = card.get_text(separator=" ", strip=True)

            nombre = ""
            nombre_el = card.find(["h2", "h3", "h4", "p", "span"], class_=lambda c: c and any(k in str(c).lower() for k in ("title", "nombre", "product", "item")))
            if nombre_el:
                nombre = nombre_el.get_text(strip=True).upper()
            if not nombre or len(nombre) < 3:
                img_in_a = card.find("img", alt=True)
                nombre = img_in_a["alt"].strip().upper() if img_in_a and len(img_in_a["alt"].strip()) > 3 else a_tag.get_text(strip=True).upper()

            nombre = re.sub(r"\s+", " ", re.sub(r"S/\.?\s*\d+[\d.,]*", "", nombre)).strip()
            if not nombre or len(nombre) < 3 or nombre in ("VER MÁS", "COMPRAR", "NUEVO"):
                continue

            precios_encontrados = re.findall(r"(?:S/\.?\s*|PEN\s*)(\d[\d.,]*)", texto_card)
            precios_unicos = sorted({limpiar_precio_pnp(p) for p in precios_encontrados if limpiar_precio_pnp(p) > 0})
            if not precios_unicos:
                continue

            p_o = precios_unicos[0]
            p_r = precios_unicos[-1] if len(precios_unicos) > 1 else p_o

            img_el = card.find("img")
            img_url = ""
            if img_el:
                img_url = img_el.get("data-src") or img_el.get("data-lazy") or img_el.get("src") or img_el.get("srcset") or ""
            if img_url:
                if "," in img_url:
                    img_url = img_url.split(",")[0].split()[0]
                if img_url.startswith("//"):
                    img_url = "https:" + img_url
                elif not img_url.startswith("http"):
                    img_url = urljoin("https://platanitos.com", img_url)
                if "data:image" in img_url.lower() or "pixel" in img_url.lower():
                    img_url = ""

            if 0 < p_o <= limite:
                productos_map[link_final] = {
                    "nombre": f"PLATANITOS - {nombre}",
                    "precio": p_o,
                    "precio_regular": max(p_r, p_o),
                    "link": link_final,
                    "img": img_url,
                }
        except Exception:
            continue

    productos_finales = list(productos_map.values())
    if productos_finales:
        safe_log(f"✅ [PLATANITOS] {len(productos_finales)} ofertas indexadas.", "success")
    else:
        safe_log(f"⚠️ [PLATANITOS] No se encontraron productos bajo S/. {limite:.2f}", "warning")
    return productos_finales
