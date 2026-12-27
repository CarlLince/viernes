import json
import os
import subprocess
import tempfile
from pathlib import Path

from imagenes import ErrorImagen, _guardar

RUTA_SCRIPT = Path(
    os.getenv("VIERNES_VENICE_SCRIPT", "~/perchance-bot/index.js")
).expanduser()


def generar_imagen_venice_bot(
    descripcion: str,
    modelo: str = "venice-uncensored-1-2",
    forma: str = "cuadrada",
    timeout: int = 180,
) -> Path:
    """Invoca ~/perchance-bot/index.js sin shell y guarda el resultado en Viernes."""
    prompt = (descripcion or "").strip()
    if not prompt:
        raise ErrorImagen("El prompt para Venice está vacío.")
    if not RUTA_SCRIPT.is_file():
        raise ErrorImagen(f"No existe el script de Venice en {RUTA_SCRIPT}.")

    with tempfile.TemporaryDirectory(prefix="viernes_venice_") as tmp_dir:
        env = os.environ.copy()
        env["VENICE_OUT_DIR"] = tmp_dir
        if forma and forma != "cuadrada":
            env["VENICE_SHAPE"] = forma
        if modelo:
            env["VENICE_MODEL_HINT"] = modelo

        cmd = ["node", str(RUTA_SCRIPT), prompt]
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(RUTA_SCRIPT.parent),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ErrorImagen("No se encontró `node` en Termux.") from exc
        except subprocess.TimeoutExpired as exc:
            raise ErrorImagen(f"Venice agotó el tiempo ({timeout}s).", espera=15) from exc

        lineas = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        payload = None
        if lineas:
            try:
                payload = json.loads(lineas[-1])
            except ValueError:
                payload = None

        if proc.returncode != 0 or not isinstance(payload, dict) or not payload.get("ok"):
            detalle = (
                (payload or {}).get("error")
                or (proc.stderr or proc.stdout or "Fallo en worker")
            ).strip()[-400:]
            raise ErrorImagen(f"Worker Venice error ({proc.returncode}): {detalle}")

        ruta_salida = Path(payload.get("path", ""))
        if not ruta_salida.is_file():
            archivos = sorted(Path(tmp_dir).glob("venice_*"))
            if not archivos:
                raise ErrorImagen("El worker reportó éxito pero no dejó archivo de imagen.")
            ruta_salida = archivos[-1]

        return _guardar(ruta_salida.read_bytes())
