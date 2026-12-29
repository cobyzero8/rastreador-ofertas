import gc
import os
import sys
import time
import threading
from datetime import datetime, timezone, timedelta

from config import supabase
from scrapers import escanear_tienda
from notifications import enviar_alerta_telegram
from health_monitor import registrar_resultado_salud
from utils import safe_log, es_error_de_precio, safe_float, extraer_clave_modelo

ZONA_PERU = timezone(timedelta(hours=-5))
_PATROL_LOCK = threading.Lock()

# Horas mínimas entre escaneos por tienda (protección de créditos ScraperAPI)
TIENDAS_CON_ENFRIAMIENTO = {
    "JBL": 4,
    "ADIDAS": 4,
    "PLATANITOS": 4,
    "RIPLEY": 4,
    "SHOPSTAR": 4,
}


def _cargar_seguidos(supabase_client):
    """Carga una sola vez todos los productos VIP en memoria."""
    por_link = {}
    lista_claves = []
    try:
        res = supabase_client.table("productos_seguidos").select("*").eq("activo", True).execute()
        for item in res.data or []:
            link = str(item.get("link_producto") or "").split("?")[0].split("#")[0].rstrip("/")
            if link:
                por_link[link] = item

            clave_raw = item.get("clave_busqueda") or item.get("nombre_producto") or ""
            clave_norm = extraer_clave_modelo(clave_raw)
            tokens = set(clave_norm.split())
            if tokens:
                lista_claves.append((clave_norm, tokens, item))
    except Exception as e:
        safe_log(f"⚠️ Error cargando productos_seguidos: {e}", "warning")
    return por_link, lista_claves


def _buscar_producto_seguido(por_link, lista_claves, nombre_producto: str, link_producto: str):
    if link_producto in por_link:
        return True, por_link[link_producto]

    clave_prod = extraer_clave_modelo(nombre_producto)
    if not clave_prod:
        return False, None

    tokens_prod = set(clave_prod.split())
    for clave_vip, tokens_vip, item in lista_claves:
        if clave_prod == clave_vip:
            return True, item
        if len(tokens_vip) >= 2 and len(tokens_prod) >= 2:
            comunes = tokens_prod & tokens_vip
            if len(comunes) >= min(len(tokens_vip), 3) and (len(comunes) / len(tokens_vip)) >= 0.75:
                return True, item

    return False, None


def _cargar_historial_lote(supabase_client, links):
    """Consulta historial_precios por lotes de 100 enlaces (en vez de 1 query por producto)."""
    cache = {}
    lista = list(set(links))
    for i in range(0, len(lista), 100):
        chunk = lista[i : i + 100]
        try:
            res = (
                supabase_client.table("historial_precios")
                .select("id, link_producto, precio, precio_regular, nombre_producto, imagen_producto")
                .in_("link_producto", chunk)
                .execute()
            )
            for row in res.data or []:
                lp = str(row.get("link_producto") or "").strip()
                if lp:
                    cache[lp] = row
        except Exception as e:
            safe_log(f"⚠️ Error consultando lote en historial_precios: {e}", "warning")
    return cache


def cumple_filtro_categoria(filtro: str, identificador: str) -> bool:
    if not filtro or str(filtro).upper().strip() == "TODOS":
        return True

    filtro_clean = str(filtro).upper().strip().replace("_", " ")
    ident_clean = str(identificador).upper().strip().replace("_", " ")

    diccionario_sinonimos = {
        "POLOS": ["POLO", "CAMISETA"],
        "ZAPATILLAS": ["ZAPATILLA", "CALZADO", "SNEAKER"],
        "PERFUMES": ["PERFUME", "COLONIA", "FRAGANCIA"],
        "HERRAMIENTAS": ["HERRAMIENTA", "HERRAMIENTAS", "TALADRO", "AMOLADORA", "SIERRA", "ATORNILLADOR"],
        "CASACAS": ["CASACA", "POLERA", "JACKET", "HOODIE"],
        "SHORTS": ["SHORT", "BERMUDA"],
        "BUZOS": ["BUZO", "PANTALON", "JOGGER"],
        "MEDIAS": ["MEDIA", "MEDIAS", "CALCETIN"],
        "AUDIFONOS": ["AUDIFONO", "AURICULAR", "HEADPHONE"],
        "TV": ["TV", "TELEVISOR", "SMART"],
        "PARLANTE": ["PARLANTE", "SPEAKER"],
        "BARRA DE SONIDO": ["BARRA", "SOUNDBAR"],
        "CELULAR": ["CELULAR", "PHONE", "SMARTPHONE"],
        "PC": ["PC", "LAPTOP", "NOTEBOOK", "COMPUTADORA"],
        "REFRIGERADORA": ["REFRIGERADORA", "REFRIG", "NEVERA"],
        "LAVADORA": ["LAVADORA", "LAVADO", "LAVASECADORA"],
        "ELECTRODOMESTICOS": ["ELECTRO"],
        "CAMA": ["CAMA", "COLCHON", "TARIMA"],
        "CAMPANA EXTRACTORA": ["CAMPANA", "EXTRACTORA", "EXTRACTOR"],
        "CAMPANA": ["CAMPANA", "EXTRACTORA", "EXTRACTOR"],
    }

    palabras_clave = diccionario_sinonimos.get(filtro_clean, [filtro_clean])
    return any(kw in ident_clean for kw in palabras_clave)


