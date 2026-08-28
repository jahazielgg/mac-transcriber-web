"""
Núcleo de grabación + transcripción local con whisper.cpp.
Reutilizado por app.py (la web app). No depende de ninguna API externa.
"""

import os
import sys
import time
import queue
import threading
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

# Umbral de silencio: si el audio de un fragmento no supera este nivel
# (RMS, escala 0-1), se salta la transcripción en vez de mandarlo a
# whisper.cpp — evita que "alucine" texto como "[MÚSICA]" sobre silencio.
# Hay dos umbrales porque BlackHole entrega audio de línea (nivel alto,
# consistente) mientras que el micrófono físico capta sonido ambiente
# mucho más flojo — con el mismo umbral, el mic se saltaría casi todo.
SILENCE_RMS_THRESHOLD_SYSTEM = 0.008   # BlackHole / audio del sistema
SILENCE_RMS_THRESHOLD_MIC = 0.0019     # micrófono físico (sonido ambiente)

# Ganancia aplicada al micrófono físico para que capte mejor una clase
# hablada a distancia ("micrófono de ambiente"). No aplica a BlackHole,
# que ya llega a nivel de línea. Si se satura o distorsiona, bájala; si
# sigue sonando muy bajo, súbela.
MIC_GAIN = 4.0
# ========================================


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


def save_wav_chunk(frames, path):
    audio_data = np.concatenate(frames, axis=0)
    audio_int16 = np.int16(audio_data * 32767)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(audio_int16.tobytes())
    return audio_data


def chunk_rms(audio_data):
    return float(np.sqrt(np.mean(np.square(audio_data))))


def transcribe_chunk_local(wav_path, tmp_id):
    out_prefix = wav_path.replace(".wav", f"_{tmp_id}")
    result = subprocess.run(
        [
            WHISPER_BIN,
            "-m", WHISPER_MODEL,
            "-f", wav_path,
            "-l", LANGUAGE,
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
        self._gain = 1.0
        self._silence_threshold = SILENCE_RMS_THRESHOLD_SYSTEM

    def _audio_callback(self, indata, frames, time_info, status):
        data = indata if self._gain == 1.0 else np.clip(indata * self._gain, -1.0, 1.0)
        self.audio_queue.put(data.copy())
        with self._frame_lock:
            self._latest_frame = data.copy()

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

            if time.time() - last_flush >= CHUNK_SECONDS and frames:
                self._chunk_counter += 1
                tmp_path = os.path.join(self.work_dir, "chunk_tmp.wav")
                audio_data = save_wav_chunk(frames, tmp_path)
                frames = []
                last_flush = time.time()

                level = chunk_rms(audio_data)
                if level < self._silence_threshold:
                    print(f"[silencio] nivel={level:.4f} (umbral={self._silence_threshold}) — fragmento saltado")
                    continue

                text = transcribe_chunk_local(tmp_path, self._chunk_counter)
                if text:
                    self.on_chunk(text)

    def start(self, device_index=None):
        device_index, device_name = resolve_input_device(device_index)

        is_blackhole = DEVICE_NAME_HINT.lower() in device_name.lower()
        self._gain = 1.0 if is_blackhole else MIC_GAIN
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
