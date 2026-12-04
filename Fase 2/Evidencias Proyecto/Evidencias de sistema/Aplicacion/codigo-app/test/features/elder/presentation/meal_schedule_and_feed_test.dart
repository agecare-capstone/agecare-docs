// Horario de comidas que arma la familia, botón "Chat" del adulto mayor y
// "Para ti" con noticias (con enlace) y chistes.
import 'package:agecare_app/core/speech/speech_service.dart';
import 'package:agecare_app/core/theme/app_theme.dart';
import 'package:agecare_app/features/elder/application/elder_providers.dart';
import 'package:agecare_app/features/elder/domain/models.dart';
import 'package:agecare_app/features/elder/presentation/elder_content_screen.dart';
import 'package:agecare_app/features/elder/presentation/elder_home_screen.dart';
import 'package:agecare_app/features/nutrition/presentation/meal_schedule_section.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeSpeech extends Fake implements SpeechService {
  @override
  Future<void> speak(String text, {String voice = 'es-MX-DaliaNeural'}) async {}
}

Future<void> _pump(WidgetTester tester, Widget child) async {
  tester.view.physicalSize = const Size(430, 3000);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(ProviderScope(
    overrides: [
      elderPatientIdProvider.overrideWithValue('p-elena'),
      speechServiceProvider.overrideWithValue(_FakeSpeech()),
    ],
    child: MaterialApp(theme: AppTheme.light(), home: child),
  ));
  await tester.pumpAndSettle(const Duration(milliseconds: 500));
}

void main() {
  testWidgets('la familia agrega una comida con hora y la quita del horario',
      (tester) async {
    await _pump(
        tester,
        const Scaffold(
            body: SingleChildScrollView(
                child: MealScheduleSection(patientId: 'p-elena', canEdit: true))));

    expect(find.text('08:30'), findsOneWidget);
    expect(find.text('Desayuno'), findsOneWidget);
    expect(find.text('13:00'), findsOneWidget);

    await tester.tap(find.byKey(const Key('meal-schedule-add')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('meal-type-dinner')));
    await tester.pumpAndSettle();
    expect(find.text('Hora: 20:30'), findsOneWidget);
    await tester.tap(find.byKey(const Key('meal-schedule-save')));
    await tester.pumpAndSettle();

    expect(find.text('Cena'), findsOneWidget);
    expect(find.text('20:30'), findsOneWidget);

    await tester.tap(find.byKey(const Key('meal-schedule-remove-s-desayuno')));
    await tester.pumpAndSettle();
    expect(find.text('Desayuno'), findsNothing);
  });

  testWidgets('sin permiso de edición solo se ve el horario', (tester) async {
    await _pump(
        tester,
        const Scaffold(
            body: SingleChildScrollView(
                child: MealScheduleSection(patientId: 'p-elena', canEdit: false))));
    expect(find.text('Almuerzo'), findsOneWidget);
    expect(find.byKey(const Key('meal-schedule-add')), findsNothing);
  });

  testWidgets('el botón grande del adulto mayor se llama "Chat"', (tester) async {
    await _pump(tester, const ElderHomeScreen());
    expect(find.text('Chat'), findsOneWidget);
    expect(find.textContaining('Llamar a la'), findsNothing);
  });

  testWidgets('"Para ti" muestra la noticia con su enlace y "Ver otros"',
      (tester) async {
    await _pump(tester, const ElderContentScreen());
    expect(find.text('Santiago tendrá un fin de semana soleado'), findsOneWidget);
    expect(find.text('Fuente: Meteorología'), findsOneWidget);
    expect(find.byKey(const Key('open-c-news')), findsOneWidget);
    expect(find.byKey(const Key('open-c-joke')), findsNothing);
    await tester.dragUntilVisible(find.byKey(const Key('feed-more')),
        find.byType(ListView), const Offset(0, -300));
    expect(find.byKey(const Key('feed-more')), findsOneWidget);
  });

  test('ContentItem lee lo que manda el servidor', () {
    final news = ContentItem.fromJson({
      'content_id': 'news-1',
      'kind': 'news',
      'title': 'Titular',
      'body': 'BioBioChile',
      'source': 'BioBioChile',
      'url': 'https://example.com/nota',
    });
    expect(news.id, 'news-1');
    expect(news.isNews, isTrue);
    expect(news.url, 'https://example.com/nota');
    expect(news.spokenText, 'Titular. Fuente: BioBioChile.');

    final joke = ContentItem.fromJson(
        {'content_id': 'j-1', 'kind': 'joke', 'title': 'El pez', 'body': '¡Nada, nada!'});
    expect(joke.type, ContentType.joke);
    expect(joke.url, isNull);
    expect(joke.spokenText, 'El pez. ¡Nada, nada!');
  });
}
