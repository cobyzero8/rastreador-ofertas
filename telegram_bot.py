import os
import re
import sys
import logging
import asyncio
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

# Cargar secrets de Streamlit únicamente si no existen en entorno y no corre en CLI puro
if os.environ.get("COBY_CLI_MODE") != "1" and not os.environ.get("TELEGRAM_TOKEN"):
    try:
        import streamlit as st
        if hasattr(st, "secrets"):
            for key, value in st.secrets.items():
                if isinstance(value, str) and key not in os.environ:
                    os.environ[key] = value
    except Exception:
        pass

from config import supabase
from patrol import revisar_ofertas
from utils import analizar_producto_con_gemini, extraer_clave_modelo, limpiar_precio_pnp
from github_trigger import github_configurado, disparar_workflow_github

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

ADMIN_IDS_RAW = os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_ADMIN_ID", "")
ADMINS_AUTORIZADOS = [aid.strip() for aid in ADMIN_IDS_RAW.split(",") if aid.strip()]
_ESCANEO_LOCAL_LOCK = asyncio.Lock()

TIENDAS = [
    "ADIDAS", "CARSA", "COOLBOX", "CURACAO", "CYZONE", "EFE",
    "ESIKA", "ESTILOS", "FALABELLA", "FOOTLOOSE", "HIRAOKA", "JBL",
    "JUNTOZ", "LBEL", "NIKE", "OECHSLE", "PLATANITOS", "PLAZA_VEA",
    "PROMART", "RIPLEY", "SHOPSTAR", "THN", "TRIATHLON",
]

CATEGORIAS_MAP = {
    "PERFUMES": "🧪 PERFUMES", "ZAPATILLAS": "👟 ZAPATILLAS",
    "HERRAMIENTAS": "🛠️ HERRAMIENTAS", "POLOS": "👕 POLOS",
    "CASACAS": "🧥 CASACAS", "SHORTS": "🩳 SHORTS", "BUZOS": "👖 BUZOS",
    "MEDIAS": "🧦 MEDIAS", "AUDIFONOS": "🎧 AUDÍFONOS", "TV": "📺 TV",
    "PARLANTE": "🔊 PARLANTE", "BARRA_DE_SONIDO": "🎵 B. SONIDO",
    "CELULAR": "📱 CELULAR", "PC": "💻 PC / LAPTOP",
    "REFRIGERADORA": "❄️ REFRIGERADORA", "LAVADORA": "🧺 LAVADORA",
    "ELECTRODOMESTICOS": "🔌 ELECTRODOM.", "CAMPANA_EXTRACTORA": "💨 CAMPANA EXT.",
    "CAMA": "🛏️ CAMA", "OTROS": "📦 OTROS",
}

CATEGORIAS = list(CATEGORIAS_MAP.keys())


async def es_usuario_valido(update: Update) -> bool:
    if not ADMINS_AUTORIZADOS:
        return False
    return str(update.effective_chat.id) in ADMINS_AUTORIZADOS


async def borrar_mensaje_usuario(update: Update):
    if update.message:
        try:
            await update.message.delete()
        except Exception:
            pass


async def borrar_menu_previo(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    menu_id = context.user_data.get("menu_message_id")
    if menu_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=menu_id)
        except Exception:
            pass
        context.user_data["menu_message_id"] = None


def obtener_teclado_inicio():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("【 🚀 FORZAR PATRULLAJE COMPLETO 】", callback_data="run_TODOS")],
        [InlineKeyboardButton("【 🏬 MENÚ DE TIENDAS 】", callback_data="menu_tiendas")],
        [InlineKeyboardButton("【 🏷️ MENÚ DE CATEGORÍAS 】", callback_data="menu_categorias")],
    ])


async def comando_coby(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update):
        return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)

    msg = await context.bot.send_message(
        chat_id=chat_id,
        text="🤖 <b>CENTRAL DE CONTROL - COBY CAZADOR</b>\n\nSelecciona una opción para patrullar:",
        reply_markup=obtener_teclado_inicio(),
        parse_mode="HTML",
    )
    context.user_data["menu_message_id"] = msg.message_id


async def comando_itzel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update):
        return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)


