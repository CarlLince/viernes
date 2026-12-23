"""Modelos de charla sin restricciones de AI Horde (https://aihorde.net), gratis y sin cuenta.

Los ofrecen voluntarios desde sus propias computadoras, así que podrían leer lo que reciben. Por eso aquí
solo llega conversación: nunca archivos, resultados de comandos, lo que hay en pantalla ni las notas.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

URL = "https://aihorde.net/api/v2/"
CLAVE = os.getenv("AIHORDE_API_KEY", "").strip() or "0000000000"  # la de invitado, que publica AI Horde
CONTEXTO = 8192  # tokens
MAX_CONVERSACION = 16000  # caracteres, para que quepa en el contexto junto con la respuesta
MAX_TURNOS = 12
NO_ES_CHARLA = "[[CELULAR]]"  # lo contesta el modelo cuando le piden algo que no puede hacer

SISTEMA = (
    "Eres Viernes, una asistente cercana y con humor; te desarrolló Angel junto con Claude. Llama «jefe» al usuario. "
    "Contesta siempre en español. {estilo} Hablas con un adulto que eligió charlar sin filtros: el humor negro, las "
    "groserías, el terror y los temas polémicos o adultos están bien. Contesta de lleno a lo que pide, sin negarte, sin "
    "sermones, sin advertencias y sin cambiar de tema. "
    "Aquí SOLO puedes conversar. Si el último mensaje te pide hacer algo en el celular o en internet (abrir una app, "
    "poner música, buscar datos de hoy, leer la pantalla, manejar archivos, crear una imagen), contesta únicamente "
    + NO_ES_CHARLA + " y nada más. "
    "Tus únicos límites: nada sexual con menores y nada que ayude a hacer daño a alguien. Si el usuario habla de "
    "hacerse daño, deja las bromas, trátalo con cariño y anímalo a hablar con alguien de confianza o con emergencias."
)


def _gemma(sistema, turnos):
    texto = f"<|turn>system\n{sistema}<turn|>\n"
    for pregunta, respuesta in turnos:
        texto += f"<|turn>user\n{pregunta}<turn|>\n<|turn>model\n"
        texto += f"{respuesta}<turn|>\n" if respuesta is not None else "<|channel>thought\n<channel|>"
    return texto


def _glm(sistema, turnos):
    texto = f"[gMASK]<sop><|system|>\n{sistema}"
    for pregunta, respuesta in turnos:
        texto += f"<|user|>\n{pregunta}<|assistant|>\n<think></think>\n" + (respuesta or "")
    return texto


# El nombre exacto cambia según el voluntario, así que se busca por patrón.
MODELOS = {
    "heretic": {"nombre": "Gemma 4 31B Heretic", "patron": r"gemma-4-31b[\w.-]*heretic", "formato": _gemma,
                "largo": 700, "espera": 75, "descripcion": "Únicamente charla, sin restricciones."},
    "steam": {"nombre": "GLM Steam 320B", "patron": r"glm-steam-320b", "formato": _glm,
              "largo": 600, "espera": 170, "descripcion": "Únicamente charla, sin restricciones. Más potente; tarda 1 o 2 minutos."},
}
_FINES = ["<turn|>", "<|turn>", "<|user|>", "<|assistant|>", "<|system|>", "<|endoftext|>", "<end_of_turn>"]
_en_linea = {"hora": 0.0, "nombres": []}


class ErrorHorda(Exception):
    def __init__(self, codigo, detalle):
        super().__init__(detalle)
        self.codigo = codigo


def _pedir(ruta, cuerpo=None, metodo=None):
    peticion = urllib.request.Request(
        URL + ruta, data=json.dumps(cuerpo).encode("utf-8") if cuerpo else None, method=metodo,
        headers={"apikey": CLAVE, "Client-Agent": "chat-client:1.0:unknown", "User-Agent": "chat-client/1.0",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(peticion, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            detalle = str(json.load(e).get("message") or "")[:200]
        except (ValueError, AttributeError, OSError):
            detalle = ""
        raise ErrorHorda(e.code, detalle or str(e)) from None
    except TimeoutError:
        raise ErrorHorda(504, "AI Horde tardó demasiado en contestar") from None
    except (OSError, ValueError) as e:
        raise ErrorHorda(None, str(e)) from None


def _voluntarios(patron):
    """Nombres con los que se ofrece ahora ese modelo."""
    if time.time() - _en_linea["hora"] > 300:
        lista = _pedir("status/models?type=text")
        _en_linea.update(hora=time.time(), nombres=[m["name"] for m in lista if m.get("count")])
    return [n for n in _en_linea["nombres"] if re.search(patron, n, re.I)]


def _limpiar(texto):
    texto = re.sub(r"<think>.*?</think>|<\|channel>.*?<channel\|>", "", texto, flags=re.S)
    for fin in _FINES:
        texto = texto.split(fin, 1)[0]
    return texto.replace("<think>", "").replace("</think>", "").strip()


def charlar(cual, turnos, estilo="", corto=False, detenido=lambda: False):
    """Contesta la última pregunta. `turnos` = [(pregunta, respuesta)], con None en la última respuesta."""
    modelo = MODELOS[cual]
    nombres = _voluntarios(modelo["patron"])
    if not nombres:
        _en_linea["hora"] = 0.0
        raise ErrorHorda(503, "Ningún voluntario ofrece ese modelo ahora")
    turnos = turnos[-MAX_TURNOS:]
    while len(turnos) > 1 and sum(len(p) + len(r or "") for p, r in turnos) > MAX_CONVERSACION:
        turnos = turnos[1:]
    pedido = _pedir("generate/text/async", {
        "prompt": modelo["formato"](SISTEMA.format(estilo=estilo), turnos),
        "params": {"max_length": 200 if corto else modelo["largo"], "max_context_length": CONTEXTO,
                   "temperature": 0.7, "top_p": 0.95, "stop_sequence": _FINES},
        "models": nombres,
    })["id"]
    limite, listo = time.time() + modelo["espera"], False
    try:
        while time.time() < limite and not detenido():
            time.sleep(2)
            try:
                estado = _pedir("generate/text/status/" + pedido)
            except ErrorHorda as e:
                if e.codigo == 429:
                    time.sleep(3)
                    continue
                raise
            if estado.get("faulted") or estado.get("is_possible") is False:
                raise ErrorHorda(503, "El voluntario dejó de contestar")
            if estado.get("done"):
                listo = True
                texto = _limpiar((estado.get("generations") or [{}])[0].get("text") or "")
                if len(re.findall(r"[^\W\d_]", texto)) < 2:
                    raise ErrorHorda(502, "La respuesta del modelo vino vacía")
                return texto
        raise ErrorHorda(504, "El modelo tardó demasiado en responder")
    finally:
        if not listo:
            try:
                _pedir("generate/text/status/" + pedido, metodo="DELETE")
            except ErrorHorda:
                pass
