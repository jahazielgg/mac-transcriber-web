"""
Núcleo de grabación + transcripción local con whisper.cpp.
Reutilizado por app.py (la web app). No depende de ninguna API externa.
"""

import json
import os
import sys
import time
import queue
import threading
import uuid
import wave
import subprocess

import sounddevice as sd
import numpy as np

# ============ CONFIGURACIÓN ============
CHUNK_SECONDS = 8
SAMPLE_RATE = 16000
CHANNELS = 1
DEVICE_NAME_HINT = "BlackHole"

WHISPER_BIN = os.path.expanduser("~/whisper.cpp/build/bin/whisper-cli")
WHISPER_MODEL = os.path.expanduser("~/whisper.cpp/models/ggml-small.bin")
LANGUAGE = "es"

# Para transcribir audios subidos (no en vivo) usamos un modelo más grande y
# preciso: no hay presión de tiempo real como en la grabación en vivo (que
# tiene que mantenerse al día cada CHUNK_SECONDS), así que podemos pagar el
# costo extra a cambio de mejor calidad.
WHISPER_MODEL_UPLOAD = os.path.expanduser("~/whisper.cpp/models/ggml-large-v3-turbo.bin")
UPLOAD_CHUNK_SECONDS = 30
FFMPEG_BIN = "ffmpeg"

# Umbral de silencio: si el audio de un fragmento no supera este nivel
# (RMS, escala 0-1), se salta la transcripción en vez de mandarlo a
# whisper.cpp — evita que "alucine" texto como "[MÚSICA]" sobre silencio.
# Hay dos umbrales porque BlackHole entrega audio de línea (nivel alto,
# consistente) mientras que el micrófono físico capta sonido ambiente
# mucho más flojo — con el mismo umbral, el mic se saltaría casi todo.
SILENCE_RMS_THRESHOLD_SYSTEM = 0.008   # BlackHole / audio del sistema
SILENCE_RMS_THRESHOLD_MIC = 0.0019     # micrófono físico (sonido ambiente)

# Normalización automática por fragmento: si el pico de un fragmento (que ya
# pasó el filtro de silencio) viene por debajo de este nivel, se amplifica
# hasta llegar a él antes de mandarlo a whisper.cpp. whisper transcribe peor
# audio flojo aunque una persona lo escuche perfectamente bien — a diferencia
# de una ganancia fija, esto solo sube el volumen cuando hace falta (un
# fragmento de BlackHole, que ya viene fuerte, no se toca) y nunca lo hace
# más allá de NORMALIZE_MAX_GAIN, para no amplificar ruido puro hasta la
# locura si el pico es casi cero.
NORMALIZE_TARGET_PEAK = 0.8
NORMALIZE_MAX_GAIN = 8.0
# ========================================

SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")

DEFAULT_SETTINGS = {
    "live_model": os.path.basename(WHISPER_MODEL),
    "upload_model": os.path.basename(WHISPER_MODEL_UPLOAD),
    "live_chunk_seconds": CHUNK_SECONDS,
    "upload_chunk_seconds": UPLOAD_CHUNK_SECONDS,
}

# Límites razonables para los sliders de la UI. En vivo el fragmento no
# puede ser tan largo que la transcripción no alcance a mantenerse al día
# con la clase; en audios subidos no hay esa presión, pero fragmentos muy
# largos hacen que el "va saliendo mientras procesa" se sienta menos fluido.
LIVE_CHUNK_SECONDS_RANGE = (4, 30)
UPLOAD_CHUNK_SECONDS_RANGE = (10, 120)

# Para mostrar en la UI qué tan rápido/preciso es cada modelo, sin que el
# usuario tenga que adivinarlo. Se compara por substring del nombre del
# archivo — el orden importa: los nombres más específicos van primero
# (p.ej. "large-v3-turbo" antes que "large-v3", porque "large-v3" es
# substring de "large-v3-turbo").
MODEL_QUALITY_NOTES = [
    ("large-v3-turbo", "Casi tan rápido como medium, calidad muy cercana a large-v3 — el mejor balance para audios subidos."),
    ("large-v3", "La mejor calidad disponible en whisper.cpp, pero el más lento."),
    ("large-v2", "Muy buena calidad, algo más lento que large-v3."),
    ("large-v1", "Calidad alta, versión más antigua del modelo grande."),
    ("medium", "Más preciso que small, notablemente más lento."),
    ("small", "Buen balance velocidad/calidad — el default para grabar en vivo."),
    ("base", "Rápido, calidad básica — se nota en frases largas o con ruido."),
    ("tiny", "Muy rápido, calidad baja — solo para pruebas rápidas."),
]