async def comando_pausados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update):
        return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)

    try:
        res = supabase.table("radares").select("identificador, url, activo").eq("activo", False).execute()
        inactivos = res.data or []
    except Exception as e:
        await context.bot.send_message(chat_id=chat_id, text=f"🚨 Error consultando Supabase: {e}")
        return

    if not inactivos:
        await context.bot.send_message(chat_id=chat_id, text="✅ *Todos los radares están activos.*", parse_mode="Markdown")
        return

    lineas = [f"• <b>{i.get('identificador', 'RADAR')}</b>\n  └ 🔗 <a href='{i.get('url', '#')}'>Ver URL</a>" for i in inactivos[:10]]
    mensaje = f"<b>⏸️ RADARES PAUSADOS ({len(inactivos)})</b>\n\n" + "\n".join(lineas)
    await context.bot.send_message(chat_id=chat_id, text=mensaje, parse_mode="HTML", disable_web_page_preview=True)


async def comando_seguidos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update):
        return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)

    try:
        res = supabase.table("productos_seguidos").select("*").eq("activo", True).order("fecha_registro", desc=True).execute()
        items = res.data or []
    except Exception as e:
        await context.bot.send_message(chat_id=chat_id, text=f"🚨 Error consultando Supabase: {e}")
        return

    if not items:
        await context.bot.send_message(chat_id=chat_id, text="ℹ️ *No tienes productos en seguimiento actualmente.*", parse_mode="Markdown")
        return

    await context.bot.send_message(chat_id=chat_id, text=f"📌 <b>TUS PRODUCTOS EN SEGUIMIENTO ({len(items)}):</b>", parse_mode="HTML")

    for item in items:
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🗑️ Dejar de Seguir", callback_data=f"unfollow_{item['id']}")]])
        precio_val = item.get("precio_guardado")
        precio_txt = f"S/. {float(precio_val):.2f}" if precio_val else "No registrado"
        txt = (
            f"🎯 <b>{item.get('nombre_producto', 'Producto')}</b>\n"
            f"💰 <b>Precio Base:</b> {precio_txt}\n"
            f"🔑 <b>Clave Multitienda:</b> <code>{item.get('clave_busqueda', 'N/A')}</code>"
        )
        await context.bot.send_message(chat_id=chat_id, text=txt, reply_markup=keyboard, parse_mode="HTML")


async def ejecutar_escaneo(update: Update, context: ContextTypes.DEFAULT_TYPE, filtro: str):
    if not await es_usuario_valido(update):
        return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    filtro_limpio = filtro.replace("_", " ")

    # Ruta principal: GitHub Actions (0 RAM en Streamlit Cloud, nunca se corta)
    if github_configurado():
        ok, msg, url_actions = await asyncio.to_thread(disparar_workflow_github, filtro)
        if ok:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"🚀 <b>Escaneo lanzado en la nube [{filtro_limpio}]</b>\n\n{msg}\n🔗 <a href='{url_actions}'>Ver progreso en GitHub</a>",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        else:
            await context.bot.send_message(chat_id=chat_id, text=f"⚠️ No se pudo iniciar en GitHub Actions:\n{msg}")
        return

    # Respaldo local (solo si falta GITHUB_PAT), protegido con lock anti-colisión
    if _ESCANEO_LOCAL_LOCK.locked():
        await context.bot.send_message(chat_id=chat_id, text="⏳ Ya hay un escaneo corriendo localmente. Espera a que termine.")
        return

    async with _ESCANEO_LOCAL_LOCK:
        await context.bot.send_message(chat_id=chat_id, text=f"🔍 Escaneando filtro (local): *{filtro_limpio}*...", parse_mode="Markdown")
        try:
            resumen = await asyncio.to_thread(revisar_ofertas, filtro)
            await context.bot.send_message(chat_id=chat_id, text=f"✅ Escaneo [{filtro_limpio}] finalizado:\n\n{resumen}")
        except Exception as e:
            logger.error(f"Error escaneo local: {e}")
            await context.bot.send_message(chat_id=chat_id, text=f"🚨 Error en escaneo [{filtro_limpio}]: {e}")


async def menu_tiendas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update):
        return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)

    keyboard = []
    for i in range(0, len(TIENDAS), 2):
        fila = [InlineKeyboardButton(f"【 🏪 {TIENDAS[i]} 】", callback_data=f"run_{TIENDAS[i]}")]
        if i + 1 < len(TIENDAS):
            fila.append(InlineKeyboardButton(f"【 🏪 {TIENDAS[i + 1]} 】", callback_data=f"run_{TIENDAS[i + 1]}"))
        keyboard.append(fila)
    keyboard.append([InlineKeyboardButton("【 ⬅️ VOLVER AL MENÚ 】", callback_data="menu_start")])

    msg = await context.bot.send_message(chat_id=chat_id, text="🏢 <b>SELECCIONA UNA TIENDA:</b>", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="HTML")
    context.user_data["menu_message_id"] = msg.message_id


