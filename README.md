# Viernes

Agente de terminal por voz para Termux (Android) con Gemini u OpenRouter. Le hablas, entiende la orden y ejecuta comandos en tu teléfono, y te pide permiso antes de borrar algo.

## Características
- Alterna entre modo voz y modo escritura.
- Cambio automático de modelo (Gemini, OpenRouter u otra API compatible con OpenAI), con aviso.
- Permiso antes de borrar, lista de bloqueo y filtro de secretos.
- Voz con edge-tts (`es-CL-CatalinaNeural`); el código incluye también gTTS y la voz del teléfono.
- Opcional: la app [Viernes Escucha](https://github.com/CarlLince/viernes-escucha) lo lanza con dos aplausos y la palabra «viernes».

## Instalación
    pkg install python termux-api ffmpeg mpv
    pip install -r requirements.txt

Necesitas también la app **Termux:API** en Android. Opcional: `pkg install yt-dlp` para reproducir música.

## Configuración
    export GEMINI_API_KEY="tu_clave"

Saca la clave en Google AI Studio. Nunca la escribas en el código ni la subas al repositorio.

### OpenRouter (opcional)

Con una clave de [OpenRouter](https://openrouter.ai/keys) Viernes puede usar muchos modelos más. Sirve como respaldo de Gemini, como proveedor principal o sin Gemini. Guarda la clave en Termux así (no se ve al pegarla):

    read -rsp "Clave de OpenRouter: " K && echo "export OPENROUTER_API_KEY='$K'" >> ~/.viernes_env && chmod 600 ~/.viernes_env; unset K

Comprueba que la clave y los modelos funcionan (no ejecuta ningún comando):

    viernes --probar-modelos

| Variable | Para qué sirve | Por defecto |
| :--- | :--- | :--- |
| `OPENROUTER_API_KEY` | Tu clave; sin ella OpenRouter no se usa | (vacía) |
| `VIERNES_PROVEEDOR` | `gemini` u `openrouter`: cuál va primero; el otro queda de respaldo | `gemini` |
| `VIERNES_OPENROUTER_MODELOS` | Modelos separados por comas, en orden de preferencia | `openrouter/free` |
| `VIERNES_OPENROUTER_MAX_TOKENS` | Tope de tokens por respuesta | `8192` |

- `openrouter/free` elige solo un modelo gratuito que acepte herramientas. Los modelos gratis tienen un límite diario (50 peticiones, o 1000 si has comprado al menos 10 créditos) y cada orden puede gastar varias.
- Si eliges otros modelos, deben aceptar herramientas ([lista](https://openrouter.ai/models?supported_parameters=tools)).
- Tus órdenes y la salida de los comandos pasan por OpenRouter y por quien sirva el modelo; algunos proveedores gratuitos pueden guardarlas. Revísalo en la configuración de privacidad de tu cuenta.
- Las fotos y capturas solo las reciben los modelos que pueden verlas; el selector avisa cuáles no.
- Cualquier otra API compatible con OpenAI se configura con `VIERNES_OPENAI_URL`, `VIERNES_OPENAI_KEY` y `VIERNES_OPENAI_MODELOS`.

### Charla sin restricciones e imágenes, gratis

No necesitan clave ni memoria del celular. Están en el selector del chat:

- **Gemma 4 26B Heretic** y **GLM Steam 320B**: únicamente charla, sin restricciones. Viernes no les añade instrucciones ni reglas: reciben solo la conversación, así que contestan como el modelo original (Heretic dirá que es Gemma, no Viernes). Los sirven voluntarios de [AI Horde](https://aihorde.net), que **podrían leer lo que escribes**: no les cuentes datos privados. Viernes nunca les manda archivos, notas, la pantalla ni resultados de comandos. Se inventan datos con facilidad, así que no los uses para informarte. GLM es más potente, pero tarda uno o dos minutos y a veces no está.
- **Pollinations**: para generación de imágenes. Una cada 45 segundos por red Wi-Fi y con su marca de agua; si hay que esperar, Viernes te avisa y la vuelve a pedir sola.

Si les das una orden clara para el celular, como «abre WhatsApp», o les pides un dibujo, lo hace otro de tus modelos. Todo lo demás lo contestan ellos.

En **Automático** Viernes elige según el mensaje: el rápido para lo normal, el que razona más para lo difícil, Pollinations (o Venice) para crear imágenes y, si el modelo se niega a una simple charla, contesta Heretic. En ese caso solo recibe tu mensaje y lo que él ya había contestado. No lo hace con temas delicados, como hacerse daño, menores o armas. Para apagarlo, añade `export VIERNES_CHARLA_LIBRE=no` a `~/.viernes_env`. Debajo de cada respuesta se ve qué modelo contestó.

### Venice (opcional, de pago)

Con una clave de [Venice](https://venice.ai/settings/api) aparece **Venice** en el selector de modelos: contesta con menos restricciones que otros y Viernes puede crear imágenes. Funciona por internet, así que no usa memoria del celular. Al crear la clave elige **Inference Only** y ponle un límite de gasto diario. Guárdala así (no se ve al pegarla):

    read -rsp "Clave de Venice: " K && echo "export VENICE_API_KEY='$K'" >> ~/.viernes_env && chmod 600 ~/.viernes_env; unset K

- Necesita saldo. En diciembre de 2026 el modelo de texto costaba 0.10 dólares por millón de tokens de entrada y 0.45 de salida, y cada imagen 0.01 ([precios](https://docs.venice.ai/pricing)).
- Solo se gasta si eliges Venice en el chat o pides una imagen (máximo 4 por orden; si falla, la hace Pollinations). Si es tu única clave, se usa siempre.
- Las imágenes para adultos salen borrosas o no según el ajuste de tu clave en Venice.
- Otros modelos: `VIERNES_VENICE_MODELO` (`venice-uncensored-1-2`) y `VIERNES_VENICE_IMAGEN` (`z-image-turbo`).

## Uso
    viernes             # abre el chat, te saluda y te escucha
    viernes --chat      # abre el chat en silencio
    viernes --terminal  # solo voz, dentro de Termux y sin chat
    viernes --texto     # escribir dentro de Termux

### Chat

Se abre en la app Viernes Escucha o, si no está vinculada, en el navegador del celular. Guarda las conversaciones en `~/.viernes/chats`. Deja Termux abierto mientras lo usas y ciérralo con Ctrl+C.

Con [Viernes Escucha](https://github.com/CarlLince/viernes-escucha) vinculada («Vincular pantalla con Termux»), además:

- **Notificación:** mientras el chat esté abierto puedes responderle desde cualquier app, sin volver al chat.
- **Voz:** «Activar voz» en la notificación, o el altavoz del chat, hace que lea sus respuestas. Empieza apagada y recuerda tu elección.
- **Despertarlo:** di «viernes», sin aplausos, espera el pitido y habla. Sigue la conversación hasta que te quedes callado o digas «adiós». Con la voz apagada te escucha igual, pero contesta por escrito.
- **Detenerlo:** mientras hace algo, di «viernes» y se para en seco, contesta «Me detuve. Dime, jefe» y te escucha. También sirven **Detener acción**, junto al orbe y en la notificación, y **Detener** en el chat. No puede deshacer lo que ya hizo. Mientras Viernes habla no reconoce su nombre: usa los botones.
- **En espera:** cuando te quedas callado o tocas **Deja de oírme**, deja de atender órdenes y solo espera su nombre. Al oírlo suena un pitido y dice «De vuelta, jefe». Para soltar el micrófono del todo, quita la casilla «esperar la palabra «viernes»» en la app; oír todo el tiempo gasta algo más de batería.

- **Modelo:** el selector junto al mensaje muestra tus modelos de Gemini y los gratuitos de OpenRouter, con una descripción corta. Si el elegido falla, contesta otro y te avisa. En «Automático» decide Viernes según el mensaje.
- **Fotos y documentos:** adjunta hasta 6 archivos de 50 MB por mensaje. Viernes los ve o los lee, los edita con herramientas como ffmpeg y te devuelve el resultado con **Abrir** y **Guardar**. Nunca cambia el original. También crea imágenes nuevas con Pollinations o Venice.
- Lo que adjuntas se envía al proveedor del modelo que contesta (Google, OpenRouter o Venice; nunca a AI Horde). Se guarda en `~/.viernes/archivos` y se borra con su conversación.
- Solo funciona en el propio celular y con una clave que se crea sola. Para entrar, usa siempre `viernes` o `viernes --chat`.
- Los comandos que necesitan permiso (borrar, tocar claves) muestran **Permitir** y **Rechazar** en el chat y en la notificación. Si nadie contesta en 2 minutos, no se ejecutan.

## Seguridad
Viernes ejecuta comandos en tu teléfono y solo pregunta antes de borrar o de tocar claves: lee cada confirmación antes de aceptar. Los audios temporales se borran al salir. Úsalo bajo tu propia responsabilidad.

## Licencia
MIT

## Instalación rápida (Termux)

```
pkg install -y curl && curl -fsSL https://raw.githubusercontent.com/CarlLince/viernes/main/instalar.sh | bash
```

El instalador pone los paquetes, baja Viernes, te pide tu clave de Gemini y/o de OpenRouter, crea el comando `viernes`, ajusta Termux y descarga la app **Viernes Escucha** (aplausos, palabra «viernes», cara flotante y control de pantalla).

## Control de pantalla

`pantalla.py` lee la pantalla y simula toques usando el servicio de accesibilidad de la app Viernes Escucha. Solo habla con `127.0.0.1` y con una clave que se guarda al tocar «Vincular pantalla con Termux». Las instrucciones para el agente están en `notas_pantalla.txt`; el instalador las agrega a tu `notas.txt`.

`seguridad.py` decide qué corre solo, qué pide permiso (borrar archivos, programas o datos, y tocar claves) y qué se bloquea siempre (borrar toda la carpeta personal, la memoria o el sistema, restablecer el teléfono, formatear...). **Todo lo demás corre sin preguntar**, incluidos SMS, llamadas, cámara y ssh. Pruébalo con `python seguridad.py` o `python seguridad.py "rm archivo.txt"`.
