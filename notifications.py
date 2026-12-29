import html
import json
import requests
from urllib.parse import urlparse
from utils import safe_log, obtener_secret


def calcular_termometro_oferta(precio_oferta, precio_regular):
    if precio_regular <= 0 or precio_oferta >= precio_regular:
        return "🔴⚪⚪⚪⚪ <b>0%</b> (<i>Sin descuento</i>)"

    descuento_pct = ((precio_regular - precio_oferta) / precio_regular) * 100
    if descuento_pct < 15:
        barra, texto = "🔴⚪⚪⚪⚪", "Poco conveniente"
    elif descuento_pct < 30:
        barra, texto = "🟠🟠⚪⚪⚪", "Oferta regular"
    elif descuento_pct < 45:
        barra, texto = "🟡🟡🟡⚪⚪", "Buena oferta"
    elif descuento_pct < 60:
        barra, texto = "🟢🟢🟢🟢⚪", "¡Muy recomendable!"
    else:
        barra, texto = "🔥🟢🟢🟢🟢", "¡OFERTÓN IMPERDIBLE!"

    return f"{barra} <b>-{descuento_pct:.0f}%</b> (<i>{texto}</i>)"


def _normalizar_url_imagen(imagen: str) -> str:
    if not imagen:
        return ""
    img = str(imagen).strip()
    if img.startswith("//"):
        img = "https:" + img
    img = img.replace(" ", "%20")
    if not img.startswith(("http://", "https://")):
        return ""
    if "data:image" in img.lower():
        return ""
    return img


def _referer_para_link(link: str) -> str:
    try:
        p = urlparse(str(link))
        if p.scheme and p.netloc:
            return f"{p.scheme}://{p.netloc}/"
    except Exception:
        pass
    return "https://www.google.com/"


def _detectar_archivo_imagen(content_type: str, url_img: str):
    ct = (content_type or "").lower()
    low_url = (url_img or "").lower()
    if "png" in ct or ".png" in low_url:
        return "producto.png", "image/png"
    if "webp" in ct or ".webp" in low_url:
        return "producto.webp", "image/webp"
    return "producto.jpg", "image/jpeg"


def _construir_mensaje(tienda, nombre, precio_oferta, precio_regular, link, tipo_alerta, precio_referencia=None, max_nombre=180):
    nombre_raw = str(nombre).strip()[:max_nombre]
    nombre_clean = html.escape(nombre_raw)
    tienda_clean = html.escape(str(tienda))
    link_clean = html.escape(str(link), quote=True)

    if tipo_alerta in ("SEGUIDO", "BAJA_PRECIO_SEGUIDO"):
        header = (
            "🎯🎯🎯 <b>¡ALERTA VIP DE SEGUIMIENTO!</b> 🎯🎯🎯\n"
            "🔥 <i>¡El producto que estabas siguiendo apareció en oferta o bajó de precio!</i>"
        )
        label_precio = "💰 <b>Precio Especial Detectado:</b>"
    elif tipo_alerta == "BAJA_PRECIO":
        header = "📉 <b>¡EL PRODUCTO BAJÓ DE PRECIO APROVECHA COBY!</b> 📉"
        label_precio = "💰 <b>Nuevo Precio Menor:</b>"
    else:
        header = "🆕 <b>¡NUEVO ARTÍCULO ENCONTRADO!</b> 🆕"
        label_precio = "💰 <b>Precio Encontrado:</b>"

    mensaje = (
        f"{header}\n\n"
        f"📦 <b>Producto:</b> {nombre_clean}\n"
        f"🏪 <b>Tienda:</b> {tienda_clean}\n"
        f"{label_precio} S/. {precio_oferta:.2f}\n"
    )

    if precio_referencia and precio_referencia > 0 and tipo_alerta in ("SEGUIDO", "BAJA_PRECIO_SEGUIDO"):
        diff = precio_referencia - precio_oferta
        if diff > 0:
            mensaje += f"📌 <b>Tu Precio Base VIP:</b> S/. {precio_referencia:.2f} (<i>-S/. {diff:.2f} más barato</i>)\n"
        else:
            mensaje += f"📌 <b>Tu Precio Base VIP:</b> S/. {precio_referencia:.2f}\n"

    if precio_regular > precio_oferta:
        ahorro = precio_regular - precio_oferta
        termometro = calcular_termometro_oferta(precio_oferta, precio_regular)
        mensaje += f"🏷️ <b>Precio Regular / Anterior:</b> <s>S/. {precio_regular:.2f}</s> (Ahorro: S/. {ahorro:.2f})\n"
        mensaje += f"🔥 <b>Nivel de Oferta:</b> {termometro}\n"

    mensaje += f'\n👉 <a href="{link_clean}"><b>¡VER EN TIENDA!</b></a>'
    return mensaje


