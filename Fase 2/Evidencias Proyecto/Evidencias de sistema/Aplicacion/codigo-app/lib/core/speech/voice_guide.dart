import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../accessibility/accessibility_settings.dart';
import 'speech_service.dart';

/// Guía por voz del adulto mayor: lee en voz alta lo que toca (botones,
/// tarjetas, confirmaciones y mensajes nuevos del chat).
///
/// Se puede apagar en Ajustes ("Leer en voz alta lo que toco"). Lo que el
/// usuario pide escuchar a propósito (un chiste, una noticia, la ayuda) usa
/// [SpeechService] directamente y suena siempre.
class VoiceGuide {
  VoiceGuide(this._speech, this._enabled);

  final SpeechService _speech;
  final bool Function() _enabled;

  bool get enabled => _enabled();

  Future<void> speak(String text) async {
    if (!enabled) return;
    await _speech.speak(text);
  }
}

final voiceGuideProvider = Provider<VoiceGuide>((ref) => VoiceGuide(
      ref.watch(speechServiceProvider),
      () => ref.read(accessibilityProvider).voiceGuide,
    ));
