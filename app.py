import os
import sys
import time
import json
import subprocess
import pandas as pd
import requests
import streamlit as st
from supabase import create_client, Client

from patrol import revisar_ofertas
from health_monitor import renderizar_dashboard_salud
from scrapers import escanear_tienda
from github_trigger import github_configurado, disparar_workflow_github, obtener_ultimas_ejecuciones

st.set_page_config(page_title="COBY EL CAZADOR", layout="wide")

# Cargar secretos en entorno
for secret_key, value in st.secrets.items():
    if isinstance(value, str) and secret_key not in os.environ:
        os.environ[secret_key] = value


@st.cache_resource
def iniciar_bot_telegram_en_la_nube():
    """Inicia el bot una sola vez con COBY_CLI_MODE=1 y sin duplicar procesos."""
    if not os.environ.get("TELEGRAM_TOKEN"):
        return None
    try:
        import psutil
        for proc in psutil.process_iter(["cmdline"]):
            try:
                cmd = proc.info.get("cmdline")
                if cmd and any("telegram_bot.py" in arg for arg in cmd):
                    return None
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
    except Exception:
        pass

    try:
        env_bot = dict(os.environ)
        env_bot["COBY_CLI_MODE"] = "1"
        env_bot["PYTHONUNBUFFERED"] = "1"
        return subprocess.Popen([sys.executable, "telegram_bot.py"], env=env_bot)
    except Exception as ex_bot:
        st.error(f"Error iniciando bot de Telegram: {ex_bot}")
        return None


iniciar_bot_telegram_en_la_nube()

SUPABASE_URL = st.secrets.get("SUPABASE_URL", "")
SUPABASE_KEY = st.secrets.get("SUPABASE_KEY", "")


@st.cache_resource
def init_supabase() -> Client:
    return create_client(SUPABASE_URL, SUPABASE_KEY)


supabase = init_supabase()


@st.cache_data(ttl=300, show_spinner=False)
def obtener_tiendas_dinamicas():
    tiendas_base = [
        "GENERAL", "ADIDAS", "CARSA", "COOLBOX", "CURACAO", "CYZONE", "EFE",
        "ESIKA", "ESTILOS", "FALABELLA", "FOOTLOOSE", "HIRAOKA", "HM", "JBL",
        "JUNTOZ", "LBEL", "MARATHON", "METRO", "NATURA", "NIKE", "OECHSLE",
        "PLATANITOS", "PLAZA_VEA", "PROMART", "PUMA", "RIPLEY", "SAMSUNG",
        "SHOPSTAR", "THN", "TOTTUS", "TRIATHLON",
    ]
    try:
        res = supabase.table("radares").select("identificador").execute()
        if res.data:
            for item in res.data:
                ident = item.get("identificador", "")
                tnd = ident.split("-")[0].upper().strip() if ident else ""
                if tnd and tnd not in tiendas_base:
                    tiendas_base.append(tnd)
    except Exception:
        pass
    return sorted(set(tiendas_base))


@st.cache_data(ttl=120, show_spinner=False)
def cargar_ofertas_dashboard(f_activo: str, limit: int = 800):
    query = (
        supabase.table("historial_precios")
        .select("identificador, nombre_producto, precio, precio_regular, imagen_producto, link_producto, fecha")
        .order("fecha", desc=True)
    )
    if f_activo == "PERFUMES": query = query.ilike("identificador", "%PERFUME%")
    elif f_activo == "ZAPATILLAS": query = query.or_("identificador.ilike.%ZAPATILLA%,identificador.ilike.%CALZADO%")
    elif f_activo == "HERRAMIENTAS": query = query.ilike("identificador", "%HERRAMIENTA%")
    elif f_activo == "POLOS": query = query.ilike("identificador", "%POLO%")
    elif f_activo == "CASACAS": query = query.or_("identificador.ilike.%CASACA%,identificador.ilike.%POLERA%")
    elif f_activo == "SHORTS": query = query.ilike("identificador", "%SHORT%")
    elif f_activo == "BUZOS": query = query.or_("identificador.ilike.%BUZO%,identificador.ilike.%PANTALON%")
    elif f_activo == "MEDIAS": query = query.ilike("identificador", "%MEDIAS%")
    elif f_activo == "AUDIFONOS": query = query.ilike("identificador", "%AUDIFONO%")
    elif f_activo == "TV": query = query.or_("identificador.ilike.%TV%,identificador.ilike.%SMART%")
    elif f_activo == "PARLANTE": query = query.or_("identificador.ilike.%PARLANTE%,identificador.ilike.%SPEAKER%")
    elif f_activo == "BARRA DE SONIDO": query = query.or_("identificador.ilike.%BARRA%,identificador.ilike.%SOUNDBAR%")
    elif f_activo == "CELULAR": query = query.or_("identificador.ilike.%CELULAR%,identificador.ilike.%PHONE%")
    elif f_activo == "PC": query = query.or_("identificador.ilike.%PC%,identificador.ilike.%LAPTOP%")
    elif f_activo == "REFRIGERADORA": query = query.or_("identificador.ilike.%REFRIGERADORA%,identificador.ilike.%REFRIG%")
    elif f_activo == "LAVADORA": query = query.or_("identificador.ilike.%LAVADORA%,identificador.ilike.%LAVADO%")
    elif f_activo == "ELECTRODOMESTICOS": query = query.ilike("identificador", "%ELECTRO%")
    elif f_activo == "CAMA": query = query.or_("identificador.ilike.%CAMA%,identificador.ilike.%COLCHON%")
    elif f_activo == "CAMPANA EXTRACTORA": query = query.or_("identificador.ilike.%CAMPANA%,identificador.ilike.%EXTRACTORA%")
    elif f_activo == "OTROS": query = query.ilike("identificador", "%OTROS%")

    res = query.limit(limit).execute()
    return res.data or []


