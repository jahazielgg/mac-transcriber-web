"""
App web local para transcribir clases, organizadas en un árbol de archivos
real dentro de workspace/. Corre 100% en tu Mac — no sube nada a GitHub ni
a ningún servidor externo.

Arrancar con:
    uvicorn app:app --reload --port 8765

Luego abre: http://localhost:8765
"""

import asyncio
import datetime
import os
import re
import shutil
import tempfile
import threading
import uuid
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import transcriber_core as core

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_DIR = os.path.join(BASE_DIR, "workspace")
os.makedirs(WORKSPACE_DIR, exist_ok=True)

app = FastAPI()

# Un lock por archivo: permite corregir una línea desde la web al mismo
# tiempo que la transcripción en vivo sigue agregando texto nuevo, sin que
# una escritura pise a la otra (la corrección hace lectura+escritura
# completa del archivo; sin lock, un chunk transcrito en ese instante se
# perdería).
_file_locks: dict[str, threading.Lock] = {}
_file_locks_guard = threading.Lock()


def get_file_lock(path: str) -> threading.Lock:
    with _file_locks_guard:
        lock = _file_locks.get(path)
        if lock is None:
            lock = threading.Lock()
            _file_locks[path] = lock
        return lock


def safe_name(name: str) -> str:
    name = name.strip()
    name = re.sub(r"[^a-zA-Z0-9.\- _áéíóúñÁÉÍÓÚÑ]", "", name).strip()
    # un nombre de solo puntos (".", "..", "...") no es válido como
    # segmento de carpeta/archivo — "." se queda tal cual, ".." se
    # interpretaría como "subir un nivel".
    if not name or set(name) == {"."}:
        return ""
    return name


def resolve_workspace_path(rel_path: str) -> Optional[str]:
    """Convierte una ruta relativa (tal como la manda el frontend) en una
    ruta absoluta dentro de workspace/, o None si intenta salirse de ahí."""
    rel_path = (rel_path or "").strip("/")
    full = os.path.normpath(os.path.join(WORKSPACE_DIR, rel_path))
    if full != WORKSPACE_DIR and not full.startswith(WORKSPACE_DIR + os.sep):
        return None
    return full


def to_workspace_rel(full_path: str) -> str:
    return os.path.relpath(full_path, WORKSPACE_DIR).replace(os.sep, "/")


def workspace_url(full_path: str) -> str:
    rel = to_workspace_rel(full_path)
    return "/workspace/" + "/".join(quote(part) for part in rel.split("/"))


class NameBody(BaseModel):
    name: str


# ---------- Árbol de archivos (workspace/) ----------

def build_tree(dir_path: str) -> list:
    try:
        names = os.listdir(dir_path)
    except OSError:
        return []

    dirs, files = [], []
    for n in names:
        if n.startswith("."):
            continue
        full = os.path.join(dir_path, n)
        (dirs if os.path.isdir(full) else files).append(n)

    entries = []
    for n in sorted(dirs):
        full = os.path.join(dir_path, n)
        entries.append({
            "name": n,
            "path": to_workspace_rel(full),
            "type": "folder",
            "children": build_tree(full),
        })
    for n in sorted(files):
        full = os.path.join(dir_path, n)
        entries.append({
            "name": n,
            "path": to_workspace_rel(full),
            "type": "file",
        })
    return entries


@app.get("/api/tree")
def get_tree():
    return build_tree(WORKSPACE_DIR)


@app.post("/api/folders")
def create_folder(body: dict):
    parent_dir = resolve_workspace_path(body.get("parent", ""))
    if parent_dir is None or not os.path.isdir(parent_dir):
        return JSONResponse({"error": "Carpeta no encontrada"}, status_code=404)

    name = safe_name(body.get("name", ""))
    if not name:
        return JSONResponse({"error": "Nombre inválido"}, status_code=400)

    path = os.path.join(parent_dir, name)
    if os.path.exists(path):
        return JSONResponse({"error": "Ya existe algo con ese nombre ahí"}, status_code=400)
    os.makedirs(path)
    return {"name": name, "path": to_workspace_rel(path)}


