import 'package:audioplayers/audioplayers.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_tts/flutter_tts.dart';
import 'package:image_picker/image_picker.dart' show XFile;
import 'package:path_provider/path_provider.dart';
import 'package:record/record.dart';

import '../network/api_client.dart';
import '../network/upload_service.dart';

/// Servicio de voz: grabación de notas, transcripción (STT) y lectura (TTS).
///
/// - STT: POST /stt  { audio_url } -> { text }   (Azure AI Speech en backend)
/// - TTS: POST /tts  { text, voice } -> { audio_url }. Si el servidor no tiene
///   el servicio de voz (503) o no responde, se lee con la voz del propio
///   teléfono o navegador (flutter_tts), así el adulto mayor siempre escucha.
///
/// Pensado para la vista del adulto mayor (chat con voz) y notas de voz en el
/// chat familiar-cuidadora.
class SpeechService {
  SpeechService(this._api, this._uploads);

  final ApiClient _api;
  final UploadService _uploads;
  // Se crean al usarlos (la voz del dispositivo no necesita el reproductor).
  AudioRecorder? _recorderInstance;
  AudioPlayer? _playerInstance;
  AudioRecorder get _recorder => _recorderInstance ??= AudioRecorder();
  AudioPlayer get _player => _playerInstance ??= AudioPlayer();
  late final FlutterTts _tts = FlutterTts();

  String? _currentPath;

  /// El servidor respondió que no tiene voz: no se le vuelve a pedir.
  bool _serverTtsUnavailable = false;
  bool _deviceTtsReady = false;

  /// Lo último se está leyendo con la voz del dispositivo (no con audio).
  bool _usingDevice = false;
  String? _lastText;

  Future<bool> get hasPermission => _recorder.hasPermission();

  /// Comienza a grabar una nota de voz en un archivo temporal.
  Future<void> startRecording() async {
    if (!await _recorder.hasPermission()) {
      throw StateError('Permiso de micrófono no concedido.');
    }
    final stamp = DateTime.now().millisecondsSinceEpoch;
    // En el navegador no hay carpeta temporal ni AAC: se graba WAV en memoria.
    if (kIsWeb) {
      _currentPath = 'voice_$stamp.wav';
      await _recorder.start(
        const RecordConfig(encoder: AudioEncoder.wav),
        path: _currentPath!,
      );
      return;
    }
    final dir = await getTemporaryDirectory();
    _currentPath = '${dir.path}/voice_$stamp.m4a';
    await _recorder.start(
      const RecordConfig(encoder: AudioEncoder.aacLc),
      path: _currentPath!,
    );
  }

  /// Detiene la grabación y devuelve el archivo resultante.
  Future<XFile?> stopRecording() async {
    final path = await _recorder.stop();
    if (path == null) return null;
    // En web, path es una URL blob: el nombre real viene de _currentPath.
    final name = (_currentPath ?? path).split('/').last;
    return XFile(path, name: name, mimeType: kIsWeb ? 'audio/wav' : null);
  }

  /// Sube el audio y devuelve su URL (para adjuntar a un mensaje).
  Future<String> uploadVoiceNote(XFile audio) async {
    final uploaded = await _uploads.uploadFile(audio, kind: 'audio');
    return uploaded.fileUrl;
  }

  /// Transcribe un audio ya subido (STT).
  Future<String> transcribe(String audioUrl) async {
    final res = await _api.post<Map<String, dynamic>>('/stt',
        data: {'audio_url': audioUrl});
    return (res['text'] ?? '') as String;
  }

  /// Graba, sube y transcribe en un solo paso.
  Future<({String text, String audioUrl})> recordAndTranscribe(XFile audio) async {
    final url = await uploadVoiceNote(audio);
    final text = await transcribe(url);
    return (text: text, audioUrl: url);
  }

  /// Convierte texto a voz y lo reproduce (TTS) — útil para el adulto mayor.
  ///
  /// Primero pide la voz neural al servidor; si no está disponible, usa la voz
  /// del dispositivo. Con la voz del dispositivo, el Future termina cuando
  /// acaba de leer.
  Future<void> speak(String text, {String voice = 'es-MX-DaliaNeural'}) async {
    _lastText = text;
    if (!_serverTtsUnavailable) {
      try {
        final res = await _api
            .post<Map<String, dynamic>>('/tts', data: {'text': text, 'voice': voice})
            .timeout(const Duration(seconds: 8));
        final audioUrl = res['audio_url'] as String?;
        if (audioUrl != null && audioUrl.isNotEmpty) {
          await _stopDevice();
          _usingDevice = false;
          await _player.play(UrlSource(audioUrl));
          return;
        }
      } on ApiException catch (e) {
        // 503 TTS_UNAVAILABLE: el servidor no tiene el servicio de voz.
        if (e.statusCode == 503 || e.statusCode == 404) {
          _serverTtsUnavailable = true;
        }
      } catch (_) {
        // Sin red o el audio no se pudo reproducir: se lee en el dispositivo.
      }
    }
    await _speakOnDevice(text);
  }

  Future<void> _speakOnDevice(String text) async {
    if (!_deviceTtsReady) {
      var language = 'es-ES';
      for (final lang in const ['es-CL', 'es-US', 'es-MX', 'es-ES']) {
        try {
          if (await _tts.isLanguageAvailable(lang) == true) {
            language = lang;
            break;
          }
        } catch (_) {
          break;
        }
      }
      await _tts.setLanguage(language);
      // Más lento que lo normal, para el adulto mayor (la escala cambia en web).
      await _tts.setSpeechRate(kIsWeb ? 0.85 : 0.42);
      await _tts.awaitSpeakCompletion(true);
      _deviceTtsReady = true;
    }
    await _playerInstance?.stop();
    _usingDevice = true;
    await _tts.speak(text);
  }

  Future<void> _stopDevice() async {
    if (_deviceTtsReady) await _tts.stop();
  }

  Future<void> playUrl(String url) => _player.play(UrlSource(url));

  Future<void> stopPlayback() async {
    await _stopDevice();
    await _playerInstance?.stop();
  }

  Future<void> pausePlayback() async {
    if (_usingDevice) {
      await _tts.stop();
    } else {
      await _player.pause();
    }
  }

  /// Con la voz del dispositivo no se puede continuar a mitad de frase: vuelve
  /// a leer desde el principio.
  Future<void> resumePlayback() async {
    if (_usingDevice) {
      final text = _lastText;
      if (text != null) await _speakOnDevice(text);
    } else {
      await _player.resume();
    }
  }
  Stream<PlayerState> get playerStateStream => _player.onPlayerStateChanged;

  Future<void> dispose() async {
    await _stopDevice();
    await _recorderInstance?.dispose();
    await _playerInstance?.dispose();
  }
}

final speechServiceProvider = Provider<SpeechService>((ref) {
  final s = SpeechService(
    ref.watch(apiClientProvider),
    ref.watch(uploadServiceProvider),
  );
  ref.onDispose(s.dispose);
  return s;
});
