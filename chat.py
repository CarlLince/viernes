"""Chat escrito de Viernes: una página web en el propio celular. Hablar es opcional.

Se abre con:  viernes --chat

La página (chat.html) y la notificación de la app Viernes Escucha hablan con este servidor, que usa
el mismo agente que la voz. Las conversaciones se guardan en ~/.viernes/chats, un archivo por
conversación.

Voz: está apagada hasta que se enciende (se recuerda en ~/.viernes/chat_voz). Aparte, al oír
«viernes» la app avisa por el puerto 47650 y aquí empieza una conversación por voz.

Seguridad: este servidor permite ejecutar comandos, así que solo escucha en 127.0.0.1, exige una
clave en cada petición (~/.viernes/chat_token, o la que la app deriva de su vínculo con Termux) y
rechaza las que vengan de otras páginas.
"""
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import socket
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
RUTA_VOZ = os.path.join(DIR_DATOS, "chat_voz")
RUTA_VINCULO = os.path.join(DIR_DATOS, "pantalla_token")  # lo crea la app al vincularse con Termux
RUTA_PAGINA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat.html")
MAX_MENSAJE = 20000  # caracteres por mensaje
MAX_CUERPO = 200000  # bytes por petición
MAX_VOZ = 500  # caracteres que se leen en voz alta de una respuesta larga
ESPERA_TURNO = 240  # segundos que una orden de la notificación o de la voz espera a la anterior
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


def clave_app():
    """Clave que usa la app Viernes Escucha: sale del vínculo que ya comparte con Termux ("" si no hay)."""
    try:
        with open(RUTA_VINCULO, encoding="utf-8") as f:
            vinculo = f.read().strip()
    except OSError:
        return ""
    return hmac.new(vinculo.encode("utf-8"), b"viernes-chat", hashlib.sha256).hexdigest() if vinculo else ""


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


