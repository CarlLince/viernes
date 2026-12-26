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


# El formato de cada modelo, como en su ficha: solo la conversación, sin instrucciones de Viernes.
def _gemma(turnos):
    texto = ""
    for pregunta, respuesta in turnos:
        texto += f"<|turn>user\n{pregunta}<turn|>\n<|turn>model\n"
        texto += f"{respuesta}<turn|>\n" if respuesta is not None else "<|channel>thought\n<channel|>"
    return texto


def _glm(turnos):
    return "[gMASK]<sop>" + "".join(
        f"<|user|>{pregunta}<|assistant|><think></think>{respuesta or ''}" for pregunta, respuesta in turnos)


# El nombre exacto cambia según el voluntario, así que se busca por patrón. Cualquiera puede ofrecer un modelo con el
# nombre de otro: los «gemma-4-31B-it-heretic» de AI Horde contestan que son de Alibaba y se niegan a casi todo
# (comprobado el 26 de diciembre de 2026). Antes de añadir uno, pregúntale qué modelo es.
MODELOS = {
    "heretic": {"nombre": "Gemma 4 26B Heretic", "patron": r"g4-meromero-26b[\w.-]*heretic", "formato": _gemma,
                "largo": 2048, "espera": 150, "ajustes": {"temperature": 1.0, "top_p": 0.95, "top_k": 64},
                "descripcion": "Únicamente charla, sin restricciones."},
    "steam": {"nombre": "GLM Steam 320B", "patron": r"glm-steam-320b", "formato": _glm,
              "largo": 1200, "espera": 240, "ajustes": {"temperature": 1.0, "top_p": 0.95},
              "descripcion": "Únicamente charla, sin restricciones. Más potente; tarda 1 o 2 minutos."},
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


def charlar(cual, turnos, detenido=lambda: False):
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
        "prompt": modelo["formato"](turnos),
        "params": {"max_length": modelo["largo"], "max_context_length": CONTEXTO, "stop_sequence": _FINES, **modelo["ajustes"]},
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
