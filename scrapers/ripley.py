import os
import re
import json
import requests
import urllib3
from bs4 import BeautifulSoup
from utils import sanitizar_url, safe_log, limpiar_precio_pnp, obtener_secret

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def obtener_keys_ripley():
    keys = []
    for name in ("SCRAPERAPI_RIPLEY_KEY", "SCRAPERAPI_RIPLEY_KEY_2", "SCRAPERAPI_KEY"):
        val = obtener_secret(name)
        if val and len(val) > 10 and "tu_clave" not in val and val not in keys:
            keys.append(val)
    return keys


def descargar_html_ripley(url_destino, headers=None):
    if headers is None:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "es-PE,es;q=0.9,en;q=0.8",
            "Referer": "https://simple.ripley.com.pe/",
        }

    with requests.Session() as session:
        try:
            resp = session.get(url_destino, headers=headers, timeout=12, verify=False)
            if resp.status_code == 200 and len(resp.text) > 3000:
                safe_log(f"🌐 [RIPLEY] Petición directa exitosa ({len(resp.text)} bytes).", "info")
                return resp.text
        except Exception:
            pass

        for idx, key in enumerate(obtener_keys_ripley(), start=1):
            safe_log(f"🔄 [RIPLEY] Consultando mediante ScraperAPI Key #{idx}...", "info")
            payload = {"api_key": key, "url": url_destino, "render": "false"}
            try:
                resp_sc = session.get("https://api.scraperapi.com", params=payload, timeout=40)
                if resp_sc.status_code == 200 and len(resp_sc.text) > 1000:
                    safe_log(f"🌐 [RIPLEY] ScraperAPI Key #{idx} exitosa ({len(resp_sc.text)} bytes).", "info")
                    return resp_sc.text
                if resp_sc.status_code in (401, 403, 429):
                    safe_log(f"⚠️ [RIPLEY] Key #{idx} bloqueada o sin créditos (HTTP {resp_sc.status_code}).", "warning")
            except Exception as e:
                safe_log(f"⚠️ [RIPLEY] Error ScraperAPI Key #{idx}: {e}", "warning")

    return None


def sanitizar_imagen_ripley(img_raw):
    if not img_raw:
        return ""
    img_str = str(img_raw).strip()
    if "," in img_str:
        img_str = img_str.split(",")[0].strip()
    if re.search(r"\s+\d+[wx]$", img_str):
        img_str = img_str.split()[0].strip()
    if any(bad in img_str.lower() for bad in ("data:image", "placeholder", "pixel", "blank.", ".svg")):
        return ""
    if img_str.startswith("//"):
        img_str = f"https:{img_str}"
    elif img_str.startswith("/"):
        img_str = f"https://simple.ripley.com.pe{img_str}"
    img_str = img_str.replace(" ", "%20")
    return img_str if img_str.startswith("http") else ""


def sanitizar_link_ripley(rel_url):
    if not rel_url:
        return ""
    clean_url = str(rel_url).strip()
    if clean_url.startswith("http"):
        url_base = clean_url
    elif clean_url.startswith("/"):
        url_base = f"https://simple.ripley.com.pe{clean_url}"
    else:
        url_base = f"https://simple.ripley.com.pe/{clean_url}"
    return url_base.split("?")[0].split("#")[0].rstrip("/")


def limpiar_nombre(nombre_raw):
    if not nombre_raw:
        return ""
    clean = re.sub(r"\s+", " ", str(nombre_raw).strip())
    up = clean.upper()
    if up.startswith("RIPLEY -"):
        clean = clean[8:].strip()
    elif up.startswith("RIPLEY"):
        clean = clean[6:].strip()
    clean = clean.lstrip("- ").strip()
    if not clean or len(clean) < 2 or clean.upper() in ("BÚSQUEDA", "CALZADO", "DEPORTE"):
        return ""
    return f"RIPLEY - {clean}"