def enviar_alerta_telegram(
    tienda,
    nombre,
    precio_oferta,
    precio_regular,
    link,
    imagen="",
    tipo_alerta="NUEVO_PRODUCTO",
    precio_referencia=None,
):
    token = obtener_secret("TELEGRAM_TOKEN")
    chat_id = obtener_secret("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        safe_log("⚠️ Credenciales de Telegram faltantes.", "warning")
        return False

    mensaje = _construir_mensaje(tienda, nombre, precio_oferta, precio_regular, link, tipo_alerta, precio_referencia)
    if len(mensaje) > 1000:
        mensaje = _construir_mensaje(tienda, nombre, precio_oferta, precio_regular, link, tipo_alerta, precio_referencia, max_nombre=80)

    teclado_interactivo = {
        "inline_keyboard": [
            [
                {"text": "🧠 Analizar con IA", "callback_data": "analizar_ia"},
                {"text": "📌 Seguir Producto", "callback_data": "seguir_producto"},
            ]
        ]
    }

    img_url = _normalizar_url_imagen(imagen)
    url_photo = f"https://api.telegram.org/bot{token}/sendPhoto"

    if img_url:
        # INTENTO 1: Descargar bytes con Referer de la tienda y subirlos a Telegram
        try:
            referer = _referer_para_link(link)
            headers_img = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
                "Accept": "image/jpeg,image/png,image/webp,image/*,*/*;q=0.8",
                "Referer": referer,
            }
            res_img = requests.get(img_url, headers=headers_img, timeout=10, allow_redirects=True)
            content_type = res_img.headers.get("Content-Type", "")

            if res_img.status_code == 200 and len(res_img.content) > 1000 and "image" in content_type.lower():
                fname, mime = _detectar_archivo_imagen(content_type, img_url)
                payload = {
                    "chat_id": chat_id,
                    "caption": mensaje[:1024],
                    "parse_mode": "HTML",
                    "reply_markup": json.dumps(teclado_interactivo),
                }
                files = {"photo": (fname, res_img.content, mime)}
                resp_photo = requests.post(url_photo, data=payload, files=files, timeout=15)
                if resp_photo.status_code == 200:
                    return True
                safe_log(f"⚠️ [{tienda}] Telegram rechazó foto binaria (HTTP {resp_photo.status_code}): {resp_photo.text[:160]}", "warning")
            else:
                safe_log(f"⚠️ [{tienda}] Descarga de imagen no válida (HTTP {res_img.status_code}, CT='{content_type}', {len(res_img.content)} bytes): {img_url[:100]}", "warning")
        except Exception as e_img:
            safe_log(f"⚠️ [{tienda}] Error descargando foto ({e_img}). Probando URL directa...", "warning")

        # INTENTO 2: Pedir a Telegram que cargue la imagen directamente desde la URL
        try:
            payload_url = {
                "chat_id": chat_id,
                "photo": img_url,
                "caption": mensaje[:1024],
                "parse_mode": "HTML",
                "reply_markup": teclado_interactivo,
            }
            resp_direct = requests.post(url_photo, json=payload_url, timeout=12)
            if resp_direct.status_code == 200:
                return True
            safe_log(f"⚠️ [{tienda}] Telegram tampoco aceptó URL de foto (HTTP {resp_direct.status_code}). Enviando texto...", "warning")
        except Exception:
            pass

    # INTENTO 3: Respaldo solo texto HTML
    try:
        url_text = f"https://api.telegram.org/bot{token}/sendMessage"
        payload_text = {
            "chat_id": chat_id,
            "text": mensaje,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
            "reply_markup": teclado_interactivo,
        }
        resp_text = requests.post(url_text, json=payload_text, timeout=10)
        if resp_text.status_code == 200:
            return True
        safe_log(f"🚨 Telegram rechazó el mensaje de texto (HTTP {resp_text.status_code}): {resp_text.text[:200]}", "error")
        return False
    except Exception as e_text:
        safe_log(f"🚨 Error enviando mensaje de texto a Telegram: {e_text}", "error")
        return False
