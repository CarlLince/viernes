"""Catálogo de modelos para el selector del chat, con una descripción corta de cada uno.

Los de Gemini son los que Viernes ya tiene configurados. Los gratuitos de OpenRouter cambian a menudo,
así que se leen de su lista pública una vez al día (~/.viernes/modelos_openrouter.json).
"""
import json
import os
import time
import urllib.request

import horda

RUTA_CACHE = os.path.expanduser("~/.viernes/modelos_openrouter.json")
DURACION_CACHE = 24 * 3600
_memoria = {"hora": 0.0, "modelos": {}}

# Primera coincidencia con el nombre del modelo.
_DESCRIPCIONES = [
    ("3.1-flash-lite", "Rápido y ligero, de la generación anterior."),
    ("flash-lite", "El más rápido. Ideal para órdenes del celular."),
    ("flash", "Equilibrado: razona mejor que Lite y tarda un poco más."),
    ("gemini-pro", "El más capaz de Google; más lento y con menos cupo."),
    ("openrouter/free", "Elige solo un modelo gratuito en cada respuesta; la calidad varía."),
    ("glm", "Razona a fondo. Bueno para programar y para tareas largas."),
    ("nemotron-3-ultra", "Muy grande. Para problemas difíciles y planes de varios pasos."),
    ("super-vl", "Entiende fotos, documentos y capturas de pantalla."),
    ("nano-omni", "Ligero. Entiende fotos y sigue tareas cortas."),
    ("nemotron", "Rápido. Para muchas órdenes seguidas."),
    ("gemma", "De Google, abierto. Charla y tareas generales."),
    ("lfm", "Muy pequeño y rápido. Para órdenes sencillas."),
    ("particle", "Pensado para programar y usar la terminal."),
    ("flint", "Pensado para programar usando herramientas."),
    ("intellect", "Pensado para tareas largas de agente."),
]
VENICE_CON_VISTA = "venice-uncensored-1-2"
_NO_CONVERSAN = ("toolcall", "safety", "guard")  # no escriben texto normal


def _descripcion(nombre):
    if nombre.startswith("gemini") and "-pro" in nombre:
        nombre = "gemini-pro"
    return next((texto for clave, texto in _DESCRIPCIONES if clave in nombre), "")


def _leer_cache():
    if _memoria["modelos"]:
        return
    try:
        with open(RUTA_CACHE, encoding="utf-8") as f:
            datos = json.load(f)
        if isinstance(datos["modelos"], dict):
            _memoria.update(hora=float(datos["hora"]), modelos=datos["modelos"])
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _descargar(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Viernes/1.0"}), timeout=10) as r:
        return json.load(r)["data"]


def gratuitos(url_base):
    """{id: {nombre, ve}} de los modelos gratis que aceptan herramientas. {} si no hay forma de saberlo."""
    _leer_cache()
    if time.time() - _memoria["hora"] < DURACION_CACHE:
        return _memoria["modelos"]
    try:
        modelos = {}
        for m in _descargar(url_base.rstrip("/") + "/models"):
            precio = m.get("pricing") or {}
            gratis = all(float(precio.get(k) or 0) == 0 for k in ("prompt", "completion", "request"))
            if (not gratis or "tools" not in (m.get("supported_parameters") or [])
                    or m["id"].startswith("~") or any(x in m["id"] for x in _NO_CONVERSAN)):
                continue
            modelos[m["id"]] = {
                "nombre": m.get("name", m["id"]).replace("(free)", "").split(": ", 1)[-1].strip(),
                "ve": "image" in ((m.get("architecture") or {}).get("input_modalities") or []),
            }
        if modelos:
            _memoria.update(hora=time.time(), modelos=modelos)
            os.makedirs(os.path.dirname(RUTA_CACHE), exist_ok=True)
            with open(RUTA_CACHE, "w", encoding="utf-8") as f:
                json.dump(_memoria, f, ensure_ascii=False)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        _memoria["hora"] = time.time() - DURACION_CACHE + 300  # sin internet: reintenta en 5 minutos
    return _memoria["modelos"]


def ve_imagenes(modelo):
    """¿Se le pueden mandar fotos? Ante la duda, no."""
    if ":" not in modelo:
        return True  # Gemini
    proveedor, nombre = modelo.split(":", 1)
    _leer_cache()
    if proveedor in ("horda", "pollinations"):
        return False
    if proveedor == "venice":
        return nombre == VENICE_CON_VISTA
    return proveedor == "openrouter" and (
        nombre == "openrouter/free" or bool(_memoria["modelos"].get(nombre, {}).get("ve")))


def _bonito(nombre):
    return " ".join(p if p[:1].isdigit() else p.capitalize() for p in nombre.split("/")[-1].replace(":free", "").split("-"))


def nombre_de(modelo):
    """Nombre para enseñar al usuario."""
    proveedor, _, resto = modelo.partition(":")
    if proveedor == "horda":
        return horda.MODELOS[resto]["nombre"]
    if proveedor in ("venice", "pollinations"):
        return proveedor.capitalize()
    if proveedor == "openrouter":
        return _memoria["modelos"].get(resto, {}).get("nombre") or ("OpenRouter" if resto == "openrouter/free" else _bonito(resto))
    return _bonito(resto or modelo)


def catalogo(configurados, url_openrouter=None, venice=None):
    """Lista para el selector: [{id, nombre, descripcion, ve, grupo}]. El primero es «Automático» (id vacío)."""
    gratis = gratuitos(url_openrouter) if url_openrouter else {}
    lista = [{
        "id": "", "nombre": "Automático", "grupo": "", "ve": True,
        "descripcion": "Elige el modelo según tu mensaje y cambia si uno falla.",
    }]
    # «ve» en None: en estos no viene al caso decir si ven fotos.
    lista += [{"id": f"horda:{clave}", "nombre": m["nombre"], "grupo": "Solo charla, gratis", "ve": None,
               "descripcion": m["descripcion"]} for clave, m in horda.MODELOS.items()]
    lista.append({"id": "pollinations:sana", "nombre": "Pollinations", "grupo": "Imágenes, gratis", "ve": None,
                  "descripcion": "Para generación de imágenes."})
    lista.append({"id": "venice-bot:web", "nombre": "Venice (Web)", "grupo": "Imágenes, gratis", "ve": None, "descripcion": "Genera imágenes con Venice vía navegador (sin API key)."})
    if venice:
        lista.append({
            "id": venice, "nombre": "Venice", "grupo": "Venice (gasta tu saldo)", "ve": ve_imagenes(venice),
            "descripcion": "Con menos restricciones. Escribe y crea imágenes.",
        })
    todos = [m for m in configurados if m != venice] + [f"openrouter:{m}" for m in gratis if f"openrouter:{m}" not in configurados]
    for modelo in todos:
        proveedor, _, resto = modelo.partition(":")
        nombre = resto or modelo
        datos = gratis.get(nombre, {}) if proveedor == "openrouter" else {}
        es_gratis = proveedor == "openrouter" and (nombre in gratis or nombre.endswith((":free", "/free")))
        lista.append({
            "id": modelo, "nombre": "Gratis al azar" if nombre == "openrouter/free" else datos.get("nombre") or _bonito(nombre),
            "descripcion": _descripcion(nombre) or nombre, "ve": ve_imagenes(modelo),
            "grupo": "Gratis en OpenRouter" if es_gratis else
                     {"openrouter": "OpenRouter", "openai": "Otros"}.get(proveedor, "Gemini") if resto else "Gemini",
        })
    return lista
