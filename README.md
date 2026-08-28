# Transcriptor de Clases — Web App Local

Interfaz web (estilo VS Code) para organizar tus clases por curso y
transcribirlas en vivo con whisper.cpp, 100% local. No sube nada a
GitHub ni a ningún servidor externo — todo vive en la carpeta `cursos/`
dentro de este proyecto, en tu Mac.

## Requisitos previos

Necesitas tener ya instalados (si no, revisa las conversaciones
anteriores o pídeme los pasos de nuevo):

1. **BlackHole** (`brew install blackhole-2ch` + reiniciar Mac)
2. **whisper.cpp** compilado en `~/whisper.cpp/build/bin/whisper-cli`
   con un modelo descargado en `~/whisper.cpp/models/ggml-base.bin`

Si compilaste whisper.cpp en otra ruta o el binario se llama `main`,
ajusta estas dos líneas en `transcriber_core.py`:

```python
WHISPER_BIN = os.path.expanduser("~/whisper.cpp/build/bin/whisper-cli")
WHISPER_MODEL = os.path.expanduser("~/whisper.cpp/models/ggml-base.bin")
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

1. Clic en **＋** junto a "Cursos" → crea un curso (ej. "Algoritmos").
2. Clic en el curso para expandirlo → clic en **＋** dentro del curso
   → crea una clase (ej. "Sesión 8 - Búsqueda binaria").
3. Se abre automáticamente la clase en el panel principal.
4. Antes de grabar, elige la **fuente de audio** en el selector junto
   al botón de Grabar: BlackHole (audio del sistema, para clases online)
   o el micrófono de tu Mac (para clases presenciales). La app recuerda
   tu última elección.
5. Clic en **Grabar** (arriba a la derecha) → empieza a transcribir
   en vivo lo que suene en tu Mac. El texto va apareciendo en el panel
   con timestamps, tipo editor de código.
5. Clic en **Detener** cuando termine la clase.
6. Todo queda guardado en `cursos/<Curso>/<fecha>_<clase>.md` — puedes
   volver a abrir esa clase cuando quieras desde la barra lateral
   para releerla (no vuelve a grabar, solo la muestra).

## Estructura de archivos

```
mac-transcriber-web/
├── app.py                  # backend FastAPI (cursos, clases, websocket)
├── transcriber_core.py     # grabación + whisper.cpp
├── static/index.html       # interfaz (todo en un archivo)
├── cursos/                 # tus cursos y clases, se crea automáticamente
│   └── Algoritmos/
│       └── 2026-08-24_1030_Sesión_8.md
└── requirements.txt
```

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
que reacciona al audio real que está llegando por BlackHole. Si no se
mueve nada mientras suena la clase, el problema es de ruteo de audio
(revisa el volumen de BlackHole en el Multi-Output Device). Si se
mueve pero no transcribe nada, es cuestión de ajustar
`SILENCE_RMS_THRESHOLD` en `transcriber_core.py`.

## Notas

- No hace falta reiniciar la app entre clases — cierras y abres el
  navegador, `uvicorn` sigue corriendo.
- Si quieres detener el servidor: `Ctrl + C` en la terminal donde
  corre `uvicorn`.
- Los archivos `.md` de `cursos/` son texto plano — puedes abrirlos
  también en VS Code, Obsidian, etc. si prefieres.
- Si algún día SÍ quieres subir tus apuntes a un repo (por tu cuenta,
  no vía esta app), solo necesitas `git init` dentro de `cursos/` o
  copiar esa carpeta a tu repo existente.
