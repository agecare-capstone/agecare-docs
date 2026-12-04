// El adulto mayor confirma sus comidas con "Ya comí"; la familia recibe el
// aviso desde el servidor y lo ve en "Alimentación de hoy".
import 'package:agecare_app/core/speech/speech_service.dart';
import 'package:agecare_app/core/theme/app_theme.dart';
import 'package:agecare_app/features/elder/application/elder_providers.dart';
import 'package:agecare_app/features/elder/domain/models.dart';
import 'package:agecare_app/features/elder/presentation/elder_home_screen.dart';
import 'package:agecare_app/features/elder/presentation/elder_meals_screen.dart';
import 'package:agecare_app/features/nutrition/data/nutrition_repository.dart';
import 'package:agecare_app/features/nutrition/domain/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeSpeech extends Fake implements SpeechService {
  final spoken = <String>[];

  @override
  Future<void> speak(String text, {String voice = 'es-MX-DaliaNeural'}) async =>
      spoken.add(text);
}

/// Solo el desayuno anotado.
class _FakeNutritionRepo extends NutritionRepositoryMock {
  final meals = <MealType, int>{MealType.breakfast: 100};
  final logged = <MealType, int>{};

  @override
  Future<NutritionDay> getDay(String patientId) async => NutritionDay(
        date: DateTime.now(),
        meals: [
          for (final t in MealType.values)
            MealSummary(type: t, percentEaten: meals[t])
        ],
        totalMl: 0,
        fluids: const [],
        settings: const NutritionSettings(),
      );

  @override
  Future<void> logMeal(String patientId, MealType type, int percentEaten,
      {String? note}) async {
    logged[type] = percentEaten;
    meals[type] = percentEaten;
  }
}

void main() {
  Future<(_FakeNutritionRepo, _FakeSpeech)> pump(WidgetTester tester) async {
    tester.view.physicalSize = const Size(430, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final repo = _FakeNutritionRepo();
    final speech = _FakeSpeech();
    await tester.pumpWidget(ProviderScope(
      overrides: [
        elderPatientIdProvider.overrideWithValue('p-elena'),
        speechServiceProvider.overrideWithValue(speech),
        nutritionRepositoryProvider.overrideWithValue(repo),
      ],
      child: MaterialApp(theme: AppTheme.light(), home: const ElderMealsScreen()),
    ));
    await tester.pumpAndSettle();
    return (repo, speech);
  }

  testWidgets('"Ya comí" solo en las comidas que faltan', (tester) async {
    await pump(tester);
    expect(find.byKey(const Key('elder-meal-ate-breakfast')), findsNothing);
    expect(find.text('Ya comiste: todo'), findsOneWidget);
    for (final t in ['lunch', 'snack', 'dinner']) {
      expect(find.byKey(Key('elder-meal-ate-$t')), findsOneWidget);
    }
  });

  testWidgets('al elegir cuánto comió, se anota y desaparece el botón',
      (tester) async {
    final (repo, speech) = await pump(tester);

    await tester.tap(find.byKey(const Key('elder-meal-ate-lunch')));
    await tester.pumpAndSettle();
    expect(find.text('¿Cuánto comiste de el almuerzo?'), findsNothing);
    expect(find.text('¿Cuánto comiste del almuerzo?'), findsOneWidget);

    await tester.tap(find.byKey(const Key('elder-meal-portion-50')));
    await tester.pumpAndSettle();

    expect(repo.logged, {MealType.lunch: 50});
    expect(speech.spoken,
        contains('Listo, quedó anotado. Tu familia ya lo sabe.'));
    expect(find.byKey(const Key('elder-meal-ate-lunch')), findsNothing);
    expect(find.text('Ya comiste: la mitad'), findsOneWidget);
  });

  testWidgets('"Todavía no" no anota nada', (tester) async {
    final (repo, _) = await pump(tester);
    await tester.tap(find.byKey(const Key('elder-meal-ate-dinner')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Todavía no'));
    await tester.pumpAndSettle();
    expect(repo.logged, isEmpty);
    expect(find.byKey(const Key('elder-meal-ate-dinner')), findsOneWidget);
  });

  test('comidas pendientes: las que faltan, con la hora de la agenda', () {
    final today = DateTime(2026, 12, 4);
    final day = NutritionDay(
      date: today,
      meals: const [
        MealSummary(type: MealType.breakfast, percentEaten: 100),
        MealSummary(type: MealType.lunch),
        MealSummary(type: MealType.snack),
        MealSummary(type: MealType.dinner, percentEaten: 50),
      ],
      totalMl: 0,
      fluids: const [],
      settings: const NutritionSettings(),
    );
    final agenda = [
      AgendaTask(id: 'a', title: 'Almuerzo', category: 'meal', date: today, time: '13:00'),
    ];
    expect(elderPendingMealsText(day, agenda), '13:00 · Almuerzo\nOnce');

    final allDone = NutritionDay(
      date: today,
      meals: [
        for (final t in MealType.values) MealSummary(type: t, percentEaten: 100)
      ],
      totalMl: 0,
      fluids: const [],
      settings: const NutritionSettings(),
    );
    expect(elderPendingMealsText(allDone, agenda),
        'Ya anotaste todas tus comidas de hoy');
  });
}
