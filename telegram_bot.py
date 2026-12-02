import os
import re
import html
import logging
import asyncio
import streamlit as st
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# Cargar automáticamente credenciales desde los secrets de Streamlit
try:
    if hasattr(st, "secrets"):
        for key, value in st.secrets.items():
            if isinstance(value, str):
                os.environ[key] = value
except Exception:
    pass

from config import supabase
from patrol import revisar_ofertas
from utils import analizar_producto_con_gemini, extraer_clave_modelo, limpiar_precio_pnp

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

ADMIN_IDS_RAW = os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_ADMIN_ID", "")
ADMINS_AUTORIZADOS = [aid.strip() for aid in ADMIN_IDS_RAW.split(",") if aid.strip()]


async def es_usuario_valido(update: Update) -> bool:
    if not ADMINS_AUTORIZADOS:
        return False
    chat_actual = str(update.effective_chat.id)
    return chat_actual in ADMINS_AUTORIZADOS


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


TIENDAS = [
    "ADIDAS", "CARSA", "COOLBOX", "CURACAO", "CYZONE", "EFE",
    "ESIKA", "ESTILOS", "FALABELLA", "FOOTLOOSE", "HIRAOKA", "JBL",
    "JUNTOZ", "LBEL", "NIKE", "OECHSLE", "PLATANITOS", "PLAZA_VEA",
    "PROMART", "RIPLEY", "SHOPSTAR", "THN", "TRIATHLON"
]

CATEGORIAS_MAP = {
    "PERFUMES": "🧪 PERFUMES", "ZAPATILLAS": "👟 ZAPATILLAS", "HERRAMIENTAS": "🛠️ HERRAMIENTAS", "POLOS": "👕 POLOS",
    "CASACAS": "🧥 CASACAS", "SHORTS": "🩳 SHORTS", "BUZOS": "👖 BUZOS",
    "MEDIAS": "🧦 MEDIAS", "AUDIFONOS": "🎧 AUDÍFONOS", "TV": "📺 TV",
    "PARLANTE": "🔊 PARLANTE", "BARRA_DE_SONIDO": "🎵 B. SONIDO", "CELULAR": "📱 CELULAR",
    "PC": "💻 PC / LAPTOP", "REFRIGERADORA": "❄️ REFRIGERADORA", "LAVADORA": "🧺 LAVADORA",
    "ELECTRODOMESTICOS": "🔌 ELECTRODOM.", "CAMPANA_EXTRACTORA": "💨 CAMPANA EXT.",
    "CAMA": "🛏️ CAMA", "OTROS": "📦 OTROS"
}

CATEGORIAS = list(CATEGORIAS_MAP.keys())


def obtener_teclado_inicio():
    keyboard = [
        [InlineKeyboardButton("【 🚀 FORZAR PATRULLAJE COMPLETO 】", callback_data="run_TODOS")],
        [InlineKeyboardButton("【 🏬 MENÚ DE TIENDAS 】", callback_data="menu_tiendas")],
        [InlineKeyboardButton("【 🏷️ MENÚ DE CATEGORÍAS 】", callback_data="menu_categorias")]
    ]
    return InlineKeyboardMarkup(keyboard)


async def comando_coby(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update): return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)

    msg = await context.bot.send_message(
        chat_id=chat_id,
        text="🤖 <b>CENTRAL DE CONTROL - COBY CAZADOR</b>\n\nSelecciona una opción para patrullar:",
        reply_markup=obtener_teclado_inicio(),
        parse_mode="HTML"
    )
    context.user_data["menu_message_id"] = msg.message_id


async def comando_itzel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update): return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)


async def comando_pausados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update): return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)

    try:
        res = supabase.table("radares").select("identificador, url, activo").eq("activo", False).execute()
        inactivos = res.data or []
    except Exception as e:
        await context.bot.send_message(chat_id=chat_id, text=f"🚨 Error consultando Supabase: `{e}`", parse_mode="Markdown")
        return

    cant = len(inactivos)
    if cant == 0:
        await context.bot.send_message(chat_id=chat_id, text="✅ *Todos los radares están activos.*", parse_mode="Markdown")
        return

    lineas = [f"• <b>{item.get('identificador', 'RADAR')}</b>\n  └ 🔗 <a href='{item.get('url', '#')}'>Ver URL</a>" for item in inactivos[:10]]
    mensaje = f"<b>⏸️ RADARES PAUSADOS ({cant})</b>\n\n" + "\n".join(lineas)
    await context.bot.send_message(chat_id=chat_id, text=mensaje, parse_mode="HTML", disable_web_page_preview=True)


