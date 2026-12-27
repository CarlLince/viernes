"""Crear imágenes con IA: Pollinations (gratis y sin cuenta) o la API oficial de Venice (de pago).

Pollinations deja una imagen cada 45 segundos por red y le pone su marca de agua. Venice usa una clave propia
(VENICE_API_KEY) y gasta el saldo de esa cuenta. Ninguno necesita un navegador en el celular.
"""
import base64
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request

CARPETA = os.path.expanduser("~/viernes_archivos")
FORMAS = {"cuadrada": (1024, 1024), "vertical": (832, 1216), "horizontal": (1216, 832)}
MAX_DESCRIPCION = 1500  # tope de los modelos más estrictos
_MOTIVOS = {
    401: "Venice rechazó la clave. Hay que revisar VENICE_API_KEY.",
    402: "No hay saldo en la cuenta de Venice. Se recarga en https://venice.ai/settings/api.",
    429: "Venice pidió esperar: demasiadas peticiones seguidas.",
}


class ErrorImagen(Exception):
    """Lleva una explicación que se puede enseñar al usuario; `espera`, los segundos para reintentar."""

    def __init__(self, detalle, espera=0):
        super().__init__(detalle)
        self.espera = espera


def _guardar(datos):
    os.makedirs(CARPETA, exist_ok=True)
    camino = os.path.join(CARPETA, time.strftime("imagen_%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1000:03d}.jpg")
    with open(camino, "wb") as f:
        f.write(datos)
    return camino


def con_pollinations(url, descripcion, forma="cuadrada"):
    """Pide una imagen y devuelve la ruta donde quedó guardada. Lanza ErrorImagen."""
    ancho, alto = FORMAS.get(forma, FORMAS["cuadrada"])
    datos = urllib.parse.urlencode({"width": ancho, "height": alto, "seed": random.randrange(10 ** 9)})
    peticion = urllib.request.Request(
        url + urllib.parse.quote(descripcion[:MAX_DESCRIPCION], safe="") + "?" + datos, headers={"User-Agent": "image-client/1.0"})
    try:
        with urllib.request.urlopen(peticion, timeout=120) as r:
            if not r.headers.get("Content-Type", "").startswith("image/"):
                raise ErrorImagen("Pollinations no devolvió una imagen.")
            return _guardar(r.read())
    except urllib.error.HTTPError as e:
        cuerpo = e.read(2000).decode("utf-8", "replace")
        if e.code == 429 or "FREE_LIMIT" in cuerpo:
            falta = re.search(r"[Rr]etry after (\d+)", cuerpo)
            raise ErrorImagen("Pollinations deja crear una imagen cada 45 segundos.", int(falta.group(1)) if falta else 45) from None
        # Los 5xx suelen ser pasajeros: vale la pena volver a pedirla.
        raise ErrorImagen(f"Pollinations contestó con el error {e.code}.", 5 if e.code >= 500 else 0) from None
    except TimeoutError:
        raise ErrorImagen("Pollinations tardó demasiado en crear la imagen.") from None
    except (OSError, ValueError) as e:
        raise ErrorImagen(f"No pude pedir la imagen a Pollinations: {e}") from None


def con_venice(url, clave, modelo, descripcion, forma="cuadrada"):
    """Pide una imagen y devuelve la ruta donde quedó guardada. Lanza ErrorImagen."""
    ancho, alto = FORMAS.get(forma, FORMAS["cuadrada"])
    # No se manda safe_mode: decide el ajuste que el dueño de la clave eligió en su cuenta de Venice.
    cuerpo = {"model": modelo, "prompt": descripcion[:MAX_DESCRIPCION], "width": ancho, "height": alto, "format": "jpeg"}
    peticion = urllib.request.Request(
        url.rstrip("/") + "/image/generate",
        data=json.dumps(cuerpo).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {clave}", "User-Agent": "Viernes/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(peticion, timeout=120) as r:
            imagenes = json.load(r).get("images") or []
        if not imagenes:
            raise ErrorImagen("Venice no devolvió ninguna imagen: su filtro pudo rechazar la descripción.")
        return _guardar(base64.b64decode(imagenes[0]))
    except urllib.error.HTTPError as e:
        try:
            detalle = str(json.load(e).get("error") or "")[:200]
        except (ValueError, AttributeError, OSError):
            detalle = ""
        raise ErrorImagen(_MOTIVOS.get(e.code) or f"Venice contestó con el error {e.code}. {detalle}".strip()) from None
    except TimeoutError:
        raise ErrorImagen("Venice tardó demasiado en crear la imagen.") from None
    except (OSError, ValueError, AttributeError) as e:
        raise ErrorImagen(f"No pude pedir la imagen a Venice: {e}") from None


def generar_venice(url, clave, modelo, descripcion, forma="cuadrada"):
    if os.getenv("VIERNES_VENICE_MODO", "api").strip().lower() == "bot":
        from venice_bot import generar_imagen_venice_bot
        return generar_imagen_venice_bot(
            descripcion=descripcion,
            modelo=modelo,
            forma=forma,
        )
    return con_venice(url, clave, modelo, descripcion, forma=forma)
