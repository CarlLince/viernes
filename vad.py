"""Detecta cuándo empiezas y cuándo dejas de hablar, y corta la grabación en ese momento.

    import vad
    r = vad.grabar_hasta_silencio("/ruta/audio.m4a", maximo=15)
    # {"voz": True,  "segundos": 3.4, "razon": "silencio", ...}  hablaste y dejaste de hablar
    # {"voz": False, "segundos": 5.0, "razon": "sin_voz", ...}   nadie habló
    # None                                                      no se pudo: usa la grabación de siempre

Antes, una sola vez por celular:   python vad.py formatos   (descubre cómo oír en vivo)
Para probar y afinar:              python vad.py            (habla y calla; muestra qué detectó)

Cómo funciona: termux-microphone-record graba a un archivo que va creciendo. Si el archivo es
AAC "ADTS" o AMR, ffmpeg lo decodifica en vivo; si es un contenedor 3GP/MP4 con AMR, se sacan
los cuadros AMR del mdat a medida que se escriben. Un detector de volumen decide cuándo
empezaste y cuándo callaste. Al terminar deja el audio en `ruta` (m4a), como la grabación normal.
"""
import math
import os
import select
import shutil
import subprocess
import sys
import threading
import time
from array import array

DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(DIR, "vad_formato.txt")

# ---- Ajustes (afínalos con `python vad.py`) ----
RATE = 16000
MUESTRAS = 320            # un cuadro = 20 ms
PASO = MUESTRAS / RATE
INICIO_VOZ = 0.15         # segundos de voz seguida para dar por empezada la orden
FIN_SILENCIO = 1.0        # segundos callado, después de hablar, para terminar (sube a 1.3 si te corta)
ESPERA_INICIO = 5.0       # segundos máximos esperando a que empieces a hablar
UMBRAL_MIN = 350          # volumen mínimo (0 a 32767) para contar como voz
FACTOR_RUIDO = 2.5        # la voz debe superar este factor relativo al ruido de fondo
CALIBRACION = 20          # cuadros (0.4 s) para medir el ruido de fondo inicial
RUIDO_MAX_INICIAL = 450   # tope del ruido inicial si hablas de inmediato (protege inicio)
RUIDO_MAX_ALTO = 10000    # tope máximo del piso de ruido en ambientes muy ruidosos
VENTANA_RUIDO = 150       # cuadros de ventana móvil para medir el piso de ruido (~3 segundos)
VENTANA_ESTABLE = 100     # cuadros (~2 s) para verificar estabilidad de señal ruidosa
VARIACION_MAX_ESTABLE = 0.45  # coef de variación máximo (std/mean) para considerar ruido estable

# Formatos que se prueban, del mejor al peor: (codificador, extensión)
FORMATOS = [("aac", ".aac"), ("amr_wb", ".3gp"), ("amr_nb", ".3gp")]