@app.post("/api/files")
def create_file(body: dict):
    parent_dir = resolve_workspace_path(body.get("parent", ""))
    if parent_dir is None or not os.path.isdir(parent_dir):
        return JSONResponse({"error": "Carpeta no encontrada"}, status_code=404)

    class_name = safe_name(body.get("name", "")) or "clase"
    date_str = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    filename = f"{date_str}_{class_name}.md"
    path = os.path.join(parent_dir, filename)
    parent_label = os.path.basename(parent_dir) or "Workspace"

    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {class_name}\n\n")
        f.write(f"**Curso:** {parent_label}  \n")
        f.write(f"**Fecha:** {datetime.datetime.now().strftime('%Y-%m-%d')}  \n")
        f.write(f"**Inicio:** {datetime.datetime.now().strftime('%H:%M:%S')}\n\n")
        f.write("---\n\n")

    return {"filename": filename, "path": to_workspace_rel(path)}


class MoveBody(BaseModel):
    source: str
    target_folder: str


@app.post("/api/move")
def move_item(body: MoveBody):
    src = resolve_workspace_path(body.source)
    dst_folder = resolve_workspace_path(body.target_folder)

    if src is None or not os.path.exists(src):
        return JSONResponse({"error": "El origen no existe"}, status_code=404)
    if dst_folder is None or not os.path.isdir(dst_folder):
        return JSONResponse({"error": "La carpeta destino no existe"}, status_code=404)

    src_real = os.path.realpath(src)
    dst_folder_real = os.path.realpath(dst_folder)
    if dst_folder_real == src_real or dst_folder_real.startswith(src_real + os.sep):
        return JSONResponse({"error": "No puedes mover una carpeta dentro de sí misma"}, status_code=400)
    if os.path.dirname(src_real) == dst_folder_real:
        return JSONResponse({"error": "Ya está ahí"}, status_code=400)

    name = os.path.basename(src)
    dst = os.path.join(dst_folder, name)
    if os.path.exists(dst):
        return JSONResponse({"error": f'Ya existe "{name}" en la carpeta destino'}, status_code=400)

    lock = get_file_lock(src) if os.path.isfile(src) else None
    if lock:
        with lock:
            shutil.move(src, dst)
    else:
        shutil.move(src, dst)

    return {"path": to_workspace_rel(dst)}


# ---------- Contenido de un archivo de clase ----------

@app.get("/api/files/{path:path}")
def get_file_content(path: str):
    full = resolve_workspace_path(path)
    if full is None or not os.path.isfile(full):
        return JSONResponse({"error": "Archivo no encontrado"}, status_code=404)
    with open(full, "r", encoding="utf-8") as f:
        content = f.read()
    return {"content": content}


# ---------- Imágenes dentro de una clase (arrastrar/pegar capturas) ----------

ALLOWED_IMAGE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}


