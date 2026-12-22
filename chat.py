"""Chat escrito de Viernes: una página web en el propio celular, sin voz.

Se abre con:  viernes --chat

La página (chat.html) habla con este servidor, que usa el mismo agente que la voz. Las
conversaciones se guardan en ~/.viernes/chats, un archivo por conversación.

Seguridad: este servidor permite ejecutar comandos, así que solo escucha en 127.0.0.1, exige una
clave en cada petición (~/.viernes/chat_token) y rechaza las que vengan de otras páginas.
"""
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PUERTO = int(os.getenv("VIERNES_CHAT_PUERTO", "47640"))
DIR_DATOS = os.path.expanduser("~/.viernes")
DIR_CHATS = os.path.join(DIR_DATOS, "chats")
RUTA_CLAVE = os.path.join(DIR_DATOS, "chat_token")
RUTA_PAGINA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat.html")
MAX_MENSAJE = 20000  # caracteres por mensaje
MAX_CUERPO = 200000  # bytes por petición
_ID = re.compile(r"[0-9a-f]{16}")


# ---------------------------------------------------------------------------
# Conversaciones en disco
# ---------------------------------------------------------------------------
def _escribir_privado(ruta, texto):
    """Escribe de una vez (si se corta a la mitad no daña el archivo) y solo legible por el usuario."""
    temporal = f"{ruta}.{secrets.token_hex(4)}.tmp"
    fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(texto)
    os.replace(temporal, ruta)


def leer_clave():
    """Clave del chat; la crea la primera vez."""
    os.makedirs(DIR_CHATS, mode=0o700, exist_ok=True)
    try:
        with open(RUTA_CLAVE, encoding="utf-8") as f:
            clave = f.read().strip()
        if len(clave) >= 32:
            return clave
    except OSError:
        pass
    clave = secrets.token_urlsafe(32)
    _escribir_privado(RUTA_CLAVE, clave)
    return clave


def _ruta(id_chat):
    return os.path.join(DIR_CHATS, id_chat + ".json")


def cargar(id_chat):
    """La conversación, o None si no existe o está dañada."""
    if not _ID.fullmatch(id_chat or ""):
        return None
    try:
        with open(_ruta(id_chat), encoding="utf-8") as f:
            chat = json.load(f)
        return chat if isinstance(chat.get("mensajes"), list) and isinstance(chat.get("historial"), list) else None
    except (OSError, ValueError, AttributeError):
        return None


def guardar(chat):
    _escribir_privado(_ruta(chat["id"]), json.dumps(chat, ensure_ascii=False))


def listar():
    """Conversaciones, de la más reciente a la más vieja."""
    salida = []
    try:
        archivos = os.listdir(DIR_CHATS)
    except OSError:
        return []
    for nombre in archivos:
        chat = cargar(nombre[:-5]) if nombre.endswith(".json") else None
        if chat:
            salida.append({k: chat.get(k) for k in ("id", "titulo", "actualizado")})
    return sorted(salida, key=lambda c: c["actualizado"] or 0, reverse=True)


def historial_para_guardar(historial, respuesta_final):
    """Deja el historial listo para continuar otro día.

    Quita las imágenes (pesan mucho) y, si la orden se cortó a medias, la cierra con un mensaje del
    modelo: las API rechazan una herramienta pedida y nunca contestada.
    """
    limpio = []
    for contenido in historial:
        partes = [p for p in contenido.get("parts", []) if "inline_data" not in p]
        if partes:
            limpio.append({**contenido, "parts": partes})
    if limpio and limpio[-1].get("role") == "model" and any("functionCall" in p for p in limpio[-1]["parts"]):
        limpio.pop()
    if limpio and limpio[-1].get("role") == "user":
        limpio.append({"role": "model", "parts": [{"text": respuesta_final or "Me detuve antes de terminar."}]})
    return limpio