async def comando_seguidos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update): return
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
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑️ Dejar de Seguir", callback_data=f"unfollow_{item['id']}")]
        ])
        precio_val = item.get('precio_guardado')
        precio_txt = f"S/. {float(precio_val):.2f}" if precio_val else "No registrado"

        txt = (
            f"🎯 <b>{item.get('nombre_producto', 'Producto')}</b>\n"
            f"💰 <b>Precio Base:</b> {precio_txt}\n"
            f"🔑 <b>Clave Multitienda:</b> <code>{item.get('clave_busqueda', 'N/A')}</code>"
        )
        await context.bot.send_message(chat_id=chat_id, text=txt, reply_markup=keyboard, parse_mode="HTML")


async def ejecutar_escaneo(update: Update, context: ContextTypes.DEFAULT_TYPE, filtro: str):
    if not await es_usuario_valido(update): return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)

    filtro_limpio = filtro.replace("_", " ")
    await context.bot.send_message(chat_id=chat_id, text=f"🔍 Escaneando filtro: *{filtro_limpio}*...", parse_mode="Markdown")

    try:
        resumen = await asyncio.to_thread(revisar_ofertas, filtro)
        await context.bot.send_message(chat_id=chat_id, text=f"✅ Escaneo [{filtro_limpio}] finalizado:\n\n{resumen}")
    except Exception as e:
        logger.error(f"Error escaneo: {e}")


async def menu_tiendas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update): return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)

    keyboard = []
    for i in range(0, len(TIENDAS), 2):
        fila = [InlineKeyboardButton(f"【 🏪 {TIENDAS[i]} 】", callback_data=f"run_{TIENDAS[i]}")]
        if i + 1 < len(TIENDAS):
            fila.append(InlineKeyboardButton(f"【 🏪 {TIENDAS[i+1]} 】", callback_data=f"run_{TIENDAS[i+1]}"))
        keyboard.append(fila)

    keyboard.append([InlineKeyboardButton("【 ⬅️ VOLVER AL MENÚ 】", callback_data="menu_start")])
    msg = await context.bot.send_message(chat_id=chat_id, text="🏢 <b>SELECCIONA UNA TIENDA:</b>", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="HTML")
    context.user_data["menu_message_id"] = msg.message_id