def calcular_descuento(precio_oferta, precio_regular):
    try:
        if precio_regular and precio_regular > precio_oferta:
            return max(0.0, round((1 - (precio_oferta / precio_regular)) * 100, 2))
    except Exception:
        pass
    return 0.0


def buscar_arreglo_productos_json(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("products", "results", "items") and isinstance(v, list) and v:
                primer_elem = v[0]
                if isinstance(primer_elem, dict) and any(
                    x in primer_elem for x in ("name", "fullTitle", "uniqueID", "partNumber", "sKU", "sku")
                ):
                    return v
            res = buscar_arreglo_productos_json(v)
            if res:
                return res
    elif isinstance(obj, list):
        for item in obj:
            res = buscar_arreglo_productos_json(item)
            if res:
                return res
    return []


def extraer_precios_json(p_dict):
    prices = p_dict.get("prices") or p_dict.get("price") or {}
    numeros = []

    def recorrer_numeros(v, clave_padre=""):
        cp = clave_padre.lower()
        if "discount" in cp or "percent" in cp or "point" in cp or "ripleypunto" in cp:
            return
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            numeros.append(float(v))
        elif isinstance(v, str):
            num = limpiar_precio_pnp(v)
            if num > 0:
                numeros.append(num)
        elif isinstance(v, dict):
            for sub_k, sub_v in v.items():
                recorrer_numeros(sub_v, sub_k)
        elif isinstance(v, list):
            for sub_v in v:
                recorrer_numeros(sub_v, clave_padre)

    recorrer_numeros(prices)
    if not numeros:
        for key_top in ("offerPrice", "cardPrice", "listPrice", "normalPrice", "price"):
            if key_top in p_dict:
                recorrer_numeros(p_dict[key_top], key_top)

    if numeros:
        return min(numeros), max(numeros)
    return 0.0, 0.0


def _extraer_imagen_de_dict(p_dict) -> str:
    claves_directas = (
        "fullImage", "thumbnailImage", "thumbnail", "imageUrl",
        "image", "mainImage", "primaryImage", "img",
    )
    for k in claves_directas:
        val = p_dict.get(k)
        if isinstance(val, str):
            img = sanitizar_imagen_ripley(val)
            if img:
                return img
        elif isinstance(val, dict):
            for sub in ("url", "fullImage", "src", "path", "desktop"):
                if val.get(sub):
                    img = sanitizar_imagen_ripley(val[sub])
                    if img:
                        return img

    for k_list in ("images", "media", "thumbnails"):
        imgs = p_dict.get(k_list)
        if isinstance(imgs, list):
            for entry in imgs:
                if isinstance(entry, str):
                    img = sanitizar_imagen_ripley(entry)
                    if img:
                        return img
                elif isinstance(entry, dict):
                    for sub in ("url", "fullImage", "src", "path", "thumbnail", "desktop"):
                        if entry.get(sub):
                            img = sanitizar_imagen_ripley(entry[sub])
                            if img:
                                return img
    return ""


def _extraer_dom_tarjetas(soup):
    """Devuelve lista ordenada de enlaces + mapa {link: img_url} desde el DOM real."""
    a_tags = soup.find_all("a", class_=re.compile(r"product-link", re.I))
    if not a_tags:
        a_tags = soup.find_all("a", href=re.compile(r"/p/|-202\d|/zapatillas-", re.I))

    links_ordenados = []
    imgs_por_link = {}
    seen = set()

    for a in a_tags:
        href = a.get("href", "").strip()
        if not href:
            continue
        clean_link = sanitizar_link_ripley(href)
        if not clean_link or clean_link == "https://simple.ripley.com.pe":
            continue

        if clean_link not in seen:
            seen.add(clean_link)
            links_ordenados.append(clean_link)

        if clean_link not in imgs_por_link:
            contenedor = a.find_parent(["div", "article", "li"]) or a
            for img_el in contenedor.find_all("img"):
                for attr in ("data-src", "data-original", "data-lazy", "src", "srcset"):
                    raw = img_el.get(attr)
                    img_ok = sanitizar_imagen_ripley(raw)
                    if img_ok:
                        imgs_por_link[clean_link] = img_ok
                        break
                if clean_link in imgs_por_link:
                    break

    return links_ordenados, imgs_por_link


def extraer_desde_next_data(soup, productos_map):
    script_next = soup.find("script", id="__NEXT_DATA__")
    if not script_next or not script_next.string:
        return

    dom_links, imgs_por_link = _extraer_dom_tarjetas(soup)
    safe_log(f"🔎 [RIPLEY DOM] Enlaces: {len(dom_links)} | Imágenes DOM: {len(imgs_por_link)}", "info")

    try:
        json_data = json.loads(script_next.string)
        productos_raw = buscar_arreglo_productos_json(json_data.get("props", {}))
        safe_log(f"📦 [RIPLEY JSON] Productos aislados en __NEXT_DATA__: {len(productos_raw)}", "info")

        for idx, p in enumerate(productos_raw):
            try:
                name = p.get("name") or p.get("fullTitle") or p.get("title") or ""
                part_number = str(p.get("partNumber") or p.get("uniqueID") or idx).strip()

                # 1. Link desde JSON o coincidencia exacta por partNumber en DOM
                rel_url = p.get("fullUrl") or p.get("url") or p.get("path") or ""
                link_final = sanitizar_link_ripley(rel_url) if rel_url else ""
                if not link_final or link_final == "https://simple.ripley.com.pe":
                    link_match = next((l for l in dom_links if part_number and part_number.lower() in l.lower()), "")
                    if link_match:
                        link_final = link_match
                    elif idx < len(dom_links):
                        link_final = dom_links[idx]
                    else:
                        link_final = f"https://simple.ripley.com.pe/p/{part_number}"

                p_oferta, p_regular = extraer_precios_json(p)
                if p_regular < p_oferta or p_regular <= 0:
                    p_regular = p_oferta

                # 2. Imagen desde JSON, o fallback desde <img> del DOM correspondiente
                img_final = _extraer_imagen_de_dict(p)
                if not img_final:
                    img_final = imgs_por_link.get(link_final, "")
                if not img_final and part_number:
                    for dl, dimg in imgs_por_link.items():
                        if part_number.lower() in dl.lower():
                            img_final = dimg
                            break

                nombre_final = limpiar_nombre(name)
                if p_oferta > 0 and nombre_final:
                    productos_map[link_final] = {
                        "nombre": nombre_final,
                        "precio": p_oferta,
                        "precio_regular": p_regular,
                        "descuento_pct": calcular_descuento(p_oferta, p_regular),
                        "link": link_final,
                        "img": img_final,
                    }
            except Exception:
                continue
    except Exception as e:
        safe_log(f"⚠️ [RIPLEY JSON] Error en __NEXT_DATA__: {e}", "warning")


def motor_ripley(url, limite=999999.0, headers=None):
    productos_map = {}
    url_final = sanitizar_url(url)
    safe_log(f"🚀 [RIPLEY] Escaneando catálogo: {url_final}", "info")

    html_content = descargar_html_ripley(url_final, headers=headers)
    if not html_content:
        safe_log("🛑 [RIPLEY] No se pudo obtener el HTML de la página.", "error")
        return []

    soup = BeautifulSoup(html_content, "html.parser")
    extraer_desde_next_data(soup, productos_map)

    productos_finales = [p for p in productos_map.values() if 0 < p["precio"] <= limite]
    if productos_finales:
        con_foto = sum(1 for p in productos_finales if p.get("img"))
        safe_log(
            f"✅ [RIPLEY] {len(productos_finales)} ofertas válidas bajo S/. {limite:.2f} (con foto: {con_foto}/{len(productos_finales)}).",
            "success",
        )
    else:
        safe_log(f"⚠️ [RIPLEY] No se encontraron productos bajo S/. {limite:.2f}", "warning")

    return productos_finales