@st.cache_data(ttl=60, show_spinner=False)
def cargar_radares():
    res = supabase.table("radares").select("*").order("id", desc=True).execute()
    return res.data or []


@st.cache_data(ttl=60, show_spinner=False)
def cargar_health_checks():
    res = supabase.table("health_checks").select("*").order("fallos_consecutivos", desc=True).execute()
    return res.data or []


st.sidebar.markdown("## 🧠 COBY & GEMINI")
st.sidebar.caption("🚀 _Central de Ofertas Automatizada_")
st.sidebar.write("---")

menu = st.sidebar.radio("Sección:", [
    "📈 Ver Dashboard / Ofertas",
    "📌 Mis Productos Seguidos (VIP)",
    "🎟️ Cupones de Descuento",
    "🏥 Salud de Scrapers (Health Check)",
    "🛠️ Configurar Radares y URLs",
    "💥 Forzar Escaneo Intensivo",
    "📊 Métricas visuales de Health Check (Gráficos)",
    "🧪 Validador de Radares (\"Probar URL\")",
    "🔍 Diagnóstico de Bajas de Precio",
])

defaults = {
    "mod_id": None,
    "mod_tienda": "ADIDAS",
    "mod_cat": "Zapatillas",
    "mod_nombre": "",
    "mod_url": "",
    "mod_talla": "Todas",
    "mod_precio": 100,
    "filtro_activo": "TODOS",
    "scraper_result": None,
}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v


def _boton_filtro(etiqueta, valor):
    activo = st.session_state.filtro_activo == valor
    if st.button(etiqueta, use_container_width=True, type="primary" if activo else "secondary", key=f"flt_{valor}"):
        st.session_state.filtro_activo = valor
        st.rerun()


def botonera_independiente():
    st.write("### 🔍 Filtrar Patrullaje por Categoría:")
    st.write("**Básicos:**")
    c1, c2, c3, c4, c5 = st.columns(5)
    with c1: _boton_filtro("🌐 TODOS", "TODOS")
    with c2: _boton_filtro("🧪 PERFUMES", "PERFUMES")
    with c3: _boton_filtro("👟 ZAPATILLAS", "ZAPATILLAS")
    with c4: _boton_filtro("🛠️ HERRAMIENTAS", "HERRAMIENTAS")
    with c5: _boton_filtro("📦 OTROS", "OTROS")

    st.write("**Ropa:**")
    r1, r2, r3, r4, r5 = st.columns(5)
    with r1: _boton_filtro("👕 POLOS", "POLOS")
    with r2: _boton_filtro("🧥 CASACAS", "CASACAS")
    with r3: _boton_filtro("🩳 SHORTS", "SHORTS")
    with r4: _boton_filtro("👖 BUZOS", "BUZOS")
    with r5: _boton_filtro("🧦 MEDIAS", "MEDIAS")

    st.write("**Audio, Video y Gadgets:**")
    t1, t2, t3, t4, t5 = st.columns(5)
    with t1: _boton_filtro("🎧 AUDÍFONOS", "AUDIFONOS")
    with t2: _boton_filtro("📺 TV", "TV")
    with t3: _boton_filtro("🔊 PARLANTE", "PARLANTE")
    with t4: _boton_filtro("🎵 B. SONIDO", "BARRA DE SONIDO")
    with t5: _boton_filtro("📱 CELULAR", "CELULAR")

    st.write("**Hogar y Electrodomésticos:**")
    h1, h2, h3, h4, h5, h6 = st.columns(6)
    with h1: _boton_filtro("💻 PC / LAPTOP", "PC")
    with h2: _boton_filtro("❄️ REFRIGERADORA", "REFRIGERADORA")
    with h3: _boton_filtro("🧺 LAVADORA", "LAVADORA")
    with h4: _boton_filtro("🔌 ELECTRODOM.", "ELECTRODOMESTICOS")
    with h5: _boton_filtro("🛏️ CAMA", "CAMA")
    with h6: _boton_filtro("💨 CAMPANA", "CAMPANA EXTRACTORA")

    st.info(f"📍 **Filtro seleccionado actualmente:** `{st.session_state.filtro_activo}`")