def describe_model_quality(filename: str) -> str:
    name = filename.lower()
    for key, desc in MODEL_QUALITY_NOTES:
        if key in name:
            extra = ""
            if ".en" in name:
                extra = " Solo transcribe inglés."
            elif "-q5" in name or "-q8" in name:
                extra = " Versión cuantizada: más liviana y rápida, calidad casi igual."
            return desc + extra
    return "Modelo personalizado — no tengo una nota de calidad para este."


def list_available_models():
    """Modelos .bin reales en ~/whisper.cpp/models (se excluyen los
    'for-tests-*', que son stubs de pruebas de unos KB, no modelos usables)."""
    models_dir = os.path.dirname(WHISPER_MODEL)
    result = []
    if os.path.isdir(models_dir):
        for fname in sorted(os.listdir(models_dir)):
            if not fname.endswith(".bin") or fname.startswith("for-tests-"):
                continue
            path = os.path.join(models_dir, fname)
            size_bytes = os.path.getsize(path)
            if size_bytes < 10 * 1024 * 1024:  # <10MB no es un modelo real usable
                continue
            result.append({
                "filename": fname,
                "size_mb": round(size_bytes / (1024 * 1024), 1),
                "quality_note": describe_model_quality(fname),
            })
    return result


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    if os.path.isfile(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            for key in DEFAULT_SETTINGS:
                if key in saved:
                    settings[key] = saved[key]
        except (json.JSONDecodeError, OSError):
            pass
    return settings


def save_settings(new_settings: dict):
    settings = load_settings()
    for key in DEFAULT_SETTINGS:
        if key in new_settings:
            settings[key] = new_settings[key]
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
    return settings


def resolve_model_path(filename: str, fallback: str) -> str:
    """Convierte un nombre de archivo de modelo (lo que se guarda en
    settings.json) en la ruta completa; si no existe, cae de vuelta al
    modelo por default para no romper la transcripción."""
    if not filename:
        return fallback
    candidate = os.path.join(os.path.dirname(WHISPER_MODEL), filename)
    return candidate if os.path.isfile(candidate) else fallback


def check_whisper_setup():
    problems = []
    if not os.path.isfile(WHISPER_BIN):
        problems.append(f"No se encontró el binario de whisper.cpp en: {WHISPER_BIN}")
    if not os.path.isfile(WHISPER_MODEL):
        problems.append(f"No se encontró el modelo en: {WHISPER_MODEL}")
    return problems


def find_blackhole_device():
    devices = sd.query_devices()
    for idx, dev in enumerate(devices):
        if DEVICE_NAME_HINT.lower() in dev["name"].lower() and dev["max_input_channels"] > 0:
            return idx, dev["name"]
    return None, None


def list_input_devices():
    """Devuelve todos los dispositivos de entrada disponibles (mic, BlackHole, etc.)
    para que el usuario elija de dónde grabar en la interfaz."""
    devices = sd.query_devices()
    try:
        default_input = sd.default.device[0]
    except Exception:
        default_input = None

    result = []
    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] <= 0:
            continue
        result.append({
            "index": idx,
            "name": dev["name"],
            "is_default": idx == default_input,
            "is_blackhole": DEVICE_NAME_HINT.lower() in dev["name"].lower(),
        })
    return result


MULTI_OUTPUT_NAME = "Multi-Output (Clases - auto)"


def get_output_status():
    """Estado actual de la salida de audio del sistema, para mostrarlo en el
    panel de "Configurar audio" (con sonido / sin sonido / sin configurar)."""
    try:
        out_index = sd.default.device[1]
        name = sd.query_devices(out_index)["name"]
    except Exception:
        return {"mode": "unknown", "device_name": None}

    if name == MULTI_OUTPUT_NAME:
        return {"mode": "audible", "device_name": name}
    if DEVICE_NAME_HINT.lower() in name.lower():
        return {"mode": "silent", "device_name": name}
    return {"mode": "normal", "device_name": name}


def resolve_input_device(device_index=None):
    """Resuelve qué dispositivo de entrada usar: si se pide uno explícito lo valida,
    si no, cae de vuelta a BlackHole (comportamiento histórico)."""
    if device_index is not None:
        devices = sd.query_devices()
        if not (0 <= device_index < len(devices)) or devices[device_index]["max_input_channels"] <= 0:
            raise RuntimeError(f"Dispositivo de entrada inválido (índice {device_index}).")
        return device_index, devices[device_index]["name"]

    idx, name = find_blackhole_device()
    if idx is None:
        raise RuntimeError("No se encontró el dispositivo BlackHole. ¿Está instalado?")
    return idx, name