async def menu_categorias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update):
        return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)

    keyboard = []
    keys = list(CATEGORIAS_MAP.keys())
    for i in range(0, len(keys), 2):
        k1 = keys[i]
        fila = [InlineKeyboardButton(f"【 {CATEGORIAS_MAP[k1]} 】", callback_data=f"run_{k1}")]
        if i + 1 < len(keys):
            k2 = keys[i + 1]
            fila.append(InlineKeyboardButton(f"【 {CATEGORIAS_MAP[k2]} 】", callback_data=f"run_{k2}"))
        keyboard.append(fila)
    keyboard.append([InlineKeyboardButton("【 ⬅️ VOLVER AL MENÚ 】", callback_data="menu_start")])

    msg = await context.bot.send_message(chat_id=chat_id, text="🏷️ <b>SELECCIONA UNA CATEGORÍA:</b>", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="HTML")
    context.user_data["menu_message_id"] = msg.message_id


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update):
        return
    query = update.callback_query
    data = query.data

    if data == "menu_start":
        await query.answer()
        await comando_coby(update, context)
    elif data == "menu_tiendas":
        await query.answer()
        await menu_tiendas(update, context)
    elif data == "menu_categorias":
        await query.answer()
        await menu_categorias(update, context)
    elif data.startswith("run_"):
        filtro = data.replace("run_", "")
        await query.answer(f"Iniciando {filtro}...")
        await ejecutar_escaneo(update, context, filtro)

    elif data == "analizar_ia":
        texto_html = query.message.caption_html if query.message.caption else (query.message.text_html or "")
        texto_plano = query.message.caption or query.message.text or ""

        if "VEREDICTO IA" in texto_html:
            await query.answer("⚠️ Esta oferta ya fue analizada.", show_alert=True)
            return

        await query.answer("🧠 Analizando oferta e historial...", show_alert=False)

        historial_texto = ""
        try:
            nombre_busqueda = ""
            for l in texto_plano.split("\n"):
                if "Producto:" in l:
                    nombre_busqueda = l.replace("Producto:", "").strip()
                    break
            if not nombre_busqueda:
                nombre_busqueda = texto_plano[:30]

            res_historia = (
                supabase.table("historial_precios")
                .select("precio, fecha")
                .ilike("nombre_producto", f"%{nombre_busqueda[:20]}%")
                .order("fecha", desc=True)
                .limit(5)
                .execute()
            )
            registros = res_historia.data or []
            if registros:
                historial_texto = "\n".join(f"- S/. {r.get('precio')} ({r.get('fecha', 'Fecha pasada')})" for r in registros)
        except Exception:
            pass

        veredicto = await asyncio.to_thread(analizar_producto_con_gemini, texto_plano, historial_texto)

        try:
            if query.message.caption:
                limite_max = 1024
                nuevo_texto = f"{texto_html}\n\n{veredicto}"
                if len(nuevo_texto) > limite_max:
                    espacio = limite_max - len(veredicto) - 10
                    texto_cortado = texto_html[:espacio].rsplit("\n", 1)[0]
                    nuevo_texto = f"{texto_cortado}\n\n{veredicto}"
                await query.edit_message_caption(caption=nuevo_texto, parse_mode="HTML", reply_markup=query.message.reply_markup)
            else:
                await query.edit_message_text(
                    text=f"{texto_html}\n\n{veredicto}",
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_markup=query.message.reply_markup,
                )
        except Exception as e:
            if "Message is not modified" not in str(e):
                logger.error(f"Error IA: {e}")

    elif data == "seguir_producto":
        # Solo UN query.answer() al final para que Telegram sí muestre el popup con el precio
        texto_html = query.message.caption_html if query.message.caption else (query.message.text_html or "")
        texto_plano = query.message.caption or query.message.text or ""

        nombre_prod = ""
        for linea in texto_plano.split("\n"):
            if "Producto:" in linea:
                nombre_prod = linea.replace("Producto:", "").strip()
                break
        if not nombre_prod:
            nombre_prod = texto_plano.split("\n")[0][:80] if texto_plano else "Producto Desconocido"

        precio_prod = 0.0
        match_precio = re.search(r"S/\.?\s*([\d.,]+)", texto_plano)
        if match_precio:
            precio_prod = limpiar_precio_pnp(match_precio.group(1))

        link_producto = ""
        for entity in query.message.caption_entities or query.message.entities or []:
            if entity.type == "text_link" and entity.url:
                link_producto = entity.url
                break
        if not link_producto:
            urls = re.findall(r'https?://[^\s>"]+', texto_html or texto_plano)
            if urls:
                link_producto = urls[0]
        link_clean = link_producto.split("?")[0].split("#")[0].rstrip("/") if link_producto else ""

        clave_modelo = extraer_clave_modelo(nombre_prod)

        try:
            supabase.table("productos_seguidos").insert({
                "nombre_producto": nombre_prod[:120],
                "link_producto": link_clean,
                "clave_busqueda": clave_modelo,
                "precio_guardado": precio_prod if precio_prod > 0 else None,
                "activo": True,
            }).execute()

            txt_confirmacion = f"🎯 ¡Siguiendo: '{clave_modelo}'!\n"
            if precio_prod > 0:
                txt_confirmacion += f"💰 Precio base: S/. {precio_prod:.2f}\n"
            txt_confirmacion += "Te avisaremos si baja en esta o cualquier otra tienda."
            await query.answer(txt_confirmacion, show_alert=True)
        except Exception as e:
            err_str = str(e).lower()
            if "duplicate" in err_str or "unique" in err_str or "23505" in err_str:
                await query.answer("ℹ️ Este producto ya está en tu lista de seguimiento.", show_alert=True)
            else:
                logger.error(f"Error al seguir producto: {e}")
                await query.answer(f"🚨 Error: {str(e)[:120]}", show_alert=True)

    elif data.startswith("unfollow_"):
        prod_id = data.replace("unfollow_", "")
        try:
            supabase.table("productos_seguidos").delete().eq("id", prod_id).execute()
            await query.answer("🗑️ Producto eliminado de tu lista.", show_alert=True)
            await query.message.delete()
        except Exception as e:
            logger.error(f"Error al dejar de seguir: {e}")
            await query.answer(f"🚨 Error al eliminar: {str(e)[:120]}", show_alert=True)


