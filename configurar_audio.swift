#!/usr/bin/env swift
//
// configurar_audio.swift
//
// Crea automáticamente un "Dispositivo de Múltiples Salidas" que combina
// BlackHole 2ch con tu salida de audio actual (audífonos/altavoces), y lo
// activa como salida del sistema. Equivale a hacerlo a mano en
// Configuración de Audio MIDI, pero en un solo paso.
//
// Uso: swift configurar_audio.swift
//
// Nota: usa APIs públicas de CoreAudio. Si tu Mac pide permisos la primera
// vez, acéptalos. Si algo falla, el mensaje de error lo indica — siempre
// puedes hacerlo a mano en Audio MIDI Setup como respaldo.

import CoreAudio
import Foundation

func getAllDevices() -> [AudioDeviceID] {
    var propertySize: UInt32 = 0
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDevices,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &propertySize)
    let count = Int(propertySize) / MemoryLayout<AudioDeviceID>.size
    var deviceIDs = [AudioDeviceID](repeating: 0, count: count)
    AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &propertySize, &deviceIDs)
    return deviceIDs
}

func getDeviceName(_ id: AudioDeviceID) -> String {
    var name: CFString = "" as CFString
    var size = UInt32(MemoryLayout<CFString>.size)
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioObjectPropertyName,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    AudioObjectGetPropertyData(id, &address, 0, nil, &size, &name)
    return name as String
}

func getDeviceUID(_ id: AudioDeviceID) -> String {
    var uid: CFString = "" as CFString
    var size = UInt32(MemoryLayout<CFString>.size)
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyDeviceUID,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    AudioObjectGetPropertyData(id, &address, 0, nil, &size, &uid)
    return uid as String
}

func deviceHasOutputChannels(_ id: AudioDeviceID) -> Bool {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyStreamConfiguration,
        mScope: kAudioDevicePropertyScopeOutput,
        mElement: kAudioObjectPropertyElementMain
    )
    var size: UInt32 = 0
    let status = AudioObjectGetPropertyDataSize(id, &address, 0, nil, &size)
    if status != noErr || size == 0 { return false }
    let bufferListPtr = UnsafeMutablePointer<AudioBufferList>.allocate(capacity: Int(size))
    defer { bufferListPtr.deallocate() }
    AudioObjectGetPropertyData(id, &address, 0, nil, &size, bufferListPtr)
    let bufferList = UnsafeMutableAudioBufferListPointer(bufferListPtr)
    return bufferList.reduce(0) { $0 + Int($1.mNumberChannels) } > 0
}

func getDefaultOutputDevice() -> AudioDeviceID {
    var deviceID: AudioDeviceID = 0
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDefaultOutputDevice,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &deviceID)
    return deviceID
}

func setDefaultOutputDevice(_ id: AudioDeviceID) {
    var deviceID = id
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDefaultOutputDevice,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    AudioObjectSetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, UInt32(MemoryLayout<AudioDeviceID>.size), &deviceID)
}

// ---------- Lógica principal ----------

let allDevices = getAllDevices()

guard let blackhole = allDevices.first(where: { getDeviceName($0).lowercased().contains("blackhole") }) else {
    print("ERROR: no se encontró BlackHole. Instálalo con: brew install blackhole-2ch")
    exit(1)
}

let currentDefault = getDefaultOutputDevice()
let currentDefaultUID = getDeviceUID(currentDefault)
let currentDefaultName = getDeviceName(currentDefault)

if currentDefaultUID == getDeviceUID(blackhole) {
    print("ERROR: tu salida actual ya es BlackHole — conecta primero tus audífonos/altavoces normales y vuelve a intentar, para poder combinarlos.")
    exit(1)
}

// Si ya existe un Multi-Output Device creado antes por este script, lo reutiliza.
let existingName = "Multi-Output (Clases - auto)"
if let existing = allDevices.first(where: { getDeviceName($0) == existingName }) {
    setDefaultOutputDevice(existing)
    print("Ya existía \"\(existingName)\" — lo activé como salida del sistema.")
    exit(0)
}

let blackholeUID = getDeviceUID(blackhole)

let subDeviceList: [[String: Any]] = [
    [kAudioSubDeviceUIDKey as String: currentDefaultUID],
    [kAudioSubDeviceUIDKey as String: blackholeUID],
]

let description: [String: Any] = [
    kAudioAggregateDeviceNameKey as String: existingName,
    kAudioAggregateDeviceUIDKey as String: "com.transcriptor-clases.multioutput.\(UUID().uuidString)",
    kAudioAggregateDeviceSubDeviceListKey as String: subDeviceList,
    kAudioAggregateDeviceMasterSubDeviceKey as String: currentDefaultUID,
    kAudioAggregateDeviceIsStackedKey as String: 1,
]

var newDeviceID: AudioDeviceID = 0
let status = AudioHardwareCreateAggregateDevice(description as CFDictionary, &newDeviceID)

if status != noErr {
    print("ERROR: no se pudo crear el dispositivo (código \(status)). Créalo a mano en Configuración de Audio MIDI.")
    exit(1)
}

setDefaultOutputDevice(newDeviceID)
print("Listo: creé \"\(existingName)\" combinando BlackHole + \(currentDefaultName), y lo activé como salida del sistema.")
print("Recuerda subir el volumen de BlackHole dentro de Configuración de Audio MIDI si no transcribe nada.")
