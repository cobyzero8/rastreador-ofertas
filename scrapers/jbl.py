import re
import json
import requests
import urllib3
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from utils import sanitizar_url, safe_log, limpiar_precio_pnp, obtener_secret

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def obtener_keys_jbl():
    keys = []
    for name in ("SCRAPERAPI_JBL_KEY", "SCRAPERAPI_JBL_KEY_2", "SCRAPERAPI_JBL_KEY_3"):
        val = obtener_secret(name)
        if val and len(val) > 10 and "tu_clave" not in val and val not in keys:
            keys.append(val)
    return keys


def consultar_jbl_con_cascada(url_destino):
    headers_directos = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "es-PE,es;q=0.9",
        "Referer": "https://www.jbl.com.pe/",
    }

    with requests.Session() as session:
        try:
            safe_log("📡 [JBL] Intentando conexión directa gratis...", "info")
            r = session.get(url_destino, headers=headers_directos, timeout=12, verify=False)
            if r.status_code == 200 and len(r.text) > 1000:
                safe_log("✅ [JBL] Conexión directa exitosa (0 créditos consumidos).", "success")
                return r
            safe_log(f"⚠️ [JBL] Conexión directa rebotó con HTTP {r.status_code}.", "warning")
        except Exception as ex:
            safe_log(f"⚠️ [JBL] Error en conexión directa: {ex}", "warning")

        keys = obtener_keys_jbl()
        if not keys:
            safe_log("🛑 [JBL] No se encontraron claves SCRAPERAPI_JBL_KEY.", "error")
            return None

        for idx, key in enumerate(keys, start=1):
            try:
                safe_log(f"🛡️ [JBL] Probando ScraperAPI Key JBL #{idx}...", "info")
                payload = {"api_key": key, "url": url_destino, "render": "false"}
                r_sc = session.get("https://api.scraperapi.com", params=payload, timeout=30)
                if r_sc.status_code == 200 and len(r_sc.text) > 1000:
                    safe_log(f"✅ [JBL] Petición exitosa usando Key JBL #{idx}.", "success")
                    return r_sc
                if r_sc.status_code in (401, 403, 429):
                    safe_log(f"⚠️ [JBL] Key #{idx} sin créditos o bloqueada (HTTP {r_sc.status_code}).", "warning")
                else:
                    safe_log(f"⚠️ [JBL] Key #{idx} devolvió HTTP {r_sc.status_code}", "warning")
            except Exception as e:
                safe_log(f"⚠️ [JBL] Error con Key #{idx}: {e}", "warning")

    safe_log("🛑 [JBL] Se agotaron las claves de ScraperAPI para JBL.", "error")
    return None