def para_voz(texto):
    """Lo que se lee en voz alta: sin código ni enlaces, y solo el principio si es largo."""
    texto = re.sub(r"```.*?(?:```|\Z)", "\n", texto, flags=re.S)
    texto = re.sub(r"https?://\S+", "un enlace", texto)
    texto = re.sub(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+", "", texto)
    texto = re.sub(r"(?<=[^\s.,:;!?…])\s*\n+", ". ", texto.strip())  # cada línea, una pausa
    texto = re.sub(r"\s+", " ", texto).strip()
    if len(texto) > MAX_VOZ:
        corte = max(texto.rfind(s, 0, MAX_VOZ) for s in (". ", "? ", "! "))
        texto = texto[:corte + 1 if corte > 80 else texto.rfind(" ", 0, MAX_VOZ)].rstrip(" ,;:") + " El resto está en el chat."
    return texto


# ---------------------------------------------------------------------------
# Motor: une la página con el agente de viernes.py
# ---------------------------------------------------------------------------
class Motor:
    """Atiende una orden a la vez con el agente de siempre, escribiendo y, si se pide, también hablando."""

    def __init__(self, viernes, api_key):
        self.viernes = viernes
        self.api_key = api_key
        self.candado = threading.RLock()
        self.cambio = threading.Condition(self.candado)
        self.version = int(time.time() * 1000)  # crece con cada cambio, también entre reinicios
        self.activo = None  # conversación que se está respondiendo
        recientes = listar()
        self.ultimo = recientes[0]["id"] if recientes else ""  # la que muestra la notificación
        self.voz = self._leer_voz()
        self.sesion = False  # conversación por voz en marcha
        self.escuchando = self.hablando = False
        self.nota = ""  # aviso pasajero para la notificación
        self.app_vista = 0.0  # última vez que se conectó la app
        self.por_decir = queue.Queue()
        viernes.SALIDA = self._salida
        viernes.CONFIRMAR = self._confirmar
        threading.Thread(target=self._hablar_en_orden, daemon=True).start()

    def _poner(self, **valores):
        """Cambia el estado y avisa a la página y a la notificación, que están esperando."""
        with self.candado:
            for nombre, valor in valores.items():
                setattr(self, nombre, valor)
            self.version += 1
            self.cambio.notify_all()

    def estado(self, version=None, espera=0.0):
        """Lo que necesita la notificación. Con `version`, espera a que haya algo distinto."""
        with self.candado:
            if version == self.version and espera > 0:
                self.cambio.wait_for(lambda: self.version != version, espera)
            chat = self.leer(self.ultimo) or {"id": "", "titulo": "", "mensajes": []}
            fase = ("escuchando" if self.escuchando else "hablando" if self.hablando
                    else "pensando" if self.activo is not None else "reposo")
            return {
                "version": self.version, "fase": fase, "sesion": self.sesion, "voz": self.voz, "nota": self.nota,
                "ocupado": self.activo is not None, "app": time.time() - self.app_vista < 40,
                "id": chat["id"], "titulo": chat["titulo"],
                "mensajes": [{**m, "texto": m["texto"][:1000]} for m in chat["mensajes"][-6:]],
            }

    # ---- voz
    @staticmethod
    def _leer_voz():
        try:
            with open(RUTA_VOZ, encoding="utf-8") as f:
                return f.read().strip() == "si"
        except OSError:
            return False

    def poner_voz(self, activa):
        self._poner(voz=activa)
        if not activa:
            self.viernes.callar()
        try:
            _escribir_privado(RUTA_VOZ, "si" if activa else "no")
        except OSError as e:
            self.viernes.log_evento(f"no pude recordar la voz del chat: {e}")

    def _hablar_en_orden(self):
        while True:
            texto = self.por_decir.get()
            try:
                texto = para_voz(texto)
                if self.voz and texto:
                    self._poner(hablando=True)
                    self.viernes.decir(texto)
            except Exception as e:
                self.viernes.log_evento(f"error al hablar en el chat: {e!r}")
            finally:
                self._poner(hablando=False)
                self.por_decir.task_done()

    def despertar(self):
        """Empieza a escuchar órdenes por voz. False si ya lo estaba haciendo."""
        with self.candado:
            if self.sesion:
                return False
            self._poner(sesion=True, nota="")
        threading.Thread(target=self._conversar, daemon=True).start()
        return True

    def _conversar(self):
        """Oye una orden, la responde y vuelve a oír, hasta que nadie diga nada."""
        v, nota, fallos = self.viernes, "", 0
        try:
            v.callar()
            self.por_decir.join()
            time.sleep(0.4)  # deja pasar el pitido de la app
            while True:
                self._poner(escuchando=True)
                try:
                    texto = v.escuchar_voz(v.SEGUNDOS_GRABACION)
                finally:
                    self._poner(escuchando=False)
                if texto == "SIN_VOZ" or (texto and v.es_salida(texto)):
                    break
                if not texto:
                    fallos += 1
                    if fallos == 2:
                        nota = "No te entendí. Di «viernes» para intentarlo otra vez."
                        break
                    continue
                fallos = 0
                codigo, datos = self.enviar(self.ultimo, texto, hablado=True, espera=ESPERA_TURNO)
                if codigo == 404:
                    codigo, datos = self.enviar("", texto, hablado=True, espera=ESPERA_TURNO)
                if codigo != 202:
                    nota = datos["error"]
                    break
                with self.candado:
                    self.cambio.wait_for(lambda: self.activo is None)
                self.por_decir.join()
        except Exception as e:
            v.log_evento(f"error en la voz del chat: {e!r}")
            nota = "La voz falló. El detalle está en ~/viernes/viernes.log."
        finally:
            self._poner(sesion=False, nota=nota)

    def oir_despertar(self, puerto):
        """Atiende el aviso de la app («viernes») en el mismo puerto que usa el modo voz."""
        while True:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as servidor:
                    if os.name != "nt":
                        servidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    servidor.bind(("127.0.0.1", puerto))
                    servidor.listen(2)
                    while True:
                        self._atender_despertar(servidor.accept()[0])
            except OSError:
                time.sleep(5)  # lo tiene el modo voz: se reintenta

    def _atender_despertar(self, conexion):
        with conexion:
            try:
                conexion.settimeout(2)
                if b"despertar" in conexion.recv(1024).lower():
                    self.despertar()  # antes de contestar: así la app ya ve la conversación abierta
                    conexion.sendall(b"VIERNES-OK chat\n")
            except OSError:
                pass

    # ---- mensajes

    def _agregar(self, rol, texto):
        with self.candado:
            ahora = time.time()
            self.activo["mensajes"].append({"rol": rol, "texto": texto, "hora": ahora})
            self.activo["actualizado"] = ahora
            guardar(self.activo)
            self._poner(nota="")

    def _salida(self, texto, tipo="viernes"):
        self._agregar(tipo, texto)
        if tipo == "viernes" and self.voz:
            self.por_decir.put(texto)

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
                if id_chat == self.ultimo:
                    recientes = listar()
                    self._poner(ultimo=recientes[0]["id"] if recientes else "")
            return True

    def enviar(self, id_chat, texto, hablado=False, espera=0.0):
        """Empieza a responder en segundo plano. Devuelve (código HTTP, datos)."""
        with self.candado:
            if not self.cambio.wait_for(lambda: self.activo is None, espera):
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
                self._poner(activo=None)
                return 500, {"error": f"No pude guardar el mensaje: {e.strerror}"}
            self._poner(ultimo=chat["id"])
        threading.Thread(target=self._responder, args=(chat, texto, hablado), daemon=True).start()
        return 202, {"id": chat["id"], "titulo": chat["titulo"]}

    def _responder(self, chat, texto, hablado):
        v = self.viernes
        v.HABLADO = hablado and self.voz  # si se va a oír, contesta corto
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
                self._poner(activo=None)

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
        recibida = self.headers.get("X-Viernes-Clave", "").encode("utf-8")
        if self._host_ok():
            if hmac.compare_digest(recibida, self.server.clave.encode("utf-8")):
                return True
            app = clave_app()
            if app and hmac.compare_digest(recibida, app.encode("utf-8")):
                self.server.motor.app_vista = time.time()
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
        if url.path == "/api/estado":
            consulta = parse_qs(url.query)
            try:
                version = int(consulta.get("version", ["-1"])[0])
                espera = min(25.0, max(0.0, float(consulta.get("espera", ["0"])[0])))
            except ValueError:
                version, espera = -1, 0.0
            self._responder(200, motor.estado(version, espera))
        elif url.path == "/api/chats":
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
        if self.path not in ("/api/mensajes", "/api/voz", "/api/cerrar"):
            self._responder(404, {"error": "No existe"})
            return
        try:
            largo = int(self.headers.get("Content-Length", ""))
            if not 0 < largo <= MAX_CUERPO:
                raise ValueError
            datos = json.loads(self.rfile.read(largo))
            if self.path == "/api/voz":
                if not isinstance(datos["activa"], bool):
                    raise ValueError
                self.server.motor.poner_voz(datos["activa"])
                self._responder(200, {"voz": datos["activa"]})
                return
            if self.path == "/api/cerrar":
                self._responder(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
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
        espera = ESPERA_TURNO if datos.get("esperar") is True else 0
        self._responder(*self.server.motor.enviar(id_chat, texto, espera=espera))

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


def _consultar_estado():
    """Estado del chat que ya responde en el puerto con nuestra clave, o None."""
    peticion = urllib.request.Request(
        f"http://127.0.0.1:{PUERTO}/api/estado", headers={"X-Viernes-Clave": leer_clave()}
    )
    try:
        with urllib.request.urlopen(peticion, timeout=3) as r:
            datos = json.load(r)
        return datos if "version" in datos else None
    except (OSError, ValueError):
        return None


def _abrir_url(url):
    subprocess.Popen(["termux-open-url", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _abrir_pagina():
    """Abre el chat en la app Viernes Escucha si está vinculada; si no contesta, en el navegador."""
    # La clave va detrás de #: el navegador no la envía por la red y la página la quita de la dirección.
    url = f"http://127.0.0.1:{PUERTO}/#clave={leer_clave()}"
    if not shutil.which("termux-open-url"):
        print(f"Abre esta dirección en el navegador (no la compartas): {url}")
        return
    if clave_app():
        _abrir_url("viernes://chat")
        limite = time.time() + 6
        while time.time() < limite:
            time.sleep(0.5)
            if (_consultar_estado() or {}).get("app"):
                print("Chat abierto en la app Viernes Escucha.")
                return
    _abrir_url(url)
    print("Abriendo el chat en el navegador…")


def iniciar(viernes, api_key, abrir=True):
    """Levanta el chat y lo abre. Se queda corriendo hasta Ctrl+C o hasta que la app lo cierre."""
    try:
        servidor = crear_servidor(viernes, api_key)
    except OSError as e:
        if _consultar_estado():
            print("El chat ya estaba abierto.")
            if abrir:
                _abrir_pagina()
            return True
        print(f"No pude abrir el chat en el puerto {PUERTO}: {e}")
        return False
    # Termux:API no puede grabar si Termux no está a la vista; el micrófono de la app sí.
    os.environ.setdefault("VIERNES_MIC", "app")
    threading.Thread(target=servidor.motor.oir_despertar, args=(viernes.PUERTO_DESPERTAR,), daemon=True).start()
    print("Chat de Viernes listo. Deja Termux abierto; para cerrarlo pulsa Ctrl+C.")
    if abrir:
        threading.Thread(target=_abrir_pagina, daemon=True).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        viernes.callar()
        servidor.server_close()
    print("\nChat cerrado.")
    return True