# ---------------------------
# Dashboard / Ofertas
# ---------------------------
if menu == "📈 Ver Dashboard / Ofertas":
    col_t, col_r = st.columns([5, 1])
    with col_t:
        st.title("🕵️‍♂️ Central de Ofertas Activas")
    with col_r:
        if st.button("🔄 Actualizar", use_container_width=True):
            cargar_ofertas_dashboard.clear()
            st.rerun()

    with st.sidebar.expander("🧪 Verificar Bot de Telegram"):
        if st.button("🔔 Ejecutar Alerta de Prueba"):
            t_tok = st.secrets.get("TELEGRAM_TOKEN")
            t_cid = st.secrets.get("TELEGRAM_CHAT_ID")
            if not t_tok or not t_cid:
                st.error("Faltan credenciales.")
            else:
                test_body = "<b>🤖 COMPROBACIÓN CENTRAL:</b>\n\nEl Bot de Telegram se ha enlazado exitosamente."
                img_demo = "https://images.unsplash.com/photo-1542291026-7eec264c27ff"
                test_url = f"https://api.telegram.org/bot{t_tok}/sendPhoto"
                try:
                    requests.post(
                        test_url,
                        json={
                            "chat_id": t_cid,
                            "photo": img_demo,
                            "caption": f"{test_body}\n\n👉 <a href='https://google.com.pe'><b>¡ENLACE!</b></a>",
                            "parse_mode": "HTML",
                        },
                        timeout=10,
                    )
                    st.success("¡Mensaje enviado con éxito!")
                except Exception as ex_t:
                    st.error(f"Fallo: {ex_t}")

    botonera_independiente()
    st.write("---")

    lista_dashboard = []
    try:
        rows = cargar_ofertas_dashboard(st.session_state.filtro_activo)
        proc_urls = set()
        for reg in rows:
            precio_venta = float(reg.get("precio") or 0.0)
            if precio_venta <= 0:
                continue
            link_p = str(reg.get("link_producto") or "").strip()
            if not link_p or link_p in proc_urls:
                continue
            proc_urls.add(link_p)

            id_p = str(reg.get("identificador") or "").strip().upper()
            parts = id_p.split("-")
            tnd_txt = parts[0].upper() if parts else "GENERAL"
            raw_nombre = reg.get("nombre_producto")
            if raw_nombre and str(raw_nombre).strip() and str(raw_nombre).lower() != "none":
                prd_txt = str(raw_nombre).strip().title()
            elif len(parts) >= 4:
                prd_txt = "-".join(parts[2:-1]).replace("_", " ").title()
            else:
                prd_txt = id_p.replace("_", " ").title()

            precio_regular = float(reg.get("precio_regular") or precio_venta)
            lista_dashboard.append({
                "Tienda": tnd_txt,
                "Nombre del Producto": prd_txt,
                "Imagen del Producto": reg.get("imagen_producto") or "",
                "Precio Real": precio_regular,
                "Precio de Venta": precio_venta,
                "Descuento": max(0.0, precio_regular - precio_venta),
                "Fecha Scan": reg.get("fecha", ""),
                "Link": link_p,
            })
    except Exception as e:
        st.warning(f"Sincronizando: {e}")

    if lista_dashboard:
        df_dash = pd.DataFrame(lista_dashboard)
        st.dataframe(
            df_dash,
            column_config={
                "Tienda": "🏪 Tienda",
                "Nombre del Producto": "📦 Nombre del Producto",
                "Imagen del Producto": st.column_config.ImageColumn("🖼️ Vista"),
                "Precio Real": st.column_config.NumberColumn("💰 Precio Real", format="S/. %.2f"),
                "Precio de Venta": st.column_config.NumberColumn("🏷️ Precio de Venta", format="S/. %.2f"),
                "Descuento": st.column_config.NumberColumn("📉 Descuento", format="S/. %.2f"),
                "Fecha Scan": "📅 Fecha Scan",
                "Link": st.column_config.LinkColumn("🛒 Enlace", display_text="Ver"),
            },
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("No hay ofertas registradas en este rango.")

# ---------------------------
# Mis Productos Seguidos (VIP)
# ---------------------------
elif menu == "📌 Mis Productos Seguidos (VIP)":
    st.title("📌 Mis Productos en Seguimiento Personalizado (VIP)")
    st.caption("Lista de artículos monitoreados. Si bajan de precio o aparecen más baratos en cualquier tienda, recibirás una Alerta VIP en Telegram.")
    st.write("---")

    try:
        res_seg = supabase.table("productos_seguidos").select("*").eq("activo", True).order("fecha_registro", desc=True).execute()
        items_seguidos = res_seg.data or []
        if items_seguidos:
            st.subheader(f"📋 Productos en Rastreo Multitienda ({len(items_seguidos)})")
            for item in items_seguidos:
                with st.container(border=True):
                    col_info, col_del = st.columns([5, 1])
                    with col_info:
                        st.markdown(f"🎯 **{item.get('nombre_producto', 'Producto sin nombre')}**")
                        precio_base = item.get("precio_guardado")
                        precio_txt = f"S/. {float(precio_base):.2f}" if precio_base else "No registrado"
                        st.caption(f"💰 **Precio Base VIP:** `{precio_txt}` | 🔑 **Clave:** `{item.get('clave_busqueda', 'N/A')}`")
                        if item.get("link_producto"):
                            st.caption(f"🔗 [Ver Enlace Registrado]({item['link_producto']})")
                        st.caption(f"📅 **Registrado:** {item.get('fecha_registro', 'N/A')}")
                    with col_del:
                        if st.button("🗑️ Eliminar", key=f"del_seg_{item['id']}", use_container_width=True):
                            supabase.table("productos_seguidos").delete().eq("id", item["id"]).execute()
                            st.success("Producto eliminado del seguimiento.")
                            time.sleep(0.6)
                            st.rerun()
        else:
            st.info("ℹ️ No estás siguiendo ningún producto actualmente. Pulsa **'📌 Seguir Producto'** en Telegram para agregarlo.")
    except Exception as e_seg:
        st.error(f"🚨 Error cargando productos seguidos: {e_seg}")

# ---------------------------
# Cupones de Descuento
# ---------------------------
elif menu == "🎟️ Cupones de Descuento":
    st.title("🎟️ Cupones y Códigos de Descuento Activos")
    st.caption("⚡ _Central de códigos promocionales recopilados automáticamente._")
    st.write("---")

    col_c1, col_c2 = st.columns([3, 1])
    with col_c1:
        st.subheader("📋 Lista de Cupones Vigentes por Tienda")
    with col_c2:
        if st.button("🔍 BUSCAR NUEVOS CUPONES AHORA", type="primary", use_container_width=True):
            with st.spinner("🤖 Escaneando la web..."):
                try:
                    from scrapers_cupones import ejecutar_escaneo_cupones_web
                    ejecutar_escaneo_cupones_web()
                    st.success("¡Escaneo finalizado!")
                    time.sleep(0.8)
                    st.rerun()
                except Exception as ex_c:
                    st.error(f"Error al rastrear cupones: {ex_c}")

    st.write("")
    try:
        res_cup = supabase.table("cupones").select("tienda, codigo, descripcion, origen, fecha_registro").eq("activo", True).order("fecha_registro", desc=True).execute()
        if res_cup.data:
            df_cupones = pd.DataFrame(res_cup.data)[["tienda", "codigo", "descripcion", "origen", "fecha_registro"]].copy()
            df_cupones.columns = ["Tienda", "Código", "Descripción / Beneficio", "Origen", "Fecha de Registro"]
            st.dataframe(df_cupones, hide_index=True, use_container_width=True)
        else:
            st.info("No hay cupones activos registrados por el momento.")
    except Exception as err_c:
        st.error(f"Error cargando cupones: {err_c}")

# ---------------------------
# Panel de Salud (Health Check)
# ---------------------------
elif menu == "🏥 Salud de Scrapers (Health Check)":
    renderizar_dashboard_salud(supabase)

# ---------------------------
# Panel de Gestión
# ---------------------------
elif menu == "🛠️ Configurar Radares y URLs":
    st.title("🛠️ Panel de Gestión de Enlaces")
    radares_lista = []
    try:
        radares_lista = cargar_radares()
        if radares_lista:
            totales = len(radares_lista)
            activos = sum(1 for r in radares_lista if r.get("activo", True) is not False)
            pausados = totales - activos
            m1, m2, m3 = st.columns(3)
            m1.metric("📊 Total Radares Registrados", totales)
            m2.metric("🟢 Radares En Servicio", activos)
            m3.metric("🔴 Radares Pausados / Inactivos", pausados)
            if pausados > 0:
                with st.expander("👁️ Ver lista de URLs deshabilitadas", expanded=False):
                    for r in radares_lista:
                        if r.get("activo") is False:
                            st.write(f"🔴 **{r.get('identificador')}** ➔ `{r.get('url')}`")
        st.write("---")
    except Exception:
        pass

    lista_tiendas = obtener_tiendas_dinamicas()
    cats_form = [
        "Perfumes", "Zapatillas", "Herramientas", "Ropa (Medias)", "Ropa (Polos)",
        "Ropa (Casacas/Poleras)", "Ropa (Shorts)", "Ropa (Buzos)", "Audifonos", "TV",
        "Parlante", "Barra de sonido", "Celular", "PC / Laptop", "Refrigeradora",
        "Lavadora", "Electrodomesticos", "Campana Extractora", "Cama", "Otros",
    ]

    with st.container(border=True):
        col_tit, col_canc = st.columns([6, 1])
        with col_tit:
            st.markdown("### ✏️ Modificando Radar" if st.session_state.mod_id is not None else "### 📝 Registrar Nuevo Radar Activo")
        with col_canc:
            if st.session_state.mod_id is not None and st.button("❌ CANCELAR"):
                st.session_state.mod_id = None
                st.session_state.mod_tienda = "ADIDAS"
                st.session_state.mod_cat = "Zapatillas"
                st.session_state.mod_nombre = ""
                st.session_state.mod_url = ""
                st.session_state.mod_talla = "Todas"
                st.session_state.mod_precio = 100
                st.rerun()

        c1, c2, c3 = st.columns(3)
        with c1:
            idx_t = lista_tiendas.index(st.session_state.mod_tienda) if st.session_state.mod_tienda in lista_tiendas else 0
            tienda_sel = st.selectbox("Tienda Sugerida", lista_tiendas, index=idx_t)
            tienda_man = st.text_input("✍️ O Nueva Tienda", "").strip().upper()
            t_final = tienda_man if tienda_man else tienda_sel
            idx_c = cats_form.index(st.session_state.mod_cat) if st.session_state.mod_cat in cats_form else 0
            cat_menu = st.selectbox("Categoría Sugerida", cats_form, index=idx_c)
            cat_man = st.text_input("✍️ O Nueva Categoría", "").strip().upper()
        with c2:
            nombre = st.text_input("Nombre descriptivo", value=st.session_state.mod_nombre)
            url = st.text_input("URL completa", value=st.session_state.mod_url)
        with c3:
            talla = st.text_input("Talla / Detalle", value=st.session_state.mod_talla)
            precio_max = st.number_input("Precio máximo (S/.)", value=int(st.session_state.mod_precio), min_value=1)

        if st.button("💾 GUARDAR CAMBIOS EN LA NUBE", type="primary", use_container_width=True):
            if cat_man:
                cat_final = cat_man.replace(" ", "_").upper()
            else:
                cl = cat_menu.lower()
                cat_map = {
                    "medias": "ROPA_MEDIAS", "polos": "ROPA_POLOS", "casacas": "ROPA_CASACAS",
                    "poleras": "ROPA_CASACAS", "shorts": "ROPA_SHORTS", "buzos": "ROPA_BUZOS",
                    "perfume": "PERFUMES", "zapatilla": "ZAPATILLAS", "herramienta": "HERRAMIENTAS",
                    "audifono": "AUDIFONOS", "tv": "TV", "parlante": "PARLANTE",
                    "barra": "BARRA_DE_SONIDO", "celular": "CELULAR", "pc": "PC",
                    "laptop": "PC", "refrigeradora": "REFRIGERADORA", "lavadora": "LAVADORA",
                    "electro": "ELECTRODOMESTICOS", "campana": "CAMPANA_EXTRACTORA",
                    "extractora": "CAMPANA_EXTRACTORA", "cama": "CAMA", "colchon": "CAMA",
                }
                cat_final = next((val for key, val in cat_map.items() if key in cl), "OTROS")

            nuevo_id = f"{t_final.replace(' ', '_')}-{cat_final}-{nombre.replace(' ', '_').upper()}-{talla.replace(' ', '_').upper()}"
            try:
                if st.session_state.mod_id is not None:
                    supabase.table("radares").update({"url": url.strip(), "precio_max": precio_max, "identificador": nuevo_id}).eq("id", st.session_state.mod_id).execute()
                else:
                    supabase.table("radares").insert({"url": url.strip(), "precio_max": precio_max, "identificador": nuevo_id, "activo": True}).execute()
                cargar_radares.clear()
                obtener_tiendas_dinamicas.clear()
                st.session_state.mod_id = None
                st.session_state.mod_nombre, st.session_state.mod_url = "", ""
                st.rerun()
            except Exception as e:
                st.error(f"Error: {e}")

    st.write("---")

    if radares_lista:
        radares_por_tienda = {}
        for item in radares_lista:
            parts = str(item.get("identificador") or "").split("-")
            tienda_nombre = parts[0].upper().strip() if parts and parts[0] else "OTRAS"
            radares_por_tienda.setdefault(tienda_nombre, []).append((item, parts))

        for tienda_nombre in sorted(radares_por_tienda.keys()):
            items_tienda = radares_por_tienda[tienda_nombre]
            cant = len(items_tienda)
            with st.expander(f"🏪 **{tienda_nombre}** ({cant} radar{'es' if cant > 1 else ''})", expanded=False):
                for index, (item, parts) in enumerate(items_tienda):
                    es_activo = item.get("activo", True) is not False
                    with st.container(border=True):
                        col_info, col_toggle, col_mod, col_del = st.columns([5.5, 1.5, 1.5, 1.5])
                        p_tienda = parts[0] if parts else "OTRAS"
                        p_cat = parts[1].replace("_", " ") if len(parts) > 1 else "GENERAL"
                        p_tag = parts[2] if len(parts) > 2 else "N/A"
                        p_talla = parts[3] if len(parts) > 3 else "Todas"
                        indicador = "🟢 **[ACTIVO]**" if es_activo else "🔴 **[INACTIVO]**"

                        with col_info:
                            st.markdown(f"**{index + 1}. 🌐 [{p_tienda}]** {indicador} | #{p_cat} | Etiqueta: `{p_tag}` | **Tope: S/. {item.get('precio_max', 0):.2f}**")
                            st.caption(f"🔗 **URL:** {item.get('url', '')}")
                        with col_toggle:
                            if st.button("⏸️ Pausar" if es_activo else "▶️ Activar", key=f"t_{item['id']}", use_container_width=True):
                                supabase.table("radares").update({"activo": not es_activo}).eq("id", item["id"]).execute()
                                cargar_radares.clear()
                                st.rerun()
                        with col_mod:
                            if st.button("📝 Modificar", key=f"m_{item['id']}", use_container_width=True):
                                st.session_state.mod_id = item["id"]
                                st.session_state.mod_tienda = p_tienda
                                st.session_state.mod_cat = p_cat.title()
                                st.session_state.mod_nombre = p_tag
                                st.session_state.mod_talla = p_talla
                                st.session_state.mod_url = item.get("url", "")
                                st.session_state.mod_precio = item.get("precio_max", 100)
                                st.rerun()
                        with col_del:
                            if st.button("🗑️ Eliminar", key=f"d_{item['id']}", use_container_width=True):
                                supabase.table("radares").delete().eq("id", item["id"]).execute()
                                cargar_radares.clear()
                                st.rerun()

# ---------------------------
# Forzar Escaneo Intensivo (NO SE BLOQUEA NI SE CANCELA AL CERRAR LA APP)
# ---------------------------
elif menu == "💥 Forzar Escaneo Intensivo":
    st.title("💥 Módulo de Patrullaje en la Nube")
    st.caption("Al lanzar el escaneo en GitHub Actions, **puedes bloquear el celular o cambiar de app sin que se cancele**.")
    botonera_independiente()
    st.write("---")

    target = st.session_state.get("filtro_activo", "TODOS")
    filtro_workflow = target.replace(" ", "_")

    if github_configurado():
        if st.button(f"🚀 LANZAR ESCANEO [{target}] EN GITHUB ACTIONS (SIN BLOQUEO)", type="primary", use_container_width=True):
            with st.spinner("Enviando orden a GitHub Actions..."):
                ok, msg, url_actions = disparar_workflow_github(filtro_workflow)
            if ok:
                st.success(f"✅ {msg}")
                st.markdown(f"👉 [**Ver ejecución en vivo en GitHub Actions**]({url_actions})")
            else:
                st.error(f"❌ {msg}")

        with st.expander("📡 Ver últimas ejecuciones en la nube", expanded=True):
            runs = obtener_ultimas_ejecuciones(5)
            if runs:
                for r in runs:
                    est = r.get("estado")
                    res = r.get("resultado")
                    icono = "🟡" if est in ("queued", "in_progress") else ("🟢" if res == "success" else "🔴")
                    st.write(f"{icono} **{r.get('estado')} / {r.get('resultado') or 'en curso'}** · `{r.get('evento')}` · {str(r.get('inicio', ''))[:19].replace('T', ' ')} UTC · [Abrir]({r.get('url')})")
            else:
                st.caption("Sin datos recientes o aún no se han ejecutado workflows.")
    else:
        st.warning(
            "⚠️ **Aún falta el secret `GITHUB_PAT`** para que el escaneo corra en segundo plano y no se corte al bloquear tu celular. "
            "Mientras tanto puedes usar el botón de ejecución local de abajo (manteniendo la pantalla encendida)."
        )

    with st.expander("⚙️ Ejecutar aquí mismo (local, solo recomendado para filtros cortos)", expanded=not github_configurado()):
        if st.button("Iniciar Barrido Local (puede cancelarse si cierras la pestaña)", use_container_width=True):
            with st.status(f"🕵️‍♂️ Patrullando objetivo: '{target}'...", expanded=True) as status:
                try:
                    result_msg = revisar_ofertas(target)
                    st.session_state.scraper_result = {"resumen": result_msg, "status": "ok"}
                    cargar_ofertas_dashboard.clear()
                    status.update(label="✅ ¡Patrullaje finalizado!", state="complete", expanded=False)
                except Exception as e:
                    st.session_state.scraper_result = {"error": str(e), "status": "error"}
                    status.update(label=f"❌ Error: {e}", state="error", expanded=True)

    raw_res = st.session_state.get("scraper_result")
    if raw_res:
        if raw_res.get("status") == "error":
            st.error(f"❌ **Falló el escaneo:** {raw_res.get('error')}")
        else:
            st.success(f"📋 **Resumen:** {raw_res.get('resumen')}")

    st.write("---")
    st.subheader("📊 Reporte de Ofertas Registradas")
    try:
        rows_rep = cargar_ofertas_dashboard(target, limit=100)
        reporte_items, vistos_ui = [], set()
        for reg in rows_rep:
            p_o = float(reg.get("precio") or 0.0)
            p_r = float(reg.get("precio_regular") or p_o)
            link_p = str(reg.get("link_producto") or "").strip()
            if not link_p or link_p in vistos_ui or p_o <= 0:
                continue
            vistos_ui.add(link_p)
            id_p = str(reg.get("identificador") or "").upper()
            parts = id_p.split("-")
            tienda = parts[0] if parts else "GENERAL"
            raw_nombre = reg.get("nombre_producto")
            nombre_prod = str(raw_nombre).strip().title() if raw_nombre and str(raw_nombre).lower() != "none" else id_p.replace("_", " ").title()
            reporte_items.append({
                "Tienda": tienda, "Producto": nombre_prod, "Vista": reg.get("imagen_producto") or "",
                "Precio Regular": p_r, "Precio Oferta": p_o, "Ahorro": max(0.0, p_r - p_o),
                "Fecha": reg.get("fecha", ""), "Link": link_p,
            })

        if reporte_items:
            modo_vista = st.radio(
                "👁️ Formato de visualización:",
                ["🖼️ Tarjetas Grandes (Ampliable al hacer clic)", "📊 Tabla Compacta"],
                horizontal=True,
            )
            if "Tarjetas" in modo_vista:
                cols = st.columns(3)
                for idx, item in enumerate(reporte_items[:60]):
                    with cols[idx % 3]:
                        with st.container(border=True):
                            if item["Vista"]:
                                st.image(item["Vista"], use_container_width=True)
                            else:
                                st.caption("📷 Sin vista previa")
                            st.markdown(f"**🏪 {item['Tienda']}**")
                            st.markdown(f"**{item['Producto']}**")
                            st.markdown(f"🏷️ **Precio Oferta:** `S/. {item['Precio Oferta']:.2f}`")
                            if item["Ahorro"] > 0:
                                st.caption(f"~~Antes: S/. {item['Precio Regular']:.2f}~~ | 📉 Ahorro: S/. {item['Ahorro']:.2f}")
                            st.markdown(f"🛒 [**IR A LA OFERTA**]({item['Link']})")
            else:
                st.dataframe(pd.DataFrame(reporte_items), hide_index=True, use_container_width=True)
        else:
            st.info("No hay registros almacenados para esta categoría.")
    except Exception as err_rep:
        st.error(f"Error cargando catálogo: {err_rep}")

# ---------------------------
# Métricas Visuales de Health Check (Gráficos)
# ---------------------------
elif menu == "📊 Métricas visuales de Health Check (Gráficos)":
    st.title("📊 Monitor Visual de Salud de Scrapers")
    st.caption("Estado actual, historial de fallos y rendimiento de extracción por tienda.")
    st.write("---")

    try:
        data = cargar_health_checks()
        if not data:
            st.info("ℹ️ No hay registros almacenados en 'health_checks'.")
        else:
            df_salud = pd.DataFrame(data)
            if "ultimo_error" not in df_salud.columns:
                df_salud["ultimo_error"] = "Sin errores registrados"
            else:
                df_salud["ultimo_error"] = df_salud["ultimo_error"].fillna("Sin errores registrados")

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Tiendas Monitoreadas", f"{len(df_salud)}")
            m2.metric("🟢 Operativas", f"{len(df_salud[df_salud['estado'].str.upper() == 'OPERATIVO'])}")
            m3.metric("🔴 Caídas", f"{len(df_salud[df_salud['estado'].str.upper() == 'CAIDO'])}")
            m4.metric("📦 Total Prods. Úl. Scan", f"{int(df_salud['ultimos_productos_count'].fillna(0).sum())}")

            st.divider()
            col_g1, col_g2 = st.columns(2)
            with col_g1:
                st.markdown("#### 🚨 Fallos Consecutivos por Tienda")
                st.bar_chart(data=df_salud, x="tienda", y="fallos_consecutivos", color="#FF3D00")
            with col_g2:
                st.markdown("#### 📦 Productos Extraídos en Último Escaneo")
                st.bar_chart(data=df_salud, x="tienda", y="ultimos_productos_count", color="#00C853")

            st.divider()
            df_salud["Estado"] = df_salud["estado"].apply(
                lambda e: "🟢 OPERATIVO" if "OPERATIVO" in str(e).upper() else ("🔴 CAÍDO" if "CAIDO" in str(e).upper() else "⚠️ ADVERTENCIA")
            )
            st.dataframe(
                df_salud.rename(columns={
                    "tienda": "Tienda", "fallos_consecutivos": "Fallos Consecutivos",
                    "ultimos_productos_count": "Prods. Capturados", "ultimo_escaneo": "Último Escaneo",
                    "ultimo_error": "Último Error Registrado",
                })[["Tienda", "Estado", "Fallos Consecutivos", "Prods. Capturados", "Último Escaneo", "Último Error Registrado"]],
                use_container_width=True,
                hide_index=True,
            )
    except Exception as e:
        st.error(f"🚨 Error al generar reporte visual de salud: {e}")

# ---------------------------
# Validador de Radares ("Probar URL")
# ---------------------------
elif menu == "🧪 Validador de Radares (\"Probar URL\")":
    st.title("🧪 Probador de Radares en Tiempo Real")
    st.caption("Verifica si una URL extrae productos e imágenes correctamente antes de guardarla.")
    st.write("---")

    lista_tiendas_val = obtener_tiendas_dinamicas()
    col1, col2, col3 = st.columns([3, 1.5, 1])
    with col1:
        test_url = st.text_input("URL del radar a probar:", placeholder="https://www.falabella.com.pe/...")
    with col2:
        test_tienda = st.selectbox("Tienda:", lista_tiendas_val)
    with col3:
        test_limite = st.number_input("Precio Máx (S/.):", value=500.0, step=50.0)

    if st.button("🚀 Probar Scraper Ahora", type="primary", use_container_width=True):
        if not test_url or not test_url.startswith("http"):
            st.warning("⚠️ Ingresa una URL válida (http:// o https://).")
        else:
            with st.spinner(f"⏳ Escaneando {test_tienda}..."):
                try:
                    productos_test = escanear_tienda(test_url, test_tienda, test_limite)
                    if productos_test:
                        con_foto = sum(1 for p in productos_test if p.get("img"))
                        st.success(f"✅ {len(productos_test)} productos válidos bajo S/. {test_limite:.2f} (con imagen: {con_foto}/{len(productos_test)})")
                        cols = st.columns(3)
                        for idx, p in enumerate(productos_test[:6]):
                            with cols[idx % 3]:
                                with st.container(border=True):
                                    if p.get("img") and len(p["img"]) > 10:
                                        st.image(p["img"], use_container_width=True)
                                    else:
                                        st.caption("🖼️ Sin imagen")
                                    st.markdown(f"**{p.get('nombre')}**")
                                    st.markdown(f"🏷️ **S/. {p.get('precio'):.2f}** *(Reg: S/. {p.get('precio_regular', 0):.2f})*")
                                    st.markdown(f"🛒 [Ver en Tienda]({p.get('link')})")
                    else:
                        st.error("❌ El scraper no devolvió productos válidos.")
                except Exception as e:
                    st.error(f"🚨 Error ejecutando el scraper: {e}")

# ---------------------------
# Diagnóstico de Bajas de Precio
# ---------------------------
elif menu == "🔍 Diagnóstico de Bajas de Precio":
    st.title("🔍 Diagnóstico y Probador de Bajas de Precio")
    url_test = st.text_input("Ingresa la URL a diagnosticar:", placeholder="https://www.jbl.com.pe/audio-para-hogar")
    col1, col2 = st.columns(2)
    with col1:
        precio_limite = st.number_input("Precio límite (S/.):", value=999999.0, step=100.0)
    with col2:
        tienda_nombre = st.text_input("Nombre de la tienda:", value="JBL").strip().upper()

    if st.button("🚀 Diagnosticar URL y Comparar con Supabase", type="primary"):
        if not url_test:
            st.error("Ingresa una URL válida.")
        else:
            with st.spinner("Analizando productos y consultando Supabase..."):
                from patrol import TIENDAS_CON_ENFRIAMIENTO, tienda_necesita_patrullaje
                from utils import safe_float

                if tienda_nombre in TIENDAS_CON_ENFRIAMIENTO:
                    horas = TIENDAS_CON_ENFRIAMIENTO[tienda_nombre]
                    if not tienda_necesita_patrullaje(supabase, tienda_nombre, horas_espera=horas):
                        st.warning(f"⏳ **{tienda_nombre}** está en enfriamiento ({horas}h).")
                    else:
                        st.success(f"✅ **{tienda_nombre}** lista para patrullar.")

                prods = escanear_tienda(url_test, tienda_nombre, precio_limite)
                if not prods:
                    st.error("No se extrajo ningún producto de la URL.")
                else:
                    resultados = []
                    for p in prods:
                        link_clean = str(p.get("link", url_test)).split("?")[0].split("#")[0].rstrip("/")
                        precio_web = safe_float(p.get("precio"))
                        res_bd = supabase.table("historial_precios").select("id, precio, fecha").eq("link_producto", link_clean).limit(1).execute()
                        if not res_bd.data:
                            estado, precio_bd_txt, precio_bd_num = "🆕 NUEVO", "No registrado", None
                        else:
                            precio_bd_num = safe_float(res_bd.data[0].get("precio"))
                            precio_bd_txt = f"S/. {precio_bd_num:.2f}"
                            estado = "📉 BAJÓ" if precio_web < precio_bd_num else ("📈 SUBIÓ" if precio_web > precio_bd_num else "🕒 IGUAL")

                        resultados.append({
                            "Producto": p.get("nombre", "Sin nombre"),
                            "Precio Web": f"S/. {precio_web:.2f}",
                            "Precio BD": precio_bd_txt,
                            "Estado Detectado": estado,
                            "Link Clean": link_clean,
                            "Imagen": p.get("img", ""),
                            "Precio Web Raw": precio_web,
                            "Precio BD Raw": precio_bd_num,
                        })
                    st.dataframe(resultados)
                    st.session_state["diag_resultados"] = resultados
                    st.session_state["diag_tienda"] = tienda_nombre

    if st.session_state.get("diag_resultados"):
        st.divider()
        st.subheader("🧪 Probador de Alerta 'BAJA DE PRECIO' en Telegram")
        opciones = [f"{r['Producto']} ({r['Precio Web']})" for r in st.session_state["diag_resultados"]]
        idx = st.selectbox("Selecciona producto:", range(len(opciones)), format_func=lambda x: opciones[x])
        prod_sel = st.session_state["diag_resultados"][idx]
        precio_ant = st.number_input("Simular precio anterior (S/.):", value=prod_sel["Precio Web Raw"] + 250.0, step=50.0)
        if st.button("📲 Probar Alerta 'BAJA DE PRECIO' en Telegram", type="primary"):
            from notifications import enviar_alerta_telegram
            ok = enviar_alerta_telegram(
                tienda=st.session_state["diag_tienda"],
                nombre=prod_sel["Producto"],
                precio_oferta=prod_sel["Precio Web Raw"],
                precio_regular=precio_ant,
                link=prod_sel["Link Clean"],
                imagen=prod_sel["Imagen"],
                tipo_alerta="BAJA_PRECIO",
            )
            if ok:
                st.balloons()
                st.success("✅ Alerta enviada a Telegram.")
            else:
                st.error("❌ Falló el envío a Telegram.")
