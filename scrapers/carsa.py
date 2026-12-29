import json
import re
import requests
import urllib3
from urllib.parse import urlparse, parse_qs, urlencode
from utils import sanitizar_url, safe_log, safe_float

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HEADERS_CARSA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "es-PE,es;q=0.9",
    "Referer": "https://www.google.com/",
}


def _normalizar_img_carsa(img_url: str) -> str:
    if not img_url:
        return ""
    img = str(img_url).strip().replace("\\u002F", "/").replace("\\/", "/")
    if img.startswith("//"):
        img = "https:" + img
    elif img.startswith("/"):
        img = "https://www.carsa.pe" + img
    return img.replace(" ", "%20") if img.startswith("http") else ""


def _normalizar_link_carsa(link_text: str, raw_link: str = "") -> str:
    if raw_link and str(raw_link).startswith("http"):
        return str(raw_link).split("?")[0].split("#")[0].rstrip("/")
    if link_text:
        slug = str(link_text).strip().strip("/")
        if slug:
            return f"https://www.carsa.pe/{slug}/p"
    return ""


def _extraer_via_api_vtex(session: requests.Session, url: str, limite: float):
    """Intenta leer el catálogo ligero JSON de VTEX (~100 KB en vez de 2.4 MB HTML)."""
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    api_params = {"_from": "0", "_to": "49"}

    q_busqueda = qs.get("_q", [None])[0] or qs.get("ft", [None])[0]
    order_val = qs.get("order", [None])[0] or qs.get("O", [None])[0]
    if order_val:
        api_params["O"] = order_val

    if q_busqueda:
        api_params["ft"] = q_busqueda
        api_url = f"https://www.carsa.pe/api/catalog_system/pub/products/search?{urlencode(api_params)}"
    else:
        path = parsed.path.strip("/")
        if not path:
            return []
        map_val = qs.get("map", [None])[0]
        if map_val and map_val != "ft":
            api_params["map"] = map_val
        api_url = f"https://www.carsa.pe/api/catalog_system/pub/products/search/{path}?{urlencode(api_params)}"

    try:
        resp = session.get(api_url, headers={**HEADERS_CARSA, "Accept": "application/json"}, timeout=15, verify=False)
        if resp.status_code not in (200, 206):
            return []
        data = resp.json()
        if not isinstance(data, list) or not data:
            return []

        productos = []
        for p in data:
            if not isinstance(p, dict):
                continue
            nombre = str(p.get("productName") or "").strip()
            link = _normalizar_link_carsa(p.get("linkText", ""), p.get("link", ""))
            if not nombre or not link:
                continue

            p_oferta, p_regular, img_url = 0.0, 0.0, ""
            for item in p.get("items") or []:
                if not img_url:
                    imgs = item.get("images") or []
                    if imgs and isinstance(imgs[0], dict):
                        img_url = _normalizar_img_carsa(imgs[0].get("imageUrl", ""))

                for seller in item.get("sellers") or []:
                    offer = seller.get("commertialOffer") or {}
                    price = safe_float(offer.get("Price"))
                    list_price = safe_float(offer.get("ListPrice"))
                    avail = offer.get("AvailableQuantity")
                    if avail is not None and safe_float(avail) <= 0:
                        continue
                    if price > 0:
                        p_oferta = price
                        p_regular = max(list_price, price)
                        break
                if p_oferta > 0:
                    break

            if 0 < p_oferta <= limite:
                productos.append({
                    "nombre": f"CARSA - {nombre}",
                    "precio": p_oferta,
                    "precio_regular": p_regular,
                    "link": link,
                    "img": img_url,
                })
        return productos
    except Exception:
        return []


def _resolver_ref(state: dict, val):
    if isinstance(val, dict) and val.get("type") == "id" and "id" in val:
        rid = str(val["id"])
        return state.get(rid) or state.get(rid.lstrip("$"))
    return val


