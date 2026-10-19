# Transcriptor de Clases — Web App Local

Interfaz web (estilo VS Code) para organizar tus apuntes en un árbol de
carpetas real y transcribir clases en vivo con whisper.cpp, 100% local.
No sube nada a GitHub ni a ningún servidor externo — todo vive en la
carpeta `workspace/` dentro de este proyecto, en tu Mac.

## Requisitos previos

Necesitas tener ya instalados (si no, revisa las conversaciones
anteriores o pídeme los pasos de nuevo):

1. **BlackHole** (`brew install blackhole-2ch` + reiniciar Mac)
2. **whisper.cpp** compilado en `~/whisper.cpp/build/bin/whisper-cli`
   con un modelo descargado en `~/whisper.cpp/models/ggml-small.bin`
   (grabación en vivo) y `~/whisper.cpp/models/ggml-large-v3-turbo.bin`
   (para transcribir audios subidos — mejor calidad, no necesita
   mantenerse al día en tiempo real como la grabación en vivo)
3. **ffmpeg** (`brew install ffmpeg`) — solo hace falta para "Subir
   audio", que acepta cualquier formato (mp3, m4a, video, etc.)

Si compilaste whisper.cpp en otra ruta o el binario se llama `main`,
ajusta estas líneas en `transcriber_core.py`:

```python
WHISPER_BIN = os.path.expanduser("~/whisper.cpp/build/bin/whisper-cli")
WHISPER_MODEL = os.path.expanduser("~/whisper.cpp/models/ggml-small.bin")
WHISPER_MODEL_UPLOAD = os.path.expanduser("~/whisper.cpp/models/ggml-large-v3-turbo.bin")
```

Para descargar el modelo grande (~1.5GB):

```bash
cd ~/whisper.cpp/models && bash download-ggml-model.sh large-v3-turbo
```

## Instalación

