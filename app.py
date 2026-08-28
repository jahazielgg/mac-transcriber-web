"""
App web local para transcribir clases, organizadas por curso.
Corre 100% en tu Mac — no sube nada a GitHub ni a ningún servidor externo.

Arrancar con:
    uvicorn app:app --reload --port 8765

Luego abre: http://localhost:8765
"""

import asyncio
import datetime
import os
import re

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import transcriber_core as core

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CURSOS_DIR = os.path.join(BASE_DIR, "cursos")
os.makedirs(CURSOS_DIR, exist_ok=True)

app = FastAPI()


def safe_name(name: str) -> str:
    name = name.strip()
    name = re.sub(r"[^a-zA-Z0-9\- _áéíóúñÁÉÍÓÚÑ]", "", name)
    return name.strip()


class NameBody(BaseModel):
    name: str


# ---------- Cursos ----------

@app.get("/api/courses")
def list_courses():
    if not os.path.isdir(CURSOS_DIR):
        return []
    courses = sorted(
        d for d in os.listdir(CURSOS_DIR)
        if os.path.isdir(os.path.join(CURSOS_DIR, d)) and not d.startswith(".")
    )
    return courses


@app.post("/api/courses")
def create_course(body: NameBody):
    name = safe_name(body.name)
    if not name:
        return JSONResponse({"error": "Nombre inválido"}, status_code=400)
    path = os.path.join(CURSOS_DIR, name)
    if os.path.isdir(path):
        return JSONResponse({"error": "Ese curso ya existe"}, status_code=400)
    os.makedirs(path)
    return {"name": name}


# ---------- Clases ----------

@app.get("/api/courses/{course}/classes")
def list_classes(course: str):
    course_dir = os.path.join(CURSOS_DIR, course)
    if not os.path.isdir(course_dir):
        return JSONResponse({"error": "Curso no encontrado"}, status_code=404)
    files = [f for f in os.listdir(course_dir) if f.endswith(".md")]
    files.sort(reverse=True)  # más recientes primero (por el prefijo de fecha)
    return files


@app.post("/api/courses/{course}/classes")
def create_class(course: str, body: NameBody):
    course_dir = os.path.join(CURSOS_DIR, course)
    if not os.path.isdir(course_dir):
        return JSONResponse({"error": "Curso no encontrado"}, status_code=404)

    class_name = safe_name(body.name) or "clase"
    date_str = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    filename = f"{date_str}_{class_name}.md"
    path = os.path.join(course_dir, filename)

    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {class_name}\n\n")
        f.write(f"**Curso:** {course}  \n")
        f.write(f"**Fecha:** {datetime.datetime.now().strftime('%Y-%m-%d')}  \n")
        f.write(f"**Inicio:** {datetime.datetime.now().strftime('%H:%M:%S')}\n\n")
        f.write("---\n\n")

    return {"filename": filename}


@app.get("/api/courses/{course}/classes/{filename}")
def get_class_content(course: str, filename: str):
    path = os.path.join(CURSOS_DIR, course, filename)
    if not os.path.isfile(path):
        return JSONResponse({"error": "Clase no encontrada"}, status_code=404)
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    return {"content": content}


# ---------- Configuración automática de audio (Multi-Output Device) ----------

@app.post("/api/setup-audio")
def setup_audio():
    script_path = os.path.join(BASE_DIR, "configurar_audio.swift")
    if not os.path.isfile(script_path):
        return JSONResponse({"success": False, "message": "No se encontró configurar_audio.swift"}, status_code=404)

    import subprocess
    result = subprocess.run(
        ["swift", script_path],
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


# ---------- Grabación en vivo (WebSocket) ----------

@app.websocket("/ws/{course}/{filename}")
async def ws_record(websocket: WebSocket, course: str, filename: str):
    await websocket.accept()

    path = os.path.join(CURSOS_DIR, course, filename)
    if not os.path.isfile(path):
        await websocket.send_json({"type": "error", "message": "Archivo de clase no encontrado"})
        await websocket.close()
        return

    loop = asyncio.get_event_loop()
    line_queue: asyncio.Queue = asyncio.Queue()

    def on_chunk(text: str):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"**[{timestamp}]** {text}\n\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
        loop.call_soon_threadsafe(
            line_queue.put_nowait, {"type": "line", "timestamp": timestamp, "text": text}
        )

    def on_level(percent: int, raw: float):
        loop.call_soon_threadsafe(
            line_queue.put_nowait, {"type": "level", "percent": percent}
        )

    recorder = core.LiveRecorder(on_chunk=on_chunk, work_dir=CURSOS_DIR, on_level=on_level)

    device_param = websocket.query_params.get("device")
    device_index = int(device_param) if device_param not in (None, "") else None

    try:
        device_name = recorder.start(device_index=device_index)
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
        with open(path, "a", encoding="utf-8") as f:
            f.write("---\n\n")
            f.write(f"**Fin:** {datetime.datetime.now().strftime('%H:%M:%S')}\n")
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