def tienda_necesita_patrullaje(supabase_client, tienda: str, horas_espera: float = 1.5) -> bool:
    tienda_clean = str(tienda).upper().strip()
    try:
        res = (
            supabase_client.table("health_checks")
            .select("ultimo_escaneo")
            .eq("tienda", tienda_clean)
            .execute()
        )
        if res.data:
            raw_fecha = res.data[0].get("ultimo_escaneo")
            if raw_fecha:
                str_fecha = str(raw_fecha).replace("Z", "+00:00")
                ultimo_scan = datetime.fromisoformat(str_fecha)
                # Los registros históricos sin zona horaria se guardaron en hora Perú (UTC-5)
                if ultimo_scan.tzinfo is None:
                    ultimo_scan = ultimo_scan.replace(tzinfo=ZONA_PERU)

                horas_pasadas = (datetime.now(ZONA_PERU) - ultimo_scan).total_seconds() / 3600.0
                if 0 <= horas_pasadas < horas_espera:
                    safe_log(
                        f"⏳ [{tienda_clean}] Omitido: escaneado hace {horas_pasadas:.1f}h "
                        f"(mínimo {horas_espera}h para cuidar créditos).",
                        "info",
                    )
                    return False
    except Exception as e:
        safe_log(f"⚠️ No se pudo verificar enfriamiento para {tienda_clean}: {e}", "warning")
    return True


def revisar_ofertas(filtro_categoria="TODOS"):
    if not _PATROL_LOCK.acquire(blocking=False):
        msg = "⏳ Ya hay un patrullaje ejecutándose en este momento. Espera a que termine."
        safe_log(msg, "warning")
        return msg

    try:
        return _ejecutar_patrullaje(filtro_categoria)
    finally:
        _PATROL_LOCK.release()