```bash
cd mac-transcriber-web
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Configurar la salida de audio (una vez por clase)

Antes de entrar a upc.class, asegúrate de que la **salida de audio**
de tu Mac esté en el Dispositivo de Múltiples Salidas que combina
BlackHole + tus audífonos (Preferencias del Sistema → Sonido → Salida).

## Arrancar la app

```bash
uvicorn app:app --reload --port 8765
```

Abre en tu navegador: **http://localhost:8765**

La barra de estado (abajo) te dice si whisper.cpp y BlackHole están
listos. Si algo falla, se pone roja con el detalle del problema.

## Cómo se usa

1. En la barra lateral ("Workspace"), clic en **📁＋** para crear una
   carpeta (ej. "cursos", o cualquier categoría que quieras) o en **＋**
   para crear una clase directamente ahí. Cualquier carpeta puede tener
   subcarpetas o clases dentro, a cualquier profundidad — no hay un
   límite fijo de "curso → clase".
2. Se abre automáticamente la clase en el panel principal al crearla
   (o haz clic en cualquier archivo `.md` existente para abrirlo).
3. Antes de grabar, elige la **fuente de audio** en el selector junto
   al botón de Grabar: BlackHole (audio del sistema, para clases online)
   o el micrófono de tu Mac (para clases presenciales). La app recuerda
   tu última elección.
4. Clic en **Grabar** (arriba a la derecha) → empieza a transcribir
   en vivo lo que suene en tu Mac. El texto va apareciendo en el panel
   con timestamps, tipo editor de código.
5. Clic en **Detener** cuando termine la clase.
6. Todo queda guardado dentro de `workspace/` — puedes volver a abrir
   esa clase cuando quieras desde la barra lateral para releerla o
   corregirla (no vuelve a grabar, solo la muestra).

### Reorganizar carpetas y archivos

Arrastra cualquier carpeta o archivo en la barra lateral y suéltalo
sobre otra carpeta para moverlo ahí — funciona como un explorador de
archivos normal (Finder, VS Code). Suelta sobre el espacio vacío al
fondo del árbol para mandarlo a la raíz de `workspace/`. No puedes
mover nada mientras hay una grabación o una subida de audio en curso.

## Subir un audio ya grabado

Además de transcribir en vivo, puedes subir un archivo de audio (o video)
ya grabado — sin límite de duración — y se transcribe con un modelo más
grande y preciso (`large-v3-turbo`), ya que no tiene que mantenerse al
día en tiempo real como sí pasa en vivo.

1. Abre la clase donde quieres que quede la transcripción.
2. Clic en **📤 Subir audio**, elige el archivo (mp3, m4a, wav, video, etc.).
3. El texto va apareciendo en el panel a medida que se procesa cada
   fragmento (no espera a que termine todo el audio), con una barra de
   progreso mostrando cuánto lleva.
4. Cada línea queda con el timestamp de **posición dentro del audio**
   (no la hora real) y es corregible con un clic, igual que la
   transcripción en vivo.

No puedes grabar en vivo y subir un audio al mismo tiempo en la misma
sesión — la app te avisa si intentas las dos cosas a la vez.

## Elegir modelo y duración de fragmento

Clic en **🧠 Modelo** para ver qué modelo de whisper.cpp usa cada modo
(grabación en vivo / audios subidos) y cambiarlo, junto con la duración
de cada fragmento de transcripción. El panel:

- Lista los modelos `.bin` reales que tengas descargados en
  `~/whisper.cpp/models/` (ignora los `for-tests-*`, que son stubs de
  pruebas de whisper.cpp, no modelos usables), con una nota de qué tan
  rápido/preciso es cada uno.
- Deja ajustar la duración del fragmento con un slider — fragmentos más
  cortos muestran texto más rápido pero cortan más palabras entre
  fragmentos; más largos dan mejor contexto (mejor calidad) pero tardan
  más en aparecer. En vivo hay un tope (4–30s) para no atrasarse
  respecto a la clase real; en audios subidos el rango es más amplio
  (10–120s) porque no hay esa presión.
- Los cambios se guardan en `settings.json` y se usan desde la próxima
  vez que grabes o subas un audio (no afecta lo que ya esté corriendo).

## Estructura de archivos

```
mac-transcriber-web/
├── app.py                  # backend FastAPI (árbol de archivos, websocket)
├── transcriber_core.py     # grabación + whisper.cpp
├── static/index.html       # interfaz (todo en un archivo)
├── workspace/               # todo tu contenido — se crea automáticamente,
│   ├── cursos/               # cualquier estructura de carpetas que quieras
│   │   └── Algoritmos/
│   │       └── 2026-08-24_1030_Sesión_8.md
│   └── extracurriculares/
│       └── ...
├── settings.json            # modelo/duración de fragmento elegidos
└── requirements.txt
```

`workspace/` no tiene una jerarquía fija — es un árbol de carpetas real,
como cualquier explorador de archivos. Puedes crear tantos niveles de
carpetas como quieras y mover cosas entre ellas desde la barra lateral.

## Configurar audio automáticamente (opcional)

Dentro de la app hay un botón **⚙ Configurar audio** (junto al botón
de Grabar) que intenta crear el Dispositivo de Múltiples Salidas
(BlackHole + tu salida actual) automáticamente y activarlo, usando
`configurar_audio.swift`.

**Aviso honesto:** esto usa APIs de CoreAudio de bajo nivel que no
pude probar en un Mac real antes de dártelo (yo corro en Linux). Es
muy probable que funcione, pero si el botón da error, el mensaje te
lo va a decir — y siempre puedes configurarlo a mano como respaldo:

1. Abre **Configuración de Audio MIDI**
2. "+" → "Crear dispositivo de múltiples salidas"
3. Marca **BlackHole 2ch** + tus audífonos/altavoces
4. Sube el volumen de la fila de BlackHole en esa misma ventana
5. Actívalo en Preferencias del Sistema → Sonido → Salida

Requiere tener `swift` disponible en tu terminal (viene con las
herramientas de Xcode que ya instalaste para compilar whisper.cpp).

## Medidor de nivel en vivo

Mientras grabas, aparece una barra de nivel junto al botón de Grabar
que reacciona al audio real que está llegando por la fuente elegida
(BlackHole o el micrófono). Si no se mueve nada mientras suena la
clase, el problema es de ruteo de audio (revisa el volumen de
BlackHole en el Multi-Output Device, o el volumen de entrada del
micrófono en Ajustes del Sistema → Sonido). Si se mueve pero no
transcribe nada, es cuestión de ajustar `SILENCE_RMS_THRESHOLD_SYSTEM`
o `SILENCE_RMS_THRESHOLD_MIC` en `transcriber_core.py` (según la
fuente que estés usando). Los fragmentos flojos ya se amplifican
automáticamente antes de transcribir (ver `NORMALIZE_TARGET_PEAK` en
el mismo archivo) — si aun así transcribe mal con el micrófono, prueba
subiendo un poco `NORMALIZE_TARGET_PEAK` o revisa que no haya mucho
ruido de fondo constante en el ambiente.

## Notas

- No hace falta reiniciar la app entre clases — cierras y abres el
  navegador, `uvicorn` sigue corriendo.
- Si quieres detener el servidor: `Ctrl + C` en la terminal donde
  corre `uvicorn`.
- Los archivos `.md` de `workspace/` son texto plano — puedes abrirlos
  también en VS Code, Obsidian, etc. si prefieres.
- Si algún día SÍ quieres subir tus apuntes a un repo (por tu cuenta,
  no vía esta app), solo necesitas `git init` dentro de `workspace/` o
  copiar esa carpeta a tu repo existente — por defecto `workspace/` está
  en `.gitignore` de este proyecto, para que nada de tu contenido
  personal se suba sin que tú lo decidas explícitamente.
