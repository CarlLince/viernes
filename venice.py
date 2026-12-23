"""Imágenes con la API oficial de Venice (https://docs.venice.ai).

La página de Venice prohíbe los programas que la manejan solos; para eso está su API, que además no
necesita un navegador en el celular. Usa una clave propia (VENICE_API_KEY) y gasta el saldo de esa cuenta.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

CARPETA = os.path.expanduser("~/viernes_archivos")
FORMAS = {"cuadrada": (1024, 1024), "vertical": (832, 1216), "horizontal": (1216, 832)}
MAX_DESCRIPCION = 1500  # tope de los modelos más estrictos
_MOTIVOS = {
    401: "Venice rechazó la clave. Hay que revisar VENICE_API_KEY.",
    402: "No hay saldo en la cuenta de Venice. Se recarga en https://venice.ai/settings/api.",
    429: "Venice pidió esperar: demasiadas peticiones seguidas.",
}


class ErrorVenice(Exception):
    """Lleva una explicación que se puede enseñar al usuario."""


def crear_imagen(url, clave, modelo, descripcion, forma="cuadrada"):
    """Pide una imagen y devuelve la ruta donde quedó guardada. Lanza ErrorVenice."""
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
            raise ErrorVenice("Venice no devolvió ninguna imagen: su filtro pudo rechazar la descripción.")
        datos = base64.b64decode(imagenes[0])
        os.makedirs(CARPETA, exist_ok=True)
        camino = os.path.join(CARPETA, time.strftime("imagen_%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1000:03d}.jpg")
        with open(camino, "wb") as f:
            f.write(datos)
        return camino
    except urllib.error.HTTPError as e:
        try:
            detalle = str(json.load(e).get("error") or "")[:200]
        except (ValueError, AttributeError, OSError):
            detalle = ""
        raise ErrorVenice(_MOTIVOS.get(e.code) or f"Venice contestó con el error {e.code}. {detalle}".strip()) from None
    except TimeoutError:
        raise ErrorVenice("Venice tardó demasiado en crear la imagen.") from None
    except (OSError, ValueError, AttributeError) as e:
        raise ErrorVenice(f"No pude pedir la imagen a Venice: {e}") from None