async def menu_categorias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update): return
    chat_id = update.effective_chat.id
    await borrar_mensaje_usuario(update)
    await borrar_menu_previo(context, chat_id)

    keyboard = []
    keys = list(CATEGORIAS_MAP.keys())
    for i in range(0, len(keys), 2):
        k1 = keys[i]
        fila = [InlineKeyboardButton(f"【 {CATEGORIAS_MAP[k1]} 】", callback_data=f"run_{k1}")]
        if i + 1 < len(keys):
            k2 = keys[i+1]
            fila.append(InlineKeyboardButton(f"【 {CATEGORIAS_MAP[k2]} 】", callback_data=f"run_{k2}"))
        keyboard.append(fila)

    keyboard.append([InlineKeyboardButton("【 ⬅️ VOLVER AL MENÚ 】", callback_data="menu_start")])
    msg = await context.bot.send_message(chat_id=chat_id, text="🏷️ <b>SELECCIONA UNA CATEGORÍA:</b>", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="HTML")
    context.user_data["menu_message_id"] = msg.message_id


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await es_usuario_valido(update): return
    query = update.callback_query
    data = query.data

    if data == "menu_start":
        await comando_coby(update, context)
    elif data == "menu_tiendas":
        await menu_tiendas(update, context)
    elif data == "menu_categorias":
        await menu_categorias(update, context)
    elif data.startswith("run_"):
        await ejecutar_escaneo(update, context, data.replace("run_", ""))

    elif data == "analizar_ia":
        await query.answer("🧠 Analizando oferta e historial...", show_alert=False)
        
        texto_html = query.message.caption_html if query.message.caption else (query.message.text_html or "")
        texto_plano = query.message.caption or query.message.text or ""

        if "VEREDICTO IA" in texto_html:
            await query.answer("⚠️ Esta oferta ya fue analizada.", show_alert=True)
            return

        historial_texto = ""
        try:
            lineas = texto_plano.split('\n')
            nombre_busqueda = ""
            for l in lineas:
                if "Producto:" in l:
                    nombre_busqueda = l.replace("Producto:", "").strip()
                    break
            
            if not nombre_busqueda:
                nombre_busqueda = texto_plano[:30]

            res_historia = supabase.table("historial_precios").select("precio, fecha").ilike("nombre_producto", f"%{nombre_busqueda[:20]}%").order("fecha", desc=True).limit(5).execute()
            registros = res_historia.data or []
            
            if registros:
                lineas_hist = [f"- S/. {r.get('precio')} ({r.get('fecha', 'Fecha pasada')})" for r in registros]
                historial_texto = "\n".join(lineas_hist)
        except Exception:
            pass

        veredicto = await asyncio.to_thread(analizar_producto_con_gemini, texto_plano, historial_texto)

        try:
            if query.message.caption:
                limite_max = 1024
                nuevo_texto = f"{texto_html}\n\n{veredicto}"
                
                if len(nuevo_texto) > limite_max:
                    espacio_disponible = limite_max - len(veredicto) - 10
                    texto_cortado = texto_html[:espacio_disponible].rsplit('\n', 1)[0]
                    nuevo_texto = f"{texto_cortado}\n\n{veredicto}"

                await query.edit_message_caption(
                    caption=nuevo_texto, 
                    parse_mode="HTML",
                    reply_markup=query.message.reply_markup
                )
            else:
                nuevo_texto = f"{texto_html}\n\n{veredicto}"
                await query.edit_message_text(
                    text=nuevo_texto, 
                    parse_mode="HTML", 
                    disable_web_page_preview=True,
                    reply_markup=query.message.reply_markup
                )
        except Exception as e:
            if "Message is not modified" in str(e):
                await query.answer("⚠️ Este análisis ya está en el mensaje.", show_alert=True)
            else:
                logger.error(f"Error IA: {e}")
                await query.answer(f"🚨 Error: {e}", show_alert=True)

    elif data == "seguir_producto":
        await query.answer("📌 Registrando producto para seguimiento multitienda...", show_alert=False)
        
        texto_html = query.message.caption_html if query.message.caption else (query.message.text_html or "")
        texto_plano = query.message.caption or query.message.text or ""

        # 1. Extraer nombre del producto
        nombre_prod = ""
        for linea in texto_plano.split('\n'):
            if "Producto:" in linea:
                nombre_prod = linea.replace("Producto:", "").strip()
                break
        
        if not nombre_prod:
            nombre_prod = texto_plano.split('\n')[0][:80] if texto_plano else "Producto Desconocido"

        # 2. Extraer precio directamente del texto usando Regex
        precio_prod = 0.0
        match_precio = re.search(r'S/\.?\s*([\d.,]+)', texto_plano)
        if match_precio:
            precio_prod = limpiar_precio_pnp(match_precio.group(1))

        # 3. Extraer URL de la oferta
        link_producto = ""
        entities = query.message.caption_entities or query.message.entities or []
        for entity in entities:
            if entity.type == "text_link" and entity.url:
                link_producto = entity.url
                break

        if not link_producto:
            urls = re.findall(r'https?://[^\s>"]+', texto_html or texto_plano)
            if urls:
                link_producto = urls[0]

        link_clean = link_producto.split('?')[0].split('#')[0].rstrip('/') if link_producto else ""

        # 4. Extraer clave del modelo simplificado
        clave_modelo = extraer_clave_modelo(nombre_prod)

        try:
            supabase.table("productos_seguidos").insert({
                "nombre_producto": nombre_prod[:120],
                "link_producto": link_clean,
                "clave_busqueda": clave_modelo,
                "precio_guardado": precio_prod if precio_prod > 0 else None,
                "activo": True
            }).execute()

            txt_confirmacion = f"🎯 ¡Siguiendo modelo: '{clave_modelo}'!\n"
            if precio_prod > 0:
                txt_confirmacion += f"💰 Precio base registrado: S/. {precio_prod:.2f}\n"
            txt_confirmacion += "Te avisaremos si baja en esta o CUALQUIER otra tienda."

            await query.answer(txt_confirmacion, show_alert=True)
        except Exception as e:
            err_str = str(e).lower()
            if "duplicate" in err_str or "unique" in err_str or "23505" in err_str:
                await query.answer("ℹ️ Este producto ya está registrado en tu lista de seguimiento.", show_alert=True)
            else:
                logger.error(f"Error al seguir producto: {e}")
                await query.answer(f"🚨 Error al guardar en Supabase: {e}", show_alert=True)

    elif data.startswith("unfollow_"):
        prod_id = data.replace("unfollow_", "")
        try:
            supabase.table("productos_seguidos").delete().eq("id", prod_id).execute()
            await query.answer("🗑️ Producto eliminado de tu lista de seguimiento.", show_alert=True)
            await query.message.delete()
        except Exception as e:
            logger.error(f"Error al dejar de seguir: {e}")
            await query.answer(f"🚨 Error al eliminar: {e}", show_alert=True)


def main():
    token = os.environ.get("TELEGRAM_TOKEN")
    if not token:
        print("❌ Error: TELEGRAM_TOKEN no configurado.")
        return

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

    print("🤖 Bot de Telegram activo y escuchando...")
    app.run_polling()


if __name__ == "__main__":
    main()
