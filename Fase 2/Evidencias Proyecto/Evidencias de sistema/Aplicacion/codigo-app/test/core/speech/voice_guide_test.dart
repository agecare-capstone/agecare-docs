// Guía por voz opcional: con el ajuste apagado, tocar botones no habla; lo que
// el adulto mayor pide escuchar (chistes, noticias) suena igual.
import 'package:agecare_app/core/accessibility/accessibility_settings.dart';
import 'package:agecare_app/core/speech/speech_service.dart';
import 'package:agecare_app/core/speech/voice_guide.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeSpeech extends Fake implements SpeechService {
  final spoken = <String>[];

  @override
  Future<void> speak(String text, {String voice = 'es-MX-DaliaNeural'}) async =>
      spoken.add(text);
}

class _MemoryStore implements AccessibilityStore {
  final values = <String, String>{};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async => values[key] = value;
}

void main() {
  test('la guía habla solo si está encendida; la voz directa siempre', () async {
    final speech = _FakeSpeech();
    final container = ProviderContainer(overrides: [
      speechServiceProvider.overrideWithValue(speech),
      accessibilityStoreProvider.overrideWithValue(_MemoryStore()),
    ]);
    addTearDown(container.dispose);
    final guide = container.read(voiceGuideProvider);
    // Deja terminar la carga inicial de los ajustes guardados.
    container.read(accessibilityProvider);
    await Future<void>.delayed(Duration.zero);

    await guide.speak('Mis remedios');
    expect(speech.spoken, ['Mis remedios']);

    await container.read(accessibilityProvider.notifier).setVoiceGuide(false);
    await guide.speak('Mis fotos');
    expect(speech.spoken, ['Mis remedios'], reason: 'con la guía apagada no habla');

    // Un chiste se pide a propósito: usa la voz directa y suena igual.
    await container.read(speechServiceProvider).speak('Un chiste');
    expect(speech.spoken, ['Mis remedios', 'Un chiste']);
  });
}