@app.post("/api/files/{path:path}/images")
async def upload_class_image(
    path: str,
    file: UploadFile = File(...),
    after_line: Optional[int] = Form(None),
):
    class_path = resolve_workspace_path(path)
    if class_path is None or not os.path.isfile(class_path):
        return JSONResponse({"error": "Clase no encontrada"}, status_code=404)

    ext = ALLOWED_IMAGE_EXTENSIONS.get(file.content_type)
    if ext is None:
        return JSONResponse({"error": "Solo se aceptan imágenes (PNG, JPG, GIF, WEBP)"}, status_code=400)

    filename = os.path.basename(class_path)
    img_dirname = filename[:-3] + "_img" if filename.endswith(".md") else filename + "_img"
    img_dir = os.path.join(os.path.dirname(class_path), img_dirname)
    os.makedirs(img_dir, exist_ok=True)

    img_filename = f"{uuid.uuid4().hex}{ext}"
    img_path = os.path.join(img_dir, img_filename)
    with open(img_path, "wb") as f:
        f.write(await file.read())

    rel_path = f"{img_dirname}/{img_filename}"
    # el nombre de la clase (y por tanto el de esta carpeta) suele traer
    # espacios — sin los "<>" un markdown estándar no reconoce la imagen si
    # la ruta tiene espacios o paréntesis, y la deja como texto plano.
    md_image_line = f"![](<{rel_path}>)"

    lock = get_file_lock(class_path)
    with lock:
        with open(class_path, "r", encoding="utf-8") as f:
            lines = f.read().split("\n")

        if after_line is not None and 0 <= after_line < len(lines):
            # inserta justo después de la línea sobre la que soltaste la imagen,
            # en vez de siempre al final — como arrastrar un bloque en Notion.
            lines.insert(after_line + 1, "")
            lines.insert(after_line + 2, md_image_line)
        else:
            if lines and lines[-1].strip() != "":
                lines.append("")
            lines.append(md_image_line)
            lines.append("")

        with open(class_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    return {"path": rel_path, "url": workspace_url(img_path)}


# ---------- Corregir una línea transcrita (edición en línea) ----------

TIMESTAMP_LINE_RE = re.compile(r"^(\*\*\[\d{2}:\d{2}:\d{2}\]\*\*\s*).*$")


class LineEditBody(BaseModel):
    text: str


@app.patch("/api/files/{path:path}/lines/{line_index}")
def edit_class_line(path: str, line_index: int, body: LineEditBody):
    class_path = resolve_workspace_path(path)
    if class_path is None or not os.path.isfile(class_path):
        return JSONResponse({"error": "Clase no encontrada"}, status_code=404)

    new_text = " ".join(body.text.split()).strip()
    if not new_text:
        return JSONResponse({"error": "El texto no puede quedar vacío"}, status_code=400)

    # Mismo lock que usan la transcripción en vivo y la subida de imágenes:
    # así una corrección nunca pisa un fragmento que se esté escribiendo al
    # mismo tiempo, y viceversa — son asíncronos pero nunca concurrentes a
    # nivel de archivo.
    lock = get_file_lock(class_path)
    with lock:
        with open(class_path, "r", encoding="utf-8") as f:
            lines = f.read().split("\n")

        if not (0 <= line_index < len(lines)):
            return JSONResponse({"error": "Esa línea ya no existe en el archivo"}, status_code=409)

        m = TIMESTAMP_LINE_RE.match(lines[line_index])
        if not m:
            return JSONResponse(
                {"error": "Esa línea ya no es una línea de transcripción editable (el archivo cambió)"},
                status_code=409,
            )

        lines[line_index] = f"{m.group(1)}{new_text}"

        with open(class_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    return {"line_index": line_index, "text": new_text}


# ---------- Subir un audio para transcribir (sin límite de duración) ----------
# El archivo se procesa en un thread aparte (whisper.cpp/ffmpeg son
# bloqueantes) y va mandando cada fragmento transcrito por un WebSocket a
# medida que está listo, en vez de esperar a que termine todo el audio.

upload_jobs: dict = {}


def _upload_job_worker(job_id: str, raw_path: str, class_path: str, original_name: str):
    job = upload_jobs.get(job_id)
    if job is None:
        return
    loop = job["loop"]
    queue = job["queue"]
    lock = get_file_lock(class_path)

    def append_line(text_line: str):
        with lock:
            with open(class_path, "r", encoding="utf-8") as f:
                existing = f.read()
            line_index = len(existing.split("\n")) - 1
            with open(class_path, "a", encoding="utf-8") as f:
                f.write(text_line)
        return line_index

    def emit(kind, **data):
        loop.call_soon_threadsafe(queue.put_nowait, {"type": kind, **data})

    append_line(f"---\n\n**Audio subido:** {original_name}\n\n")

    def on_progress(kind, **data):
        if kind == "line":
            data["line_index"] = append_line(f"**[{data['timestamp']}]** {data['text']}\n\n")
        emit(kind, **data)

    settings = core.load_settings()
    model_path = core.resolve_model_path(settings["upload_model"], core.WHISPER_MODEL_UPLOAD)
    chunk_seconds = settings["upload_chunk_seconds"]

    try:
        core.transcribe_audio_file(raw_path, tempfile.gettempdir(), on_progress, model=model_path, chunk_seconds=chunk_seconds)
    except Exception as e:
        emit("error", message=str(e))
    finally:
        append_line(f"---\n\n**Fin (audio subido):** {datetime.datetime.now().strftime('%H:%M:%S')}\n\n")
        try:
            os.remove(raw_path)
        except OSError:
            pass


@app.post("/api/files/{path:path}/audio-transcription")
async def upload_audio_transcription(path: str, file: UploadFile = File(...)):
    class_path = resolve_workspace_path(path)
    if class_path is None or not os.path.isfile(class_path):
        return JSONResponse({"error": "Clase no encontrada"}, status_code=404)

    if not os.path.isfile(core.WHISPER_MODEL_UPLOAD):
        return JSONResponse(
            {"error": f"No se encontró el modelo para audios subidos en: {core.WHISPER_MODEL_UPLOAD}"},
            status_code=400,
        )

    original_name = file.filename or "audio"
    suffix = os.path.splitext(original_name)[1] or ".audio"
    raw_path = os.path.join(tempfile.gettempdir(), f"upload_{uuid.uuid4().hex}{suffix}")
    with open(raw_path, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            f.write(chunk)

    job_id = uuid.uuid4().hex
    upload_jobs[job_id] = {"queue": asyncio.Queue(), "loop": asyncio.get_event_loop()}

    threading.Thread(
        target=_upload_job_worker,
        args=(job_id, raw_path, class_path, original_name),
        daemon=True,
    ).start()

    return {"job_id": job_id}


@app.websocket("/ws/upload-progress/{job_id}")
async def ws_upload_progress(websocket: WebSocket, job_id: str):
    await websocket.accept()
    job = upload_jobs.get(job_id)
    if job is None:
        await websocket.send_json({"type": "error", "message": "No se encontró el trabajo de transcripción"})
        await websocket.close()
        return

    queue = job["queue"]
    try:
        while True:
            msg = await queue.get()
            await websocket.send_json(msg)
            if msg["type"] in ("done", "error"):
                break
    finally:
        upload_jobs.pop(job_id, None)
        try:
            await websocket.close()
        except Exception:
            pass


# ---------- Configuración automática de audio (Multi-Output Device) ----------

def _run_configurar_audio(*extra_args: str):
    script_path = os.path.join(BASE_DIR, "configurar_audio.swift")
    if not os.path.isfile(script_path):
        return JSONResponse({"success": False, "message": "No se encontró configurar_audio.swift"}, status_code=404)

    import subprocess
    result = subprocess.run(
        ["swift", script_path, *extra_args],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode == 0:
        return {"success": True, "message": result.stdout.strip()}
    else:
        return JSONResponse(
            {"success": False, "message": (result.stderr or result.stdout).strip()},
            status_code=500,
        )


@app.post("/api/setup-audio")
def setup_audio():
    return _run_configurar_audio()


@app.post("/api/setup-audio-silent")
def setup_audio_silent():
    """Pone la salida en BlackHole solo: se sigue transcribiendo pero no
    suena nada por las bocinas."""
    return _run_configurar_audio("silent")


@app.post("/api/setup-audio-normal")
def setup_audio_normal():
    """Regresa la salida a tu hardware real, sin BlackHole ni Multi-Output —
    para cuando vas a grabar con el micrófono, que no necesita BlackHole."""
    return _run_configurar_audio("normal")


@app.get("/api/audio-output-status")
def audio_output_status():
    return core.get_output_status()


# ---------- Estado de whisper.cpp (para avisar en la UI si falta algo) ----------

@app.get("/api/whisper-status")
def whisper_status():
    problems = core.check_whisper_setup()
    device_index, device_name = core.find_blackhole_device()
    return {
        "whisper_ok": len(problems) == 0,
        "whisper_problems": problems,
        "blackhole_found": device_index is not None,
        "blackhole_name": device_name,
    }


# ---------- Dispositivos de entrada de audio (mic, BlackHole, etc.) ----------

@app.get("/api/audio-devices")
def audio_devices():
    return core.list_input_devices()


# ---------- Configuración de transcripción (modelo + tamaño de fragmento) ----------

@app.get("/api/whisper-models")
def whisper_models():
    return {
        "models": core.list_available_models(),
        "live_chunk_range": core.LIVE_CHUNK_SECONDS_RANGE,
        "upload_chunk_range": core.UPLOAD_CHUNK_SECONDS_RANGE,
    }


@app.get("/api/transcription-settings")
def get_transcription_settings():
    return core.load_settings()


class TranscriptionSettingsBody(BaseModel):
    live_model: Optional[str] = None
    upload_model: Optional[str] = None
    live_chunk_seconds: Optional[int] = None
    upload_chunk_seconds: Optional[int] = None


@app.post("/api/transcription-settings")
def set_transcription_settings(body: TranscriptionSettingsBody):
    available = {m["filename"] for m in core.list_available_models()}
    updates = {}

    for field in ("live_model", "upload_model"):
        value = getattr(body, field)
        if value is not None:
            if value not in available:
                return JSONResponse({"error": f"Modelo no encontrado: {value}"}, status_code=400)
            updates[field] = value

    lo, hi = core.LIVE_CHUNK_SECONDS_RANGE
    if body.live_chunk_seconds is not None:
        if not (lo <= body.live_chunk_seconds <= hi):
            return JSONResponse({"error": f"El fragmento en vivo debe estar entre {lo} y {hi} segundos"}, status_code=400)
        updates["live_chunk_seconds"] = body.live_chunk_seconds

    lo, hi = core.UPLOAD_CHUNK_SECONDS_RANGE
    if body.upload_chunk_seconds is not None:
        if not (lo <= body.upload_chunk_seconds <= hi):
            return JSONResponse({"error": f"El fragmento de audios subidos debe estar entre {lo} y {hi} segundos"}, status_code=400)
        updates["upload_chunk_seconds"] = body.upload_chunk_seconds

    return core.save_settings(updates)


# ---------- Grabación en vivo (WebSocket) ----------

@app.websocket("/ws/record/{path:path}")
async def ws_record(websocket: WebSocket, path: str):
    await websocket.accept()

    file_path = resolve_workspace_path(path)
    if file_path is None or not os.path.isfile(file_path):
        await websocket.send_json({"type": "error", "message": "Archivo de clase no encontrado"})
        await websocket.close()
        return

    loop = asyncio.get_event_loop()
    line_queue: asyncio.Queue = asyncio.Queue()

    def on_chunk(text: str):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"**[{timestamp}]** {text}\n\n"
        lock = get_file_lock(file_path)
        with lock:
            with open(file_path, "r", encoding="utf-8") as f:
                existing = f.read()
            # índice (0-based, como content.split('\n')) donde va a caer esta
            # línea — se lo mandamos al frontend para que sepa qué línea
            # corregir después si hace falta, sin tener que adivinarlo.
            line_index = len(existing.split("\n")) - 1
            with open(file_path, "a", encoding="utf-8") as f:
                f.write(line)
        loop.call_soon_threadsafe(
            line_queue.put_nowait,
            {"type": "line", "timestamp": timestamp, "text": text, "line_index": line_index},
        )

    def on_level(percent: int, raw: float):
        loop.call_soon_threadsafe(
            line_queue.put_nowait, {"type": "level", "percent": percent}
        )

    # work_dir es solo para el .wav temporal de cada fragmento — va a una
    # carpeta de scratch del sistema, no a workspace/, para no ensuciar el
    # árbol de archivos real del usuario con archivos internos.
    recorder = core.LiveRecorder(on_chunk=on_chunk, work_dir=tempfile.gettempdir(), on_level=on_level)

    device_param = websocket.query_params.get("device")
    device_index = int(device_param) if device_param not in (None, "") else None

    settings = core.load_settings()
    model_path = core.resolve_model_path(settings["live_model"], core.WHISPER_MODEL)
    chunk_seconds = settings["live_chunk_seconds"]

    try:
        device_name = recorder.start(device_index=device_index, model=model_path, chunk_seconds=chunk_seconds)
        await websocket.send_json({"type": "status", "recording": True, "device": device_name})
    except RuntimeError as e:
        await websocket.send_json({"type": "error", "message": str(e)})
        await websocket.close()
        return

    async def forward_lines():
        while True:
            item = await line_queue.get()
            await websocket.send_json(item)

    forward_task = asyncio.create_task(forward_lines())

    try:
        while True:
            msg = await websocket.receive_json()
            if msg.get("action") == "stop":
                break
    except WebSocketDisconnect:
        pass
    finally:
        recorder.stop()
        forward_task.cancel()
        with get_file_lock(file_path):
            with open(file_path, "a", encoding="utf-8") as f:
                f.write("---\n\n")
                f.write(f"**Fin:** {datetime.datetime.now().strftime('%H:%M:%S')}\n\n")
        try:
            await websocket.send_json({"type": "status", "recording": False})
            await websocket.close()
        except Exception:
            pass


# ---------- Frontend ----------

@app.get("/")
def index():
    return FileResponse(os.path.join(BASE_DIR, "static", "index.html"))


app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")
app.mount("/workspace", StaticFiles(directory=WORKSPACE_DIR), name="workspace")