def _adquirir_candado_instancia():
    """Evita que se ejecuten 2 procesos polling del mismo bot en Linux (error 409 Conflict)."""
    try:
        import fcntl
        lock_fp = open("/tmp/coby_telegram_bot.lock", "w")
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fp.write(str(os.getpid()))
        lock_fp.flush()
        return lock_fp
    except ImportError:
        return True
    except BlockingIOError:
        print("ℹ️ Ya existe otra instancia de telegram_bot.py activa. Saliendo.")
        sys.exit(0)


def main():
    token = os.environ.get("TELEGRAM_TOKEN")
    if not token:
        print("❌ Error: TELEGRAM_TOKEN no configurado.")
        return

    _lock = _adquirir_candado_instancia()
    app = ApplicationBuilder().token(token).build()

    app.add_handler(CommandHandler(["coby", "start"], comando_coby))
    app.add_handler(CommandHandler("itzel", comando_itzel))
    app.add_handler(CommandHandler(["pausados", "inactivos"], comando_pausados))
    app.add_handler(CommandHandler(["seguidos", "mis_seguidos"], comando_seguidos))
    app.add_handler(CommandHandler("tiendas", menu_tiendas))
    app.add_handler(CommandHandler("categorias", menu_categorias))
    app.add_handler(CommandHandler("forzar_todo", lambda u, c: ejecutar_escaneo(u, c, "TODOS")))

    for tienda in TIENDAS:
        app.add_handler(CommandHandler(f"tienda_{tienda.lower()}", lambda u, c, t=tienda: ejecutar_escaneo(u, c, t)))
    for cat in CATEGORIAS:
        app.add_handler(CommandHandler(f"cat_{cat.lower()}", lambda u, c, cat_val=cat: ejecutar_escaneo(u, c, cat_val)))

    app.add_handler(CallbackQueryHandler(button_handler))

    print("🤖 Bot de Telegram activo y escuchando...", flush=True)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