def _ejecutar_patrullaje(filtro_categoria="TODOS"):
    if not supabase:
        safe_log("🛑 No hay conexión con Supabase. Revisa SUPABASE_URL y SUPABASE_KEY.", "error")
        return "Fallo de conexión con Supabase: Credenciales faltantes."

    filtro_categoria = str(filtro_categoria or "TODOS").upper().strip()
    safe_log(f"🕵️‍♂️ Iniciando patrullaje con filtro: '{filtro_categoria}'", "info")

    try:
        res_radares = supabase.table("radares").select("*").execute()
        radares = res_radares.data or []
        if not radares:
            return "No hay radares registrados en la base de datos."
    except Exception as e:
        safe_log(f"🚨 Error leyendo tabla 'radares': {e}", "error")
        return f"Error leyendo radares desde Supabase: {e}"

    # Precargar VIP en memoria (1 sola consulta en vez de cientos)
    vip_por_link, vip_lista_claves = _cargar_seguidos(supabase)

    tiendas_permitidas = {
        t_nombre: tienda_necesita_patrullaje(supabase, t_nombre, horas_espera=t_horas)
        for t_nombre, t_horas in TIENDAS_CON_ENFRIAMIENTO.items()
    }

    fecha_actual = datetime.now(ZONA_PERU).isoformat(timespec="seconds")
    total_ofertas_notificadas = 0
    total_productos_procesados = 0
    desactivados_acumulados = 0
    vistos_en_este_escaneo = set()

    for radar in radares:
        url = str(radar.get("url") or "").strip()
        precio_max = safe_float(radar.get("precio_max", 999999))
        identificador_base = str(radar.get("identificador") or "GENERAL-OTROS-PRODUCTO-TODAS").upper()

        if not url or not url.startswith("http"):
            continue
        if not cumple_filtro_categoria(filtro_categoria, identificador_base):
            continue

        parts = identificador_base.split("-")
        tienda = parts[0] if parts else "GENERAL"
        categoria = parts[1] if len(parts) > 1 else "OTROS"

        if radar.get("activo", True) is False:
            desactivados_acumulados += 1
            continue
        if tienda in tiendas_permitidas and not tiendas_permitidas[tienda]:
            continue

        safe_log(f"🔍 Escaneando radar [{tienda}] -> {url} (Límite S/. {precio_max:.2f})", "info")

        productos_encontrados = []
        try:
            productos_encontrados = escanear_tienda(url, tienda, precio_max) or []
        except Exception as ex_scrap:
            safe_log(f"❌ Error en extracción de {tienda}: {ex_scrap}", "error")

        cant_prods = len(productos_encontrados)
        safe_log(f"📊 [{tienda}] Productos válidos extraídos: {cant_prods}", "info")

        try:
            registrar_resultado_salud(supabase, tienda, cant_prods, url)
        except Exception as ex_health:
            safe_log(f"⚠️ No se pudo registrar salud para {tienda}: {ex_health}", "warning")

        if not productos_encontrados:
            continue

        # Preparar lote válido y consultar Supabase una sola vez por radar
        lote_limpio = []
        for prod in productos_encontrados:
            nombre_real = str(prod.get("nombre") or "").strip()
            if not nombre_real or nombre_real.upper() in ("NONE", "NULL"):
                continue
            precio_oferta = safe_float(prod.get("precio"))
            precio_regular = safe_float(prod.get("precio_regular", precio_oferta))
            link_raw = str(prod.get("link") or "").strip()
            if not link_raw.startswith("http"):
                continue
            link_prod = link_raw.split("?")[0].split("#")[0].rstrip("/")
            if link_prod in vistos_en_este_escaneo:
                continue
            if precio_oferta <= 0 or es_error_de_precio(precio_oferta, precio_regular):
                continue

            vistos_en_este_escaneo.add(link_prod)
            lote_limpio.append({
                "nombre": nombre_real,
                "precio": precio_oferta,
                "precio_regular": max(precio_regular, precio_oferta),
                "link": link_prod,
                "imagen": str(prod.get("imagen") or prod.get("img") or "").strip(),
            })

        historial_cache = _cargar_historial_lote(supabase, [p["link"] for p in lote_limpio])

        for p in lote_limpio:
            try:
                nombre_real = p["nombre"]
                precio_oferta = p["precio"]
                precio_regular = p["precio_regular"]
                link_prod = p["link"]
                imagen = p["imagen"]

                es_seguido, info_seguido = _buscar_producto_seguido(
                    vip_por_link, vip_lista_claves, nombre_real, link_prod
                )
                precio_base_vip = safe_float(info_seguido.get("precio_guardado")) if info_seguido else 0.0

                reg_guardado = historial_cache.get(link_prod)

                if not reg_guardado:
                    if es_seguido and (precio_base_vip <= 0 or precio_oferta <= precio_base_vip):
                        tipo_alerta = "SEGUIDO"
                        ref_vip = precio_base_vip if precio_base_vip > 0 else None
                    else:
                        tipo_alerta = "NUEVO_PRODUCTO"
                        ref_vip = None

                    exito_tg = enviar_alerta_telegram(
                        tienda=tienda,
                        nombre=nombre_real,
                        precio_oferta=precio_oferta,
                        precio_regular=precio_regular,
                        link=link_prod,
                        imagen=imagen,
                        tipo_alerta=tipo_alerta,
                        precio_referencia=ref_vip,
                    )
                    if exito_tg:
                        supabase.table("historial_precios").insert({
                            "identificador": f"{tienda}-{categoria}",
                            "nombre_producto": nombre_real,
                            "precio": precio_oferta,
                            "precio_regular": precio_regular,
                            "imagen_producto": imagen,
                            "link_producto": link_prod,
                            "fecha": fecha_actual,
                            "tipo_evento": "NUEVO",
                        }).execute()
                        total_productos_procesados += 1
                        total_ofertas_notificadas += 1
                        label = "🎯 Producto VIP seguido" if tipo_alerta == "SEGUIDO" else "🆕 Producto nuevo"
                        safe_log(f"{label} notificado: {nombre_real}", "success")
                        time.sleep(1.0)
                else:
                    precio_guardado = safe_float(reg_guardado.get("precio"))
                    id_bd = reg_guardado.get("id")
                    img_bd = str(reg_guardado.get("imagen_producto") or "").strip()

                    if precio_oferta < precio_guardado:
                        mas_barato_que_vip = es_seguido and (precio_base_vip <= 0 or precio_oferta < precio_base_vip)
                        tipo_alerta = "BAJA_PRECIO_SEGUIDO" if mas_barato_que_vip else "BAJA_PRECIO"
                        ref_vip = precio_base_vip if (mas_barato_que_vip and precio_base_vip > 0) else None

                        exito_tg = enviar_alerta_telegram(
                            tienda=tienda,
                            nombre=nombre_real,
                            precio_oferta=precio_oferta,
                            precio_regular=max(precio_regular, precio_guardado),
                            link=link_prod,
                            imagen=imagen or img_bd,
                            tipo_alerta=tipo_alerta,
                            precio_referencia=ref_vip,
                        )
                        if exito_tg:
                            supabase.table("historial_precios").update({
                                "nombre_producto": nombre_real,
                                "precio": precio_oferta,
                                "precio_regular": max(precio_regular, precio_guardado),
                                "imagen_producto": imagen or img_bd,
                                "fecha": fecha_actual,
                                "tipo_evento": "BAJA_PRECIO",
                            }).eq("id", id_bd).execute()
                            total_productos_procesados += 1
                            total_ofertas_notificadas += 1
                            safe_log(
                                f"{'🎯 Baja VIP' if mas_barato_que_vip else '📉 Baja'} "
                                f"(S/. {precio_guardado:.2f} ➔ S/. {precio_oferta:.2f}): {nombre_real}",
                                "success",
                            )
                            time.sleep(1.0)

                    elif precio_oferta > precio_guardado:
                        datos_update = {
                            "precio": precio_oferta,
                            "precio_regular": max(precio_regular, precio_guardado),
                            "fecha": fecha_actual,
                            "tipo_evento": "SUBIDA_PRECIO",
                        }
                        if not reg_guardado.get("nombre_producto"):
                            datos_update["nombre_producto"] = nombre_real
                        if not img_bd and imagen:
                            datos_update["imagen_producto"] = imagen
                        supabase.table("historial_precios").update(datos_update).eq("id", id_bd).execute()
                        total_productos_procesados += 1

                    else:
                        # Sin cambio de precio: solo actualiza si faltaba imagen o nombre (ahorra cientos de writes)
                        datos_parche = {}
                        if not reg_guardado.get("nombre_producto"):
                            datos_parche["nombre_producto"] = nombre_real
                        if not img_bd and imagen:
                            datos_parche["imagen_producto"] = imagen
                        if datos_parche:
                            datos_parche["fecha"] = fecha_actual
                            supabase.table("historial_precios").update(datos_parche).eq("id", id_bd).execute()
                        total_productos_procesados += 1

            except Exception as ex_prod:
                safe_log(f"⚠️ Error procesando producto individual: {ex_prod}", "warning")
                continue

        # Liberar RAM tras cada radar pesado
        del productos_encontrados, lote_limpio, historial_cache
        gc.collect()

    resumen = (
        f"Patrullaje [{filtro_categoria}] finalizado. "
        f"Procesados: {total_productos_procesados} productos | "
        f"Notificaciones enviadas: {total_ofertas_notificadas} | "
        f"Radares pausados omitidos: {desactivados_acumulados}."
    )
    safe_log(f"✅ {resumen}", "success")
    return resumen


if __name__ == "__main__":
    filtro_env = os.environ.get("PATROL_FILTER") or (sys.argv[1] if len(sys.argv) > 1 else "TODOS")
    print(revisar_ofertas(filtro_env), flush=True)