def save_wav_chunk(audio_data, path):
    audio_int16 = np.int16(np.clip(audio_data, -1.0, 1.0) * 32767)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(audio_int16.tobytes())


def chunk_rms(audio_data):
    return float(np.sqrt(np.mean(np.square(audio_data))))


def normalize_chunk(audio_data):
    """Sube el volumen de un fragmento flojo hasta un pico objetivo, sin
    tocar los que ya vienen suficientemente fuertes (p.ej. BlackHole)."""
    peak = float(np.max(np.abs(audio_data))) if audio_data.size else 0.0
    if peak <= 1e-6:
        return audio_data
    gain = min(NORMALIZE_TARGET_PEAK / peak, NORMALIZE_MAX_GAIN)
    if gain <= 1.0:
        return audio_data
    return np.clip(audio_data * gain, -1.0, 1.0)


def transcribe_chunk_local(wav_path, tmp_id, model=WHISPER_MODEL, language=LANGUAGE):
    out_prefix = wav_path.replace(".wav", f"_{tmp_id}")
    result = subprocess.run(
        [
            WHISPER_BIN,
            "-m", model,
            "-f", wav_path,
            "-l", language,
            "-nt",
            "-otxt",
            "-of", out_prefix,
        ],
        capture_output=True,
        text=True,
    )
    txt_path = out_prefix + ".txt"
    if os.path.isfile(txt_path):
        with open(txt_path, "r", encoding="utf-8") as f:
            text = f.read().strip()
        os.remove(txt_path)
        return text
    else:
        if result.stderr:
            print(f"[whisper.cpp error] {result.stderr[-300:]}", file=sys.stderr)
        return ""