# ---------------------------------------------------------------------------
# Motor: une la página con el agente de viernes.py
# ---------------------------------------------------------------------------
class Motor:
    """Atiende una orden a la vez con el agente de siempre, pero escribiendo en vez de hablar."""

    def __init__(self, viernes, api_key):
        self.viernes = viernes
        self.api_key = api_key
        self.candado = threading.RLock()
        self.activo = None  # conversación que se está respondiendo
        viernes.SALIDA = self._salida
        viernes.CONFIRMAR = self._confirmar

    def _agregar(self, rol, texto):
        with self.candado:
            ahora = time.time()
            self.activo["mensajes"].append({"rol": rol, "texto": texto, "hora": ahora})
            self.activo["actualizado"] = ahora
            guardar(self.activo)

    def _salida(self, texto, tipo="viernes"):
        self._agregar(tipo, texto)

    def _confirmar(self, comando, explicacion):
        self._agregar(
            "aviso",
            f"No ejecuté `{comando}` porque necesita tu permiso y el chat todavía no puede pedírtelo. "
            "Si lo quieres hacer, usa `viernes --texto --mudo` en Termux.",
        )
        return False

    def ocupado(self, id_chat=None):
        with self.candado:
            return self.activo is not None and id_chat in (None, self.activo["id"])

    def leer(self, id_chat):
        with self.candado:
            return self.activo if self.ocupado(id_chat) else cargar(id_chat)

    def borrar(self, id_chat):
        with self.candado:
            if self.ocupado(id_chat):
                return False
            if _ID.fullmatch(id_chat):
                try:
                    os.remove(_ruta(id_chat))
                except FileNotFoundError:
                    pass
            return True

    def enviar(self, id_chat, texto):
        """Empieza a responder en segundo plano. Devuelve (código HTTP, datos)."""
        with self.candado:
            if self.activo is not None:
                return 409, {"error": "Viernes todavía está con la orden anterior."}
            if id_chat:
                chat = cargar(id_chat)
                if chat is None:
                    return 404, {"error": "Esa conversación ya no existe."}
            else:
                titulo = " ".join(texto.split())
                chat = {
                    "id": secrets.token_hex(8),
                    "titulo": titulo[:59] + "…" if len(titulo) > 60 else titulo,
                    "mensajes": [],
                    "historial": [],
                }
            self.activo = chat
            try:
                self._agregar("usuario", texto)
            except OSError as e:
                self.activo = None
                return 500, {"error": f"No pude guardar el mensaje: {e.strerror}"}
        threading.Thread(target=self._responder, args=(chat, texto), daemon=True).start()
        return 202, {"id": chat["id"], "titulo": chat["titulo"]}

    def _responder(self, chat, texto):
        v = self.viernes
        historial = chat["historial"]
        previos = len(chat["mensajes"])
        try:
            v.neutralizar_firmas(historial)  # pudo contestar otro modelo la última vez
            v.recortar_historial(historial)
            v.procesar_orden(self.api_key, historial, texto)
        except Exception as e:
            v.log_evento(f"error en el chat: {e!r}")
            del historial[:]
            historial.extend(self._historial_de_mensajes(chat, previos - 1))
            self._cerrar_con_error()
        finally:
            with self.candado:
                nuevos = [m["texto"] for m in chat["mensajes"][previos:] if m["rol"] == "viernes"]
                chat["historial"] = historial_para_guardar(historial, nuevos[-1] if nuevos else "")
                try:
                    guardar(chat)
                except OSError as e:
                    v.log_evento(f"no pude guardar el chat: {e}")
                self.activo = None

    def _cerrar_con_error(self):
        try:
            self._agregar("aviso", "Algo falló y no pude terminar. El detalle está en ~/viernes/viernes.log.")
        except OSError:
            pass

    @staticmethod
    def _historial_de_mensajes(chat, hasta):
        """Rehace un historial válido, solo con texto, a partir de lo que se ve en pantalla."""
        salida = []
        for m in chat["mensajes"][:hasta]:
            rol = {"usuario": "user", "viernes": "model"}.get(m["rol"])
            if rol and (salida or rol == "user"):
                if salida and salida[-1]["role"] == rol:
                    salida[-1]["parts"].append({"text": m["texto"]})
                else:
                    salida.append({"role": rol, "parts": [{"text": m["texto"]}]})
        return salida


# ---------------------------------------------------------------------------
# Servidor
# ---------------------------------------------------------------------------
class _Servidor(ThreadingHTTPServer):
    daemon_threads = True
    motor = None
    clave = ""

    def handle_error(self, request, client_address):
        pass  # el navegador cerró la conexión