def _extraer_via_state_json(html_text: str, limite: float):
    """Extrae productos reales (imagen, ListPrice y enlace /p) del JSON __STATE__ sin BeautifulSoup."""
    marker = html_text.find('data-varname="__STATE__"')
    if marker == -1:
        return []

    script_start = html_text.find("<script", marker)
    if script_start == -1:
        return []
    json_start = html_text.find(">", script_start) + 1
    script_end = html_text.find("</script>", json_start)
    if json_start <= 0 or script_end == -1:
        return []

    raw_json = html_text[json_start:script_end].strip()
    try:
        state = json.loads(raw_json)
    except Exception:
        return []
    if not isinstance(state, dict):
        return []

    productos = []
    vistos = set()

    for key, val in state.items():
        if not isinstance(val, dict):
            continue
        es_producto = val.get("__typename") == "Product" or (key.startswith("Product:") and "." not in key)
        if not es_producto:
            continue

        nombre = str(val.get("productName") or "").strip()
        link = _normalizar_link_carsa(val.get("linkText", ""), val.get("link", ""))
        if not nombre or not link or link in vistos:
            continue

        img_url, p_oferta, p_regular = "", 0.0, 0.0
        for item_ref in val.get("items") or []:
            item_obj = _resolver_ref(state, item_ref)
            if not isinstance(item_obj, dict):
                continue

            if not img_url:
                for img_ref in item_obj.get("images") or []:
                    img_obj = _resolver_ref(state, img_ref)
                    if isinstance(img_obj, dict) and img_obj.get("imageUrl"):
                        img_url = _normalizar_img_carsa(img_obj["imageUrl"])
                        if img_url:
                            break

            for seller_ref in item_obj.get("sellers") or []:
                seller_obj = _resolver_ref(state, seller_ref)
                if not isinstance(seller_obj, dict):
                    continue
                offer = _resolver_ref(state, seller_obj.get("commertialOffer"))
                if not isinstance(offer, dict):
                    continue
                avail = offer.get("AvailableQuantity")
                if avail is not None and safe_float(avail) <= 0:
                    continue
                price = safe_float(offer.get("Price"))
                list_price = safe_float(offer.get("ListPrice"))
                if price > 0:
                    p_oferta = price
                    p_regular = max(list_price, price)
                    break
            if p_oferta > 0:
                break

        if 0 < p_oferta <= limite:
            vistos.add(link)
            productos.append({
                "nombre": f"CARSA - {nombre}",
                "precio": p_oferta,
                "precio_regular": p_regular,
                "link": link,
                "img": img_url,
            })

    return productos


def _extraer_via_bloques_texto(html_text: str, limite: float):
    """Fallback acotado por cada aparición de productName (sin regex backtracking)."""
    productos = []
    vistos = set()
    posiciones = [m.start() for m in re.finditer(r'"productName":"([^"]+)"', html_text)]

    for idx, start in enumerate(posiciones):
        end = posiciones[idx + 1] if idx + 1 < len(posiciones) else min(start + 20000, len(html_text))
        bloque = html_text[start:min(end, start + 20000)]

        m_nom = re.search(r'"productName":"([^"]+)"', bloque)
        m_price = re.search(r'"Price":(\d+(?:\.\d+)?)', bloque)
        if not m_nom or not m_price:
            continue

        nombre = m_nom.group(1).strip()
        p_oferta = safe_float(m_price.group(1))
        if p_oferta <= 0 or p_oferta > limite:
            continue

        m_list = re.search(r'"ListPrice":(\d+(?:\.\d+)?)', bloque)
        p_regular = max(safe_float(m_list.group(1)) if m_list else p_oferta, p_oferta)

        m_slug = re.search(r'"linkText":"([^"]+)"', bloque)
        link = _normalizar_link_carsa(m_slug.group(1) if m_slug else "")
        if not link or link in vistos:
            continue

        m_img = re.search(r'"imageUrl":"([^"]+)"', bloque) or re.search(r'"image":"([^"]+)"', bloque)
        img_url = _normalizar_img_carsa(m_img.group(1) if m_img else "")

        vistos.add(link)
        productos.append({
            "nombre": f"CARSA - {nombre}",
            "precio": p_oferta,
            "precio_regular": p_regular,
            "link": link,
            "img": img_url,
        })

    return productos


def motor_carsa(url, limite=999999.0):
    url = sanitizar_url(url)
    try:
        safe_log(f"🚀 [CARSA] Lanzando motor VTEX optimizado: {url}", "info")
        with requests.Session() as session:
            # Capa 1: API ligera VTEX JSON
            productos = _extraer_via_api_vtex(session, url, limite)
            if productos:
                con_foto = sum(1 for p in productos if p.get("img"))
                safe_log(f"✅ [CARSA API] {len(productos)} ofertas válidas (con foto: {con_foto}/{len(productos)}).", "success")
                return productos

            # Capa 2: HTML -> __STATE__ JSON (sin DOM pesado)
            resp = session.get(url, headers=HEADERS_CARSA, timeout=20, allow_redirects=True, verify=False)
            safe_log(f"📡 [CARSA HTML] HTTP {resp.status_code} | Tamaño: {len(resp.text)} bytes", "info")
            if resp.status_code != 200:
                safe_log(f"🛑 [CARSA] Bloqueado por Firewall/Anti-Bot (HTTP {resp.status_code}).", "error")
                return []

            html_text = resp.text
            productos = _extraer_via_state_json(html_text, limite)
            if not productos:
                productos = _extraer_via_bloques_texto(html_text, limite)

            con_foto = sum(1 for p in productos if p.get("img"))
            if productos:
                safe_log(f"✅ [CARSA] {len(productos)} ofertas válidas bajo S/. {limite:.2f} (con foto: {con_foto}/{len(productos)}).", "success")
            else:
                safe_log("⚠️ [CARSA] No se encontraron productos bajo el límite.", "warning")
            return productos

    except Exception as e:
        safe_log(f"🛑 [CARSA] Error crítico: {e}", "error")
        return []