def format_hms(seconds: float) -> str:
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def transcribe_audio_file(input_path, work_dir, on_progress, model=WHISPER_MODEL_UPLOAD,
                           chunk_seconds=UPLOAD_CHUNK_SECONDS, language=LANGUAGE):
    """Transcribe un archivo de audio completo (cualquier formato que
    entienda ffmpeg — mp3, m4a, wav, etc.), sin límite de duración, en
    fragmentos secuenciales. Llama on_progress(kind, **data) por cada
    evento para que quien la use pueda ir mostrando/guardando resultados
    a medida que se procesan, en vez de esperar a que termine todo:

      on_progress("status", message=...)               al empezar/convertir
      on_progress("progress", elapsed=float, total=float)  tras cada fragmento
      on_progress("line", timestamp="HH:MM:SS", text=...)  cuando hay texto
      on_progress("done")                               al terminar bien
      on_progress("error", message=...)                 si algo falla

    Pensado para correr en un thread aparte (whisper.cpp/ffmpeg son
    bloqueantes) — no toca ningún estado compartido salvo lo que reciba
    on_progress.
    """
    job_id = uuid.uuid4().hex
    wav_path = os.path.join(work_dir, f"upload_{job_id}.wav")

    on_progress("status", message="Convirtiendo audio…")
    result = subprocess.run(
        [FFMPEG_BIN, "-y", "-i", input_path, "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), wav_path],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not os.path.isfile(wav_path):
        detail = (result.stderr or "").strip()[-400:]
        on_progress("error", message=f"No se pudo convertir el audio (¿formato no soportado?). {detail}")
        return

    on_progress("status", message="Transcribiendo…")
    chunk_tmp_path = os.path.join(work_dir, f"upload_{job_id}_chunk.wav")
    try:
        with wave.open(wav_path, "rb") as wf:
            framerate = wf.getframerate()
            total_frames = wf.getnframes()
            total_seconds = total_frames / framerate if framerate else 0.0
            chunk_frames = max(1, int(chunk_seconds * framerate))

            offset_seconds = 0.0
            chunk_idx = 0
            while True:
                raw = wf.readframes(chunk_frames)
                if not raw:
                    break
                chunk_idx += 1
                audio_data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32767.0
                actual_seconds = len(audio_data) / framerate

                level = chunk_rms(audio_data)
                if level >= SILENCE_RMS_THRESHOLD_MIC:
                    normalized = normalize_chunk(audio_data)
                    save_wav_chunk(normalized, chunk_tmp_path)
                    text = transcribe_chunk_local(chunk_tmp_path, f"{job_id}_{chunk_idx}", model=model, language=language)
                    if text:
                        on_progress("line", timestamp=format_hms(offset_seconds), text=text)

                offset_seconds += actual_seconds
                on_progress("progress", elapsed=offset_seconds, total=total_seconds)
    finally:
        if os.path.isfile(chunk_tmp_path):
            os.remove(chunk_tmp_path)
        if os.path.isfile(wav_path):
            os.remove(wav_path)

    on_progress("done")


class LiveRecorder:
    """
    Graba desde BlackHole y transcribe en fragmentos cortos, llamando a
    on_chunk(text) cada vez que hay texto nuevo. Corre en threads propios,
    pensado para ser controlado (start/stop) desde un endpoint async.
    """

    def __init__(self, on_chunk, work_dir, on_level=None):
        self.on_chunk = on_chunk
        self.on_level = on_level
        self.work_dir = work_dir
        self.audio_queue = queue.Queue()
        self.stop_event = threading.Event()
        self._rec_thread = None
        self._proc_thread = None
        self._level_thread = None
        self._chunk_counter = 0
        self._latest_frame = None
        self._frame_lock = threading.Lock()
        self._silence_threshold = SILENCE_RMS_THRESHOLD_SYSTEM
        self.model = WHISPER_MODEL
        self.chunk_seconds = CHUNK_SECONDS

    def _audio_callback(self, indata, frames, time_info, status):
        self.audio_queue.put(indata.copy())
        with self._frame_lock:
            self._latest_frame = indata.copy()

    def _level_loop(self):
        """Emite el nivel de audio ~8 veces por segundo, independiente
        de los fragmentos de transcripción, para alimentar un medidor
        (VU meter) en vivo en la interfaz."""
        while not self.stop_event.is_set():
            time.sleep(0.125)
            with self._frame_lock:
                frame = self._latest_frame
            if frame is not None and self.on_level:
                level = chunk_rms(frame)
                # normalizado a 0-100 para la barra visual (tope ~0.15 RMS)
                percent = min(100, int((level / 0.15) * 100))
                self.on_level(percent, level)

    def _recorder_loop(self, device_index):
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            device=device_index,
            callback=self._audio_callback,
        ):
            while not self.stop_event.is_set():
                time.sleep(0.1)

    def _processor_loop(self):
        frames = []
        last_flush = time.time()

        while not self.stop_event.is_set() or not self.audio_queue.empty():
            try:
                data = self.audio_queue.get(timeout=0.5)
                frames.append(data)
            except queue.Empty:
                pass

            if time.time() - last_flush >= self.chunk_seconds and frames:
                self._chunk_counter += 1
                audio_data = np.concatenate(frames, axis=0)
                frames = []
                last_flush = time.time()

                level = chunk_rms(audio_data)
                if level < self._silence_threshold:
                    print(f"[silencio] nivel={level:.4f} (umbral={self._silence_threshold}) — fragmento saltado")
                    continue

                audio_data = normalize_chunk(audio_data)
                tmp_path = os.path.join(self.work_dir, "chunk_tmp.wav")
                save_wav_chunk(audio_data, tmp_path)

                text = transcribe_chunk_local(tmp_path, self._chunk_counter, model=self.model)
                if text:
                    self.on_chunk(text)

    def start(self, device_index=None, model=None, chunk_seconds=None):
        device_index, device_name = resolve_input_device(device_index)

        self.model = model or WHISPER_MODEL
        self.chunk_seconds = chunk_seconds or CHUNK_SECONDS

        is_blackhole = DEVICE_NAME_HINT.lower() in device_name.lower()
        self._silence_threshold = SILENCE_RMS_THRESHOLD_SYSTEM if is_blackhole else SILENCE_RMS_THRESHOLD_MIC

        self._rec_thread = threading.Thread(target=self._recorder_loop, args=(device_index,), daemon=True)
        self._proc_thread = threading.Thread(target=self._processor_loop, daemon=True)
        self._level_thread = threading.Thread(target=self._level_loop, daemon=True)
        self._rec_thread.start()
        self._proc_thread.start()
        self._level_thread.start()
        return device_name

    def stop(self):
        self.stop_event.set()
        if self._rec_thread:
            self._rec_thread.join(timeout=5)
        if self._proc_thread:
            self._proc_thread.join(timeout=5)
        if self._level_thread:
            self._level_thread.join(timeout=2)