class _Manejador(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, *args):
        pass

    def _responder(self, codigo, datos, tipo="application/json; charset=utf-8"):
        cuerpo = datos if isinstance(datos, bytes) else json.dumps(datos, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(cuerpo)

    def _host_ok(self):
        """Solo direcciones de este celular (evita que otra web apunte su dominio a 127.0.0.1)."""
        puerto = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{puerto}", f"localhost:{puerto}")

    def _autorizado(self):
        recibida = self.headers.get("X-Viernes-Clave", "")
        if self._host_ok() and hmac.compare_digest(recibida.encode("utf-8"), self.server.clave.encode("utf-8")):
            return True
        self._responder(401, {"error": "Clave incorrecta. Abre el chat desde Termux con: viernes --chat"})
        return False

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/" and self._host_ok():
            try:
                with open(RUTA_PAGINA, "rb") as f:
                    self._responder(200, f.read(), "text/html; charset=utf-8")
            except OSError:
                self._responder(500, {"error": "Falta chat.html. Actualiza Viernes con git pull."})
            return
        if not url.path.startswith("/api/"):
            self._responder(404, {"error": "No existe"})
            return
        if not self._autorizado():
            return
        motor = self.server.motor
        if url.path == "/api/chats":
            self._responder(200, {"chats": listar(), "ocupado": motor.ocupado()})
        elif url.path.startswith("/api/chats/"):
            id_chat = url.path.rsplit("/", 1)[1]
            try:
                desde = max(0, int(parse_qs(url.query).get("desde", ["0"])[0]))
            except ValueError:
                desde = 0
            with motor.candado:
                chat = motor.leer(id_chat)
                datos = chat and {
                    "id": chat["id"], "titulo": chat["titulo"], "total": len(chat["mensajes"]),
                    "mensajes": chat["mensajes"][desde:], "ocupado": motor.ocupado(id_chat),
                }
            self._responder(200, datos) if datos else self._responder(404, {"error": "Esa conversación ya no existe."})
        else:
            self._responder(404, {"error": "No existe"})

    def do_POST(self):
        if not self._autorizado():
            return
        if self.path != "/api/mensajes":
            self._responder(404, {"error": "No existe"})
            return
        try:
            largo = int(self.headers.get("Content-Length", ""))
            if not 0 < largo <= MAX_CUERPO:
                raise ValueError
            datos = json.loads(self.rfile.read(largo))
            texto, id_chat = datos["texto"].strip(), datos.get("id") or ""
            if not texto or not isinstance(id_chat, str):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            self.close_connection = True
            self._responder(400, {"error": "Mensaje inválido o demasiado largo."})
            return
        if len(texto) > MAX_MENSAJE:
            self._responder(400, {"error": f"El mensaje pasa de {MAX_MENSAJE} caracteres."})
            return
        self._responder(*self.server.motor.enviar(id_chat, texto))

    def do_DELETE(self):
        if not self._autorizado():
            return
        if not self.path.startswith("/api/chats/"):
            self._responder(404, {"error": "No existe"})
        elif self.server.motor.borrar(self.path.rsplit("/", 1)[1]):
            self._responder(200, {"ok": True})
        else:
            self._responder(409, {"error": "Espera a que Viernes termine de responder."})


def crear_servidor(viernes, api_key, puerto=PUERTO):
    servidor = _Servidor(("127.0.0.1", puerto), _Manejador)
    servidor.clave = leer_clave()
    servidor.motor = Motor(viernes, api_key)
    return servidor


def _ya_abierto():
    """True si en el puerto ya responde un chat de Viernes con nuestra clave."""
    peticion = urllib.request.Request(
        f"http://127.0.0.1:{PUERTO}/api/chats", headers={"X-Viernes-Clave": leer_clave()}
    )
    try:
        with urllib.request.urlopen(peticion, timeout=3) as r:
            return "chats" in json.load(r)
    except (OSError, ValueError):
        return False


def _abrir_pagina():
    # La clave va detrás de #: el navegador no la envía por la red y la página la quita de la dirección.
    url = f"http://127.0.0.1:{PUERTO}/#clave={leer_clave()}"
    if shutil.which("termux-open-url"):
        subprocess.Popen(["termux-open-url", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("Abriendo el chat en el navegador…")
    else:
        print(f"Abre esta dirección en el navegador (no la compartas): {url}")


def iniciar(viernes, api_key):
    """Levanta el chat y lo abre en el navegador. Se queda corriendo hasta Ctrl+C."""
    try:
        servidor = crear_servidor(viernes, api_key)
    except OSError as e:
        if _ya_abierto():
            print("El chat ya estaba abierto.")
            _abrir_pagina()
            return True
        print(f"No pude abrir el chat en el puerto {PUERTO}: {e}")
        return False
    print("Chat de Viernes listo. Deja Termux abierto; para cerrarlo pulsa Ctrl+C.")
    _abrir_pagina()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nChat cerrado.")
    finally:
        servidor.server_close()
    return True
