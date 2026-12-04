// Observaciones con foto: la foto llega como photo_url y la bitácora la
// muestra. La familia ve la bitácora completa pero no registra; la
// cuidadora sí.
import 'package:agecare_app/core/theme/app_theme.dart';
import 'package:agecare_app/features/auth/application/auth_controller.dart';
import 'package:agecare_app/features/auth/domain/models.dart';
import 'package:agecare_app/features/caregiver/data/caregiver_repository.dart';
import 'package:agecare_app/features/caregiver/domain/models.dart';
import 'package:agecare_app/features/caregiver/presentation/caregiver_log_screen.dart';
import 'package:agecare_app/features/patients/data/patients_repository.dart';
import 'package:agecare_app/features/patients/domain/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:intl/date_symbol_data_local.dart';

class _OnePatient extends PatientsRepositoryMock {
  _OnePatient(this.role);

  final RoleType role;

  @override
  Future<List<PatientCard>> listMyPatients() async => [
        PatientCard(
          patientId: 'p-elena',
          fullName: 'Elena Ramírez',
          role: role,
          wellbeingStatus: WellbeingStatus.ok,
        ),
      ];
}

class _Journal extends CaregiverRepositoryMock {
  @override
  Future<List<Observation>> listObservations(String patientId) async => [
        Observation.fromJson({
          'observation_id': 'o-1',
          'text': 'Herida en el codo',
          'photo_url': 'https://example.test/foto.jpg',
          'created_at': '2026-12-01T10:00:00Z',
          'author': {'full_name': 'Rosa Cuidadora'},
        }),
      ];

  @override
  Future<List<HandoverNote>> listHandoverNotes(String patientId) async =>
      const [];
}

void main() {
  setUpAll(() => initializeDateFormatting('es'));

  test('la foto de la observación se lee de photo_url', () {
    final obs = Observation.fromJson({
      'observation_id': 'o-1',
      'text': 'x',
      'photo_url': 'https://example.test/a.jpg',
      'created_at': '2026-12-01T10:00:00Z',
    });
    expect(obs.mediaUrl, 'https://example.test/a.jpg');
  });

  Future<void> pumpLog(WidgetTester tester, RoleType role) async {
    tester.view.physicalSize = const Size(900, 1600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    await tester.pumpWidget(ProviderScope(
      overrides: [
        patientsRepositoryProvider.overrideWithValue(_OnePatient(role)),
        caregiverRepositoryProvider.overrideWithValue(_Journal()),
        sessionUserIdProvider.overrideWithValue('u-test'),
      ],
      child: MaterialApp(
          theme: AppTheme.light(), home: const CaregiverLogScreen()),
    ));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    await tester.pump(const Duration(seconds: 1));
  }

  testWidgets('la familia ve la bitácora con la foto, sin registrar',
      (tester) async {
    await pumpLog(tester, RoleType.family);

    expect(find.text('Herida en el codo'), findsOneWidget);
    expect(find.byKey(const Key('observation-photo')), findsOneWidget);
    expect(find.text('Nueva observación'), findsNothing);
  });

  testWidgets('la cuidadora puede registrar observaciones', (tester) async {
    await pumpLog(tester, RoleType.caregiver);

    expect(find.text('Herida en el codo'), findsOneWidget);
    expect(find.text('Nueva observación'), findsOneWidget);
  });
}
