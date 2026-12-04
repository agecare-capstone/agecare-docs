// Si el servidor no tiene el servicio de voz (503), se lee con la voz del
// teléfono o navegador: el adulto mayor siempre escucha el chiste.
import 'package:agecare_app/core/network/api_client.dart';
import 'package:agecare_app/core/network/upload_service.dart';
import 'package:agecare_app/core/speech/speech_service.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

class _NoTtsApi extends Fake implements ApiClient {
  int ttsCalls = 0;

  @override
  Future<T> post<T>(String path, {Object? data}) async {
    ttsCalls++;
    throw ApiException(
        statusCode: 503,
        code: 'TTS_UNAVAILABLE',
        message: 'La lectura en voz alta no está disponible en este momento.');
  }
}

class _NoUploads extends Fake implements UploadService {}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final calls = <MethodCall>[];

  setUp(() {
    calls.clear();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(const MethodChannel('flutter_tts'),
            (call) async {
      calls.add(call);
      if (call.method == 'isLanguageAvailable') {
        return call.arguments == 'es-CL';
      }
      return 1;
    });
  });

  test('sin voz en el servidor, lee con la voz del dispositivo en español',
      () async {
    final api = _NoTtsApi();
    final speech = SpeechService(api, _NoUploads());

    // Con la voz del dispositivo, speak termina al acabar de leer: no se espera.
    speech.speak('¿Qué le dice un pez a otro pez? ¡Nada, nada!').ignore();
    await Future<void>.delayed(const Duration(milliseconds: 50));

    expect(api.ttsCalls, 1);
    final setLanguage = calls.firstWhere((c) => c.method == 'setLanguage');
    expect(setLanguage.arguments, 'es-CL');
    final spoken = calls.where((c) => c.method == 'speak').toList();
    expect(spoken, hasLength(1));
    expect(spoken.single.arguments,
        '¿Qué le dice un pez a otro pez? ¡Nada, nada!');

    // Ya sabe que el servidor no tiene voz: no lo vuelve a pedir.
    speech.speak('Otro chiste').ignore();
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(api.ttsCalls, 1);
    expect(calls.where((c) => c.method == 'speak').last.arguments,
        'Otro chiste');
  });
}