class Detector:
    """Decide, cuadro por cuadro, cuándo empieza y cuándo termina la voz adaptándose al ruido."""

    def __init__(self, maximo=15.0):
        self.maximo = maximo
        self.t = 0.0
        self.n_cuadros = 0
        self.ruido = None
        self.empezo = False
        self.fin = False
        self.razon = None
        self.t_inicio = None
        self.t_fin = None
        self.cuadro_inicio = None
        self.cuadro_fin = None
        self.pico = 0.0
        self._calib = []
        self._hist_rms = []
        self._voz_seguida = 0.0
        self._silencio = 0.0

    @property
    def umbral(self):
        return max(UMBRAL_MIN, (self.ruido or 0.0) * FACTOR_RUIDO)

    def _actualizar_piso_ruido(self, rms):
        self._hist_rms.append(rms)
        if len(self._hist_rms) > VENTANA_RUIDO:
            self._hist_rms.pop(0)

        # 1. Percentil bajo (p10) de los últimos ~3 s
        v_ord = sorted(self._hist_rms)
        p10 = v_ord[max(0, int(len(v_ord) * 0.10))]

        # 2. Evaluación de estabilidad en los últimos ~2 s
        estabilizar = False
        if len(self._hist_rms) >= VENTANA_ESTABLE:
            sub = self._hist_rms[-VENTANA_ESTABLE:]
            prom = sum(sub) / len(sub)
            if prom > 0:
                var = sum((x - prom) ** 2 for x in sub) / len(sub)
                desv = math.sqrt(var)
                if (desv / prom) < VARIACION_MAX_ESTABLE:
                    estabilizar = True

        # Si no estamos en medio de una voz activa o si la señal es un ruido ambiental estable
        if not self.empezo or estabilizar:
            nuevo_piso = min(max(p10, prom if estabilizar else p10), RUIDO_MAX_ALTO)
            if self.ruido is None:
                self.ruido = nuevo_piso
            else:
                # Transición suave
                self.ruido = self.ruido * 0.9 + nuevo_piso * 0.1

    def procesar(self, rms):
        if self.fin:
            return
        self.t += PASO
        self.n_cuadros += 1
        self.pico = max(self.pico, rms)

        if self.ruido is None:
            self._calib.append((self.t, rms))
            if len(self._calib) < CALIBRACION:
                return
            niveles = sorted(r for _, r in self._calib if r > 1.0) or [0.0]
            piso_ini = niveles[len(niveles) // 10]
            self.ruido = min(piso_ini, RUIDO_MAX_INICIAL)
            pendientes, self._calib = self._calib, []
            for t_item, r_item in pendientes:
                self._hist_rms.append(r_item)
                self._evaluar(t_item, r_item)
            return

        self._actualizar_piso_ruido(rms)
        self._evaluar(self.t, rms)

    def _evaluar(self, t, rms):
        if self.fin:
            return

        if not self.empezo:
            if rms > self.umbral:
                self._voz_seguida += PASO
                if self._voz_seguida >= INICIO_VOZ:
                    self.empezo = True
                    self.t_inicio = t - self._voz_seguida
                    self.cuadro_inicio = max(0, self.n_cuadros - int(self._voz_seguida / PASO))
                    self._silencio = 0.0
            else:
                self._voz_seguida = 0.0

            if not self.empezo and t >= ESPERA_INICIO:
                self.fin = True
                self.razon = "sin_voz"
                return

        else:
            if rms > self.umbral * 0.6:
                self._silencio = 0.0
            else:
                self._silencio += PASO
                if self._silencio >= FIN_SILENCIO:
                    self.fin = True
                    self.t_fin = t
                    self.cuadro_fin = self.n_cuadros
                    self.razon = "silencio"
                    return

        if t >= self.maximo:
            self.fin = True
            self.razon = "maximo"


def _rms(muestras):
    if not muestras:
        return 0.0
    return math.sqrt(sum(x * x for x in muestras) / len(muestras))


def _limpiar(*rutas):
    for r in rutas:
        try:
            os.remove(r)
        except OSError:
            pass


def _parar_grabacion():
    try:
        subprocess.run(["termux-microphone-record", "-q"], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _parar_en_segundo_plano():
    threading.Thread(target=_parar_grabacion, daemon=True).start()


def _tipo_de_archivo(ruta):
    """'adts' y 'amr' (sin contenedor) se oyen en vivo directo; 'contenedor' es mp4/3gp."""
    try:
        with open(ruta, "rb") as f:
            cab = f.read(16)
    except OSError:
        return "vacío"
    if len(cab) < 8:
        return "vacío"
    if cab[0] == 0xFF and (cab[1] & 0xF0) == 0xF0:
        return "adts"
    if cab[4:8] == b"ftyp":
        return "contenedor"
    if cab.startswith(b"#!AMR"):
        return "amr"
    return "otro"


def _inicio_mdat(ruta):
    """Posición donde empiezan los datos del mdat (None si todavía no se ve)."""
    try:
        with open(ruta, "rb") as f:
            pos = 0
            for _ in range(10):
                f.seek(pos)
                cab = f.read(16)
                if len(cab) < 8:
                    return None
                tam = int.from_bytes(cab[:4], "big")
                largo = 8
                if tam == 1 and len(cab) >= 16:
                    tam = int.from_bytes(cab[8:16], "big")
                    largo = 16
                if cab[4:8] == b"mdat":
                    return pos + largo
                if tam < 8:
                    return None
                pos += tam
    except OSError:
        return None
    return None


def _alimentar(vivo, enc, stdin, parar):
    """Hilo: pasa a ffmpeg los cuadros AMR que Android va escribiendo dentro del mdat."""
    magia = b"#!AMR-WB\n" if enc == "amr_wb" else b"#!AMR\n"
    try:
        inicio = None
        while inicio is None and not parar.is_set():
            inicio = _inicio_mdat(vivo)
            if inicio is None:
                time.sleep(0.03)
        if parar.is_set():
            return
        stdin.write(magia)
        stdin.flush()
        pos = inicio
        with open(vivo, "rb") as f:
            while not parar.is_set():
                f.seek(pos)
                datos = f.read(4096)
                if datos:
                    stdin.write(datos)
                    stdin.flush()
                    pos += len(datos)
                else:
                    time.sleep(0.02)
    except (OSError, ValueError):
        pass   # ffmpeg ya se cerró
    finally:
        try:
            stdin.close()
        except (OSError, ValueError):
            pass


def _abrir_fuente(vivo, enc, tipo):
    """Arranca ffmpeg para decodificar en vivo. Devuelve (proceso, evento_de_parada) o None."""
    salida = ["-f", "s16le", "-ar", str(RATE), "-ac", "1", "-flush_packets", "1", "pipe:1"]
    parar = threading.Event()
    if tipo in ("adts", "amr"):
        cmd = ["ffmpeg", "-loglevel", "quiet", "-fflags", "nobuffer", "-probesize", "4096",
               "-analyzeduration", "100000", "-follow", "1", "-i", "file:" + vivo] + salida
        entrada = subprocess.DEVNULL
    elif tipo == "contenedor" and enc in ("amr_wb", "amr_nb"):
        cmd = ["ffmpeg", "-loglevel", "quiet", "-fflags", "nobuffer", "-probesize", "64",
               "-analyzeduration", "0", "-f", "amr", "-i", "pipe:0"] + salida
        entrada = subprocess.PIPE
    else:
        return None
    try:
        proc = subprocess.Popen(cmd, stdin=entrada, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    if entrada == subprocess.PIPE:
        threading.Thread(target=_alimentar, args=(vivo, enc, proc.stdin, parar), daemon=True).start()
    return proc, parar


def _cerrar_fuente(proc, parar):
    parar.set()
    proc.kill()
    try:
        proc.wait(timeout=2)
    except subprocess.SubprocessError:
        pass


def _formato_elegido():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            enc, ext = f.read().split()
            return enc, ext
    except (OSError, ValueError):
        return None


def _guardar_m4a(pcm, destino):
    """Guarda el audio ya decodificado (PCM 16 kHz mono) como m4a en `destino`."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1",
             "-i", "pipe:0", "-c:a", "aac", "-b:a", "48k", destino],
            input=pcm,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and os.path.exists(destino) and os.path.getsize(destino) > 0


def _iniciar_grabacion(vivo, enc, maximo):
    """Arranca el grabador y espera a que aparezca el archivo. Devuelve su tipo o None."""
    for _ in range(2):
        try:
            p = subprocess.Popen(
                ["termux-microphone-record", "-f", vivo, "-e", enc, "-l", str(int(maximo) + 3)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            threading.Thread(target=p.wait, daemon=True).start()
        except OSError:
            return None
        t0 = time.time()
        tipo = "vacío"
        while time.time() - t0 < 2.5 and tipo == "vacío":
            tipo = _tipo_de_archivo(vivo)
            time.sleep(0.03)
        if tipo != "vacío":
            return tipo
        _parar_grabacion()      # quizá había una grabación anterior sin cerrar
        time.sleep(0.3)
    return None


# ---------------------------------------------------------------------------------------------
# Oír por la app Viernes Escucha. Sirve en teléfonos donde la grabadora de Termux:API no deja oír
# en vivo (por ejemplo MIUI): la app abre el micrófono y manda el audio crudo por 127.0.0.1:47632.
# Se usa solo si falta vad_formato.txt (o si pones VIERNES_MIC=app); con VIERNES_MIC=termux se evita.
# ---------------------------------------------------------------------------------------------
import json
import socket

# Quien esté oyendo se detiene al activarla (como si nadie hubiera hablado).
CORTAR = threading.Event()
PUERTO_APP = int(os.environ.get("VIERNES_MIC_PUERTO", "47632"))
CLAVE_APP = os.path.expanduser("~/.viernes/pantalla_token")
ANTES_VOZ = 15            # cuadros (0.3 s) que se conservan antes de que empieces a hablar
DESPUES_VOZ = 15          # cuadros (0.3 s) que se conservan después de tu última palabra


def _usar_app():
    elegido = os.environ.get("VIERNES_MIC", "").strip().lower()
    if elegido in ("app", "termux"):
        return elegido == "app"
    return not os.path.exists(CONFIG)


def _rms_cuadro(cuadro):
    muestras = array("h")
    muestras.frombytes(cuadro)
    if sys.byteorder == "big":
        muestras.byteswap()
    return math.sqrt(sum(m * m for m in muestras) / len(muestras)) if muestras else 0.0


def _guardar_pcm(pcm, destino):
    """Deja el audio en `destino` (m4a), como la grabación normal."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "-",
             "-c:a", "aac", "-b:a", "48k", destino],
            input=bytes(pcm), capture_output=True, timeout=30)
        return r.returncode == 0 and os.path.exists(destino)
    except (OSError, subprocess.SubprocessError):
        return False


def _grabar_con_app(ruta, maximo):
    """Oye por la app hasta que dejes de hablar. Devuelve lo mismo que grabar_hasta_silencio, o None."""
    if not _usar_app():
        return None
    try:
        with open(CLAVE_APP, encoding="utf-8") as f:
            clave = f.read().strip()
    except OSError:
        return None
    t0 = time.time()
    try:
        s = socket.create_connection(("127.0.0.1", PUERTO_APP), timeout=1.5)
    except OSError:
        return None
    cuadro_bytes = MUESTRAS * 2
    pcm = bytearray()
    det = Detector(maximo=maximo)
    primero = None
    visto = 0.0
    try:
        s.sendall((json.dumps({"t": clave, "c": "mic"}) + "\n").encode("utf-8"))
        s.settimeout(3.0)
        saludo = b""
        while len(saludo) < 4:
            trozo = s.recv(4 - len(saludo))
            if not trozo:
                return None
            saludo += trozo
        if saludo != b"VMIC":
            return None
        pendiente = b""
        while not det.fin:
            if CORTAR.is_set():
                return {"voz": False, "segundos": round(det.t, 2), "razon": "cortado"}
            try:
                trozo = s.recv(4096)
            except OSError:
                trozo = b""
            if not trozo:
                det.razon = det.razon or "corte"
                break
            if primero is None:
                primero = time.time() - t0
            pendiente += trozo
            while not det.fin and len(pendiente) >= cuadro_bytes:
                cuadro, pendiente = pendiente[:cuadro_bytes], pendiente[cuadro_bytes:]
                pcm += cuadro
                nivel = _rms_cuadro(cuadro)
                visto = max(visto, nivel)
                if det.n_cuadros == CALIBRACION + 25 and visto == 0.0:
                    return None                      # el micrófono de la app llegó mudo
                det.procesar(nivel)
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass

    if det.n_cuadros == 0 or (det.razon == "corte" and not det.empezo):
        return None
    t1 = time.time()
    razon = det.razon or ("silencio" if det.fin else "corte")
    voz = det.empezo
    if voz:
        arranca_cuadro = det.cuadro_inicio or 0
        ultima_cuadro = (det.cuadro_fin - int(FIN_SILENCIO / PASO)) if det.cuadro_fin else det.n_cuadros
        ini = max(0, arranca_cuadro - ANTES_VOZ) * cuadro_bytes
        fin = len(pcm) if razon in ("maximo", "corte") else min(len(pcm), (ultima_cuadro + DESPUES_VOZ) * cuadro_bytes)
        recorte = pcm[ini:fin]
        if not _guardar_pcm(recorte, ruta):
            return None
        segundos = len(recorte) / 2 / RATE
    else:
        segundos = round(det.t, 2)

    return {
        "voz": voz, "segundos": round(segundos, 2), "razon": razon,
        "ruido": int(det.ruido or 0), "umbral": int(det.umbral), "pico": int(det.pico),
        "arranque": round(primero or 0.0, 2),
        "habla_de": round(det.t_inicio or 0.0, 2),
        "habla_hasta": round((det.t_fin - FIN_SILENCIO) if det.t_fin else det.t, 2),
        "cierre": round(time.time() - t1, 2),
    }


def grabar_hasta_silencio(ruta, maximo=15.0):
    """Oye hasta que dejes de hablar: por la app Viernes Escucha si hace falta, si no por Termux:API."""
    r = _grabar_con_app(ruta, maximo)
    if r is not None:
        return r
    return _grabar_hasta_silencio_termux(ruta, maximo)


def _grabar_hasta_silencio_termux(ruta, maximo=15.0):
    """Graba hasta que dejes de hablar. Ver el principio del archivo para los resultados."""
    t_ini = time.time()
    formato = _formato_elegido()
    if not formato or not shutil.which("ffmpeg") or not shutil.which("termux-microphone-record"):
        return None
    enc, ext = formato
    vivo = os.path.splitext(ruta)[0] + "_vivo" + ext
    _limpiar(ruta, vivo)
    tipo = _iniciar_grabacion(vivo, enc, maximo)
    fuente = _abrir_fuente(vivo, enc, tipo) if tipo else None
    if fuente is None:
        _parar_en_segundo_plano()
        _limpiar(vivo)
        return None
    proc, parar = fuente

    det = Detector(maximo=maximo)
    buf = b""
    todo = bytearray()
    fd = proc.stdout.fileno()
    t_grab = time.time()
    ultimo_dato = t_grab
    t_primer = None
    razon = None
    t_fin_det = t_grab
    try:
        while not det.fin:
            if CORTAR.is_set():
                det.empezo = False
                razon = "cortado"
                break
            if time.time() - t_grab >= maximo + 1.0:
                det.fin = True
                det.razon = "maximo"
            elif select.select([fd], [], [], 0.1)[0]:
                datos = os.read(fd, 4096)
                if not datos:
                    razon = "error"
                    break
                if t_primer is None:
                    t_primer = time.time() - t_ini
                ultimo_dato = time.time()
                buf += datos
                todo += datos
                while len(buf) >= MUESTRAS * 2 and not det.fin:
                    cuadro, buf = buf[: MUESTRAS * 2], buf[MUESTRAS * 2:]
                    m = array("h")
                    m.frombytes(cuadro)
                    if sys.byteorder == "big":
                        m.byteswap()
                    det.procesar(_rms(m))
            elif time.time() - ultimo_dato > 2.5:
                razon = "error"
                break
    finally:
        t_fin_det = time.time()
        _cerrar_fuente(proc, parar)
        _parar_en_segundo_plano()      # no se espera a que Android cierre el grabador

    razon = det.razon or razon or "error"

    info = {
        "segundos": round(det.t, 1),
        "razon": razon,
        "ruido": int(det.ruido or 0),
        "umbral": int(det.umbral),
        "pico": int(det.pico),
        "arranque": round(t_primer or 0.0, 1),
    }
    _limpiar(vivo)
    if razon == "error":
        return None
    if not det.empezo:
        info.update(voz=False, razon="sin_voz")
        return info
    # Se guarda lo que ya se decodificó en vivo (sin esperar a que Android cierre su archivo),
    # recortando el silencio de los extremos.
    ini = max(0.0, (det.t_inicio or 0.0) - 0.4)
    fin = (det.t_fin - FIN_SILENCIO + 0.5) if det.t_fin else det.t
    fin = max(fin, ini + 0.5)
    pcm = bytes(todo[int(ini * RATE) * 2: int(fin * RATE) * 2])
    if not _guardar_m4a(pcm, ruta):
        return None
    info["voz"] = True
    info["habla_de"] = round(det.t_inicio or 0.0, 1)
    info["habla_hasta"] = round(det.t_fin - FIN_SILENCIO, 1) if det.t_fin else round(det.t, 1)
    info["cierre"] = round(time.time() - t_fin_det, 1)
    return info


def _decodificar(ruta):
    """Decodifica un archivo terminado a PCM 16 kHz mono (para comparar). None si falla."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-loglevel", "quiet", "-i", ruta, "-f", "s16le", "-ar", str(RATE), "-ac", "1", "pipe:1"],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None


def _coincide(en_vivo, terminado):
    """¿El audio decodificado en vivo es el mismo que el del archivo ya terminado?"""
    a = array("h")
    a.frombytes(en_vivo[: len(en_vivo) // 2 * 2])
    b = array("h")
    b.frombytes(terminado[: len(terminado) // 2 * 2])
    if len(a) < 8000 or len(b) < 8000:
        return False
    if a[:8000] == b[:8000]:
        return True
    patron = a[2000:4000]           # por si el archivo terminado trae un pequeño desfase
    for lag in range(-4800, 4801):
        ini = 2000 + lag
        if 0 <= ini and ini + 2000 <= len(b) and b[ini:ini + 2000] == patron:
            return True
    return False


def _prueba_en_vivo(enc, ext, segundos=2.5):
    ruta = os.path.join(DIR, "vad_prueba" + ext)
    _limpiar(ruta)
    _parar_grabacion()
    try:
        subprocess.run(["termux-microphone-record", "-f", ruta, "-e", enc, "-l", str(int(segundos) + 2)],
                       capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "no se pudo iniciar la grabación (¿está instalado termux-api?)", False
    t0 = time.time()
    tipo = "vacío"
    while time.time() - t0 < 2.5 and tipo == "vacío":
        tipo = _tipo_de_archivo(ruta)
        time.sleep(0.05)
    fuente = _abrir_fuente(ruta, enc, tipo)
    if fuente is None:
        _parar_grabacion()
        _limpiar(ruta)
        return "archivo tipo '%s': no se puede oír en vivo" % tipo, False
    proc, parar = fuente
    fd = proc.stdout.fileno()
    en_vivo = b""
    inicio = time.time()
    while time.time() - inicio < segundos:
        if select.select([fd], [], [], 0.1)[0]:
            datos = os.read(fd, 65536)
            if not datos:
                break
            en_vivo += datos
    _cerrar_fuente(proc, parar)
    _parar_grabacion()
    audio = len(en_vivo) / 2 / RATE
    if audio < 0.5 * segundos:
        _limpiar(ruta)
        return "tipo '%s': solo %.1f s de audio en vivo" % (tipo, audio), False
    if tipo != "contenedor":
        _limpiar(ruta)
        return "tipo '%s': %.1f s de audio en vivo" % (tipo, audio), True
    # En un contenedor 3GP/MP4 se comprueba que los cuadros sacados del mdat sean los correctos,
    # comparando con la decodificación normal del archivo ya terminado.
    terminado = None
    for _ in range(5):
        time.sleep(0.5)   # Android tarda un poco en cerrar el archivo
        terminado = _decodificar(ruta)
        if terminado:
            break
    _limpiar(ruta)
    if terminado is None or not _coincide(en_vivo, terminado):
        return "tipo '%s': %.1f s de audio, pero NO coincide con la grabación terminada" % (tipo, audio), False
    return "tipo '%s': %.1f s de audio en vivo, igual a la grabación terminada" % (tipo, audio), True


def diagnostico():
    """Prueba cada formato y guarda el primero que se puede oír en vivo."""
    print("Probando formatos de audio (unos 6 s cada uno). Habla durante la prueba.")
    elegido = None
    for enc, ext in FORMATOS:
        print("  %-7s " % enc, end="", flush=True)
        mensaje, sirve = _prueba_en_vivo(enc, ext)
        print("%s -> %s" % (mensaje, "SIRVE" if sirve else "no sirve"))
        if sirve:
            elegido = (enc, ext)
            break
    _parar_grabacion()
    if elegido:
        with open(CONFIG, "w", encoding="utf-8") as f:
            f.write("%s %s\n" % elegido)
        print("\nFormato elegido: %s (%s). Ya puedes probar:  python vad.py" % elegido)
        return True
    _limpiar(CONFIG)
    print("\nNingún formato se pudo oír en vivo en este celular. Pásame esta salida.")
    return False


def prueba():
    if not _formato_elegido() and not _usar_app():
        print("Primero corre:  python vad.py formatos")
        return
    ruta = os.path.join(DIR, "vad_prueba.m4a")
    print("Habla y luego calla; termina solo (máximo 10 s)...")
    t = time.time()
    r = grabar_hasta_silencio(ruta, maximo=10)
    print("Resultado:", r)
    print("Tardó %.1f s en total." % (time.time() - t))
    if r is None:
        print("No pudo oír en vivo; Viernes usaría la grabación de siempre.")
        return
    print("Piso de ruido=%d, umbral=%d, pico=%d, razón=%s" % (r["ruido"], r["umbral"], r["pico"], r["razon"]))
    if r["voz"]:
        print("Desglose: el grabador tardó %.1f s en dar audio | hablaste de %.1f s a %.1f s | "
              "cerrar y guardar tardó %.1f s" % (r["arranque"], r["habla_de"], r["habla_hasta"], r["cierre"]))
    if r["voz"]:
        print("Audio guardado en", ruta, "(se borra al volver a probar).")


if __name__ == "__main__":
    if sys.argv[1:2] == ["formatos"]:
        sys.exit(0 if diagnostico() else 1)
    prueba()