def motor_jbl(url, limite=999999.0, headers=None):
    productos_map = {}
    url_base = sanitizar_url(url)

    resp = consultar_jbl_con_cascada(url_base)
    if not resp or resp.status_code != 200 or not resp.text:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    for oculto in soup.find_all(class_=lambda c: c and any(x in str(c).lower() for x in ("sr-only", "visually-hidden"))):
        oculto.decompose()

    # Capa 1: JSON-LD
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "{}")
            items = []
            if isinstance(data, dict):
                if data.get("@type") == "ItemList":
                    items = data.get("itemListElement", [])
                elif data.get("@type") == "Product":
                    items = [data]
            elif isinstance(data, list):
                items = data

            for item in items:
                prod = item.get("item", item) if isinstance(item, dict) else item
                if isinstance(prod, dict) and prod.get("@type") == "Product":
                    nombre = str(prod.get("name", "")).strip().upper()
                    if len(nombre) < 3:
                        continue
                    link_final = urljoin("https://www.jbl.com.pe", prod.get("url", url_base)).split("?")[0].split("#")[0].rstrip("/")
                    offers = prod.get("offers", {})
                    if isinstance(offers, list) and offers:
                        offers = offers[0]
                    p_o = float(offers.get("price", 0) or 0)
                    p_r = float(offers.get("highPrice", p_o) or p_o)
                    img_url = prod.get("image", "")
                    if isinstance(img_url, list) and img_url:
                        img_url = img_url[0]
                    if img_url and not str(img_url).startswith("http"):
                        img_url = urljoin("https://www.jbl.com.pe", str(img_url))

                    if 0 < p_o <= limite:
                        productos_map[link_final] = {
                            "nombre": f"JBL - {nombre}",
                            "precio": p_o,
                            "precio_regular": max(p_r, p_o),
                            "link": link_final,
                            "img": str(img_url),
                        }
        except Exception:
            continue

    # Capa 2: HTML (.product-tile)
    if not productos_map:
        tarjetas = soup.find_all(["div", "article"], class_=lambda c: c and "product-tile" in str(c).lower())
        if not tarjetas:
            tarjetas = soup.find_all(["div", "article"], class_=lambda c: c and any(x in str(c).lower() for x in ("tile-body", "grid-tile")))

        for card in tarjetas:
            try:
                if card.get("class") and "tile-body" in card.get("class") and card.parent and card.parent.name in ("div", "article"):
                    card = card.parent

                pdp_link = card.find(class_=lambda c: c and "pdp-link" in str(c).lower())
                a_tag = pdp_link.find("a", href=True) if pdp_link else card.find("a", href=True)
                if not a_tag:
                    continue

                href = a_tag["href"].strip()
                if not href or any(x in href.lower() for x in ("/cart", "/checkout", "/account", "/servicio")):
                    continue

                link_final = urljoin("https://www.jbl.com.pe", href).split("?")[0].split("#")[0].rstrip("/")
                nombre = (pdp_link.get_text(strip=True) if pdp_link else a_tag.get_text(strip=True)).upper()
                nombre = re.sub(r"\s+", " ", re.sub(r"^/.*?\.(HTML|PHP)\s*", "", nombre, flags=re.I)).strip()
                if not nombre or len(nombre) < 3 or nombre in ("VER MÁS", "COMPRAR", "VER DETALLES"):
                    continue

                precios_attr = sorted({
                    limpiar_precio_pnp(sp["content"])
                    for sp in card.find_all("span", class_=lambda c: c and "value" in str(c).lower())
                    if sp.get("content") and limpiar_precio_pnp(sp["content"]) > 0
                })
                if precios_attr:
                    p_o, p_r = precios_attr[0], precios_attr[-1]
                else:
                    encontrados = re.findall(r"(?:S/\.?\s*|PEN\s*)(\d[\d.,]*)", card.get_text())
                    nums = sorted({limpiar_precio_pnp(p) for p in encontrados if limpiar_precio_pnp(p) > 0})
                    if not nums:
                        continue
                    p_o, p_r = nums[0], nums[-1]

                img_el = card.find("img", class_=lambda c: c and "tile-image" in str(c).lower()) or card.find("img")
                img_url = (img_el.get("data-src") or img_el.get("src") or img_el.get("srcset") or "") if img_el else ""
                if img_url:
                    if "," in img_url:
                        img_url = img_url.split(",")[0].split()[0]
                    if img_url.startswith("//"):
                        img_url = "https:" + img_url
                    elif not img_url.startswith("http"):
                        img_url = urljoin("https://www.jbl.com.pe", img_url)
                    if "data:image" in img_url.lower() or "pixel" in img_url.lower():
                        img_url = ""

                if 0 < p_o <= limite:
                    productos_map[link_final] = {
                        "nombre": f"JBL - {nombre}",
                        "precio": p_o,
                        "precio_regular": max(p_r, p_o),
                        "link": link_final,
                        "img": img_url,
                    }
            except Exception:
                continue

    productos_finales = list(productos_map.values())
    if productos_finales:
        safe_log(f"✅ [JBL] {len(productos_finales)} ofertas indexadas.", "success")
    else:
        safe_log(f"⚠️ [JBL] No se encontraron productos bajo S/. {limite:.2f}", "warning")
    return productos_finales
