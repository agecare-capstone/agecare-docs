// El adulto mayor marca "Ya me lo tomé" en las tomas que ya le tocan; la
// familia recibe el aviso desde el servidor.
import 'package:agecare_app/core/speech/speech_service.dart';
import 'package:agecare_app/core/theme/app_theme.dart';
import 'package:agecare_app/features/elder/application/elder_providers.dart';
import 'package:agecare_app/features/elder/presentation/elder_medicines_screen.dart';
import 'package:agecare_app/features/medications/data/medications_repository.dart';
import 'package:agecare_app/features/medications/domain/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeSpeech extends Fake implements SpeechService {
  final spoken = <String>[];

  @override
  Future<void> speak(String text, {String voice = 'es-MX-DaliaNeural'}) async =>
      spoken.add(text);
}

/// Tres tomas: una que ya toca, una ya tomada y una de mañana.
class _FakeMedsRepo extends MedicationsRepositoryMock {
  _FakeMedsRepo() {
    final now = DateTime.now();
    doses = [
      Dose(
          id: 'due',
          medicationId: 'm1',
          medicationName: 'Losartán',
          dose: '50 mg',
          scheduledAt: now.subtract(const Duration(minutes: 10))),
      Dose(
          id: 'done',
          medicationId: 'm2',
          medicationName: 'Metformina',
          dose: '850 mg',
          scheduledAt: now.subtract(const Duration(hours: 2)),
          status: DoseStatus.taken),
      Dose(
          id: 'tomorrow',
          medicationId: 'm1',
          medicationName: 'Losartán',
          dose: '50 mg',
          scheduledAt: now.add(const Duration(days: 1))),
    ];
  }

  late List<Dose> doses;
  final logged = <String, DoseStatus>{};

  @override
  Future<List<Dose>> listDoses(String patientId,
          {DateTime? date, int days = 1}) async =>
      List.of(doses);

  @override
  Future<Dose> logDose(String doseId, DoseStatus status, {String? note}) async {
    logged[doseId] = status;
    final i = doses.indexWhere((d) => d.id == doseId);
    doses[i] = doses[i].copyWith(status: status, loggedAt: DateTime.now());
    return doses[i];
  }
}

