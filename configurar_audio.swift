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

// El control de volumen del sistema no funciona sobre un Multi-Output Device
// (no es hardware real, solo mezcla sub-dispositivos), así que el volumen
// hay que fijarlo directo en el dispositivo real (tus bocinas/audífonos).
// Un dispositivo agregado recién creado no siempre hereda un volumen audible
// por default, así que lo dejamos explícito cada vez para no depender de eso.
func setDeviceVolume(_ id: AudioDeviceID, volume: Float32) {
    var vol = volume
    var masterAddress = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyVolumeScalar,
        mScope: kAudioDevicePropertyScopeOutput,
        mElement: kAudioObjectPropertyElementMain
    )
    if AudioObjectHasProperty(id, &masterAddress) {
        AudioObjectSetPropertyData(id, &masterAddress, 0, nil, UInt32(MemoryLayout<Float32>.size), &vol)
        return
    }
    // Algunos dispositivos no exponen volumen en el canal maestro, solo por
    // canal individual (típico en salidas estéreo: 1 = izquierdo, 2 = derecho).
    for channel: UInt32 in 1...2 {
        var channelAddress = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyVolumeScalar,
            mScope: kAudioDevicePropertyScopeOutput,
            mElement: channel
        )
        if AudioObjectHasProperty(id, &channelAddress) {
            AudioObjectSetPropertyData(id, &channelAddress, 0, nil, UInt32(MemoryLayout<Float32>.size), &vol)
        }
    }
}

func getTransportType(_ id: AudioDeviceID) -> UInt32 {
    var transportType: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyTransportType,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain
    )
    AudioObjectGetPropertyData(id, &address, 0, nil, &size, &transportType)
    return transportType
}

func unmuteDevice(_ id: AudioDeviceID) {
    var muted: UInt32 = 0
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyMute,
        mScope: kAudioDevicePropertyScopeOutput,
        mElement: kAudioObjectPropertyElementMain
    )
    if AudioObjectHasProperty(id, &address) {
        AudioObjectSetPropertyData(id, &address, 0, nil, UInt32(MemoryLayout<UInt32>.size), &muted)
    }
}

// ---------- Lógica principal ----------

let allDevices = getAllDevices()

guard let blackhole = allDevices.first(where: { getDeviceName($0).lowercased().contains("blackhole") }) else {
    print("ERROR: no se encontró BlackHole. Instálalo con: brew install blackhole-2ch")
    exit(1)
}

let existingName = "Multi-Output (Clases - auto)"

// Si la salida actual ya es nuestro propio Multi-Output (quedó así de una
// corrida anterior), cualquier otro dispositivo agregado, o BlackHole solo
// (modo silencioso), no sirve como "salida real" — hay que encontrar el
// hardware real (bocinas/audífonos físicos) en vez de anidar el aggregate
// dentro de sí mismo o combinar BlackHole consigo mismo.
func findRealHardwareOutput() -> AudioDeviceID? {
    var candidate = getDefaultOutputDevice()
    if getDeviceName(candidate) == existingName
        || getTransportType(candidate) == kAudioDeviceTransportTypeAggregate
        || candidate == blackhole {
        guard let real = allDevices.first(where: { c in
            c != blackhole
                && getDeviceName(c) != existingName
                && deviceHasOutputChannels(c)
                && getTransportType(c) != kAudioDeviceTransportTypeAggregate
                && getTransportType(c) != kAudioDeviceTransportTypeVirtual
        }) else { return nil }
        candidate = real
    }
    return candidate
}

let arguments = CommandLine.arguments

// Modo silencioso: pone la salida del sistema directo en BlackHole, sin
// combinarla con tus bocinas. Se sigue transcribiendo (BlackHole recibe el
// audio igual) pero no vas a escuchar nada — para cuando no necesitas oír
// la clase o el sonido molesta. No hace falta armar ningún Multi-Output
// para esto, BlackHole solo ya sirve como salida.
if arguments.contains("silent") {
    setDefaultOutputDevice(blackhole)
    print("Listo: la salida del sistema es BlackHole — se sigue transcribiendo, pero no vas a escuchar nada por tus bocinas.")
    print("Para volver a escuchar, usa \"Configurar audio\" (sin silenciar).")
    exit(0)
}

// Modo normal: regresa la salida a tu hardware real (bocinas/audífonos),
// sin BlackHole ni Multi-Output de por medio. Para cuando vas a grabar con
// el micrófono — no necesita BlackHole para nada, así que no hace falta
// ningún ruteo especial de audio.
if arguments.contains("normal") {
    guard let real = findRealHardwareOutput() else {
        print("ERROR: no encontré tu hardware real (bocinas/audífonos) para activarlo.")
        exit(1)
    }
    setDefaultOutputDevice(real)
    unmuteDevice(real)
    setDeviceVolume(real, volume: 0.65)
    print("Listo: la salida del sistema es \"\(getDeviceName(real))\" — normal, sin BlackHole ni Multi-Output.")
    exit(0)
}

guard let currentDefault = findRealHardwareOutput() else {
    print("ERROR: la salida actual ya es \"\(existingName)\" y no encontré tu hardware real (bocinas/audífonos) para combinarlo con BlackHole.")
    print("Cambia la salida a mano a tus bocinas/audífonos en Ajustes del Sistema > Sonido > Salida, y vuelve a darle a \"Configurar audio\".")
    exit(1)
}

let currentDefaultUID = getDeviceUID(currentDefault)
let currentDefaultName = getDeviceName(currentDefault)

// Si ya existe un Multi-Output Device creado antes por este script, lo destruye
// y lo vuelve a crear — así siempre queda con la corrección de drift aplicada
// (versiones viejas del script no la tenían) y con la salida actual correcta.
if let existing = allDevices.first(where: { getDeviceName($0) == existingName }) {
    AudioHardwareDestroyAggregateDevice(existing)
}

let blackholeUID = getDeviceUID(blackhole)

// BlackHole no tiene reloj de hardware propio, así que sin corrección de
// drift se desincroniza poco a poco de tus bocinas reales y eso produce
// crujidos/estática con el tiempo — a veces audibles también en el
// micrófono si algo más (como una videollamada) está usando el audio del
// sistema al mismo tiempo. El dispositivo "master" (tu salida real) no
// necesita corrección porque es la referencia de reloj.
let subDeviceList: [[String: Any]] = [
    [kAudioSubDeviceUIDKey as String: currentDefaultUID],
    [
        kAudioSubDeviceUIDKey as String: blackholeUID,
        kAudioSubDeviceDriftCompensationKey as String: 1,
    ],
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

// Deja el volumen real (tus bocinas/audífonos) en un nivel audible y sin
// mute — un Multi-Output recién creado no siempre lo hereda solo.
unmuteDevice(currentDefault)
setDeviceVolume(currentDefault, volume: 0.65)

print("Listo: creé \"\(existingName)\" combinando BlackHole + \(currentDefaultName), y lo activé como salida del sistema.")
print("IMPORTANTE: en la plataforma de la clase (Zoom/Meet/upc.class), elige como altavoz \"Predeterminado\" o \"\(existingName)\" — si eliges tus bocinas directamente ahí, el audio no pasará por BlackHole y no se transcribirá.")