void main() {
  Future<(_FakeMedsRepo, _FakeSpeech)> pump(WidgetTester tester) async {
    tester.view.physicalSize = const Size(430, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final repo = _FakeMedsRepo();
    final speech = _FakeSpeech();
    await tester.pumpWidget(ProviderScope(
      overrides: [
        elderPatientIdProvider.overrideWithValue('p-elena'),
        speechServiceProvider.overrideWithValue(speech),
        medicationsRepositoryProvider.overrideWithValue(repo),
      ],
      child: MaterialApp(
          theme: AppTheme.light(), home: const ElderMedicinesScreen()),
    ));
    await tester.pumpAndSettle();
    return (repo, speech);
  }

  testWidgets('solo la toma que ya toca muestra "Ya me lo tomé"',
      (tester) async {
    await pump(tester);
    expect(find.byKey(const Key('elder-take-due')), findsOneWidget);
    expect(find.byKey(const Key('elder-take-done')), findsNothing);
    expect(find.byKey(const Key('elder-take-tomorrow')), findsNothing);
  });

  testWidgets('al confirmar, se registra como tomada y desaparece el botón',
      (tester) async {
    final (repo, speech) = await pump(tester);

    await tester.tap(find.byKey(const Key('elder-take-due')));
    await tester.pumpAndSettle();
    expect(find.text('¿Ya te lo tomaste?'), findsOneWidget);
    expect(find.text('Losartán 50 mg de las ${repo.doses.first.timeLabel}.'),
        findsOneWidget);

    await tester.tap(find.byKey(const Key('elder-take-confirm')));
    await tester.pumpAndSettle();

    expect(repo.logged, {'due': DoseStatus.taken});
    expect(speech.spoken, contains('Listo, quedó anotado. Tu familia ya lo sabe.'));
    expect(find.byKey(const Key('elder-take-due')), findsNothing);
  });

  testWidgets('"Todavía no" no registra nada', (tester) async {
    final (repo, _) = await pump(tester);
    await tester.tap(find.byKey(const Key('elder-take-due')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Todavía no'));
    await tester.pumpAndSettle();
    expect(repo.logged, isEmpty);
    expect(find.byKey(const Key('elder-take-due')), findsOneWidget);
  });

  test('elderCanMarkTaken: desde 60 min antes y solo si está pendiente', () {
    final now = DateTime(2026, 12, 3, 8);
    Dose at(DateTime t, [DoseStatus s = DoseStatus.pending]) => Dose(
        id: 'x', medicationId: 'm', medicationName: 'X', scheduledAt: t, status: s);
    expect(elderCanMarkTaken(at(DateTime(2026, 12, 3, 8, 50)), now: now), isTrue);
    expect(elderCanMarkTaken(at(DateTime(2026, 12, 3, 9, 30)), now: now), isFalse);
    expect(elderCanMarkTaken(at(DateTime(2026, 12, 3, 7), DoseStatus.taken), now: now),
        isFalse);
  });

  test('pasada la hora, puede avisar que se la tomó más tarde (solo hoy)', () {
    final now = DateTime(2026, 12, 3, 15);
    Dose at(DateTime t, DoseStatus s, {DateTime? loggedAt}) => Dose(
        id: 'x',
        medicationId: 'm',
        medicationName: 'X',
        scheduledAt: t,
        status: s,
        loggedAt: loggedAt);
    // El servidor la dejó "No tomada" porque nadie la confirmó: sí.
    expect(elderCanMarkTaken(at(DateTime(2026, 12, 3, 8), DoseStatus.missed), now: now),
        isTrue);
    // La cuidadora la marcó omitida (tiene registro): no.
    expect(
        elderCanMarkTaken(
            at(DateTime(2026, 12, 3, 8), DoseStatus.missed,
                loggedAt: DateTime(2026, 12, 3, 9)),
            now: now),
        isFalse);
    // De ayer: no.
    expect(elderCanMarkTaken(at(DateTime(2026, 12, 2, 20), DoseStatus.missed), now: now),
        isFalse);
  });

  test('una toma de hoy que aún no toca dice desde qué hora se marca', () {
    final now = DateTime(2026, 12, 3, 15);
    Dose at(DateTime t) =>
        Dose(id: 'x', medicationId: 'm', medicationName: 'X', scheduledAt: t);
    expect(elderTakeFromLabel(at(DateTime(2026, 12, 3, 20)), now: now), '19:00');
    expect(elderTakeFromLabel(at(DateTime(2026, 12, 3, 15, 30)), now: now), isNull);
    expect(elderTakeFromLabel(at(DateTime(2026, 12, 4, 8)), now: now), isNull);
  });

  testWidgets('una toma vencida sin confirmar muestra "Ya me lo tomé"',
      (tester) async {
    final repo = _FakeMedsRepo();
    final now = DateTime.now();
    // Si la prueba corre recién pasada la medianoche, "hace 90 min" es de ayer.
    final lateAt = now.subtract(const Duration(minutes: 90));
    repo.doses.add(Dose(
        id: 'late',
        medicationId: 'm3',
        medicationName: 'Atorvastatina',
        dose: '20 mg',
        scheduledAt: lateAt,
        status: DoseStatus.missed));
    tester.view.physicalSize = const Size(430, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(ProviderScope(
      overrides: [
        elderPatientIdProvider.overrideWithValue('p-elena'),
        speechServiceProvider.overrideWithValue(_FakeSpeech()),
        medicationsRepositoryProvider.overrideWithValue(repo),
      ],
      child: MaterialApp(
          theme: AppTheme.light(), home: const ElderMedicinesScreen()),
    ));
    await tester.pumpAndSettle();
    final sameDay = lateAt.day == now.day;
    expect(find.byKey(const Key('elder-take-late')),
        sameDay ? findsOneWidget : findsNothing);
  });
}
