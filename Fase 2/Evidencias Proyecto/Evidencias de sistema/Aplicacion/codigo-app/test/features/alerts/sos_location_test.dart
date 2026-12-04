// El SOS adjunta la ubicación del teléfono solo cuando lo envía quien está
// con el paciente (adulto mayor o cuidadora); si lo envía un familiar a
// distancia, no manda la suya.
import 'package:agecare_app/core/location/location_service.dart';
import 'package:agecare_app/core/theme/app_theme.dart';
import 'package:agecare_app/features/alerts/data/alerts_repository.dart';
import 'package:agecare_app/features/alerts/presentation/sos_button.dart';
import 'package:agecare_app/features/auth/application/auth_controller.dart';
import 'package:agecare_app/features/auth/domain/models.dart';
import 'package:agecare_app/features/patients/application/patients_providers.dart';
import 'package:agecare_app/features/patients/data/patients_repository.dart';
import 'package:agecare_app/features/patients/domain/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

class _Location extends LocationService {
  _Location(this.position);

  final ({double lat, double lng})? position;
  int calls = 0;

  @override
  Future<({double lat, double lng})?> current(
      {Duration timeout = const Duration(seconds: 8)}) async {
    calls++;
    return position;
  }
}

class _Alerts extends AlertsRepositoryMock {
  double? sentLat;
  double? sentLng;
  int sent = 0;

  @override
  Future<void> sendSos(String patientId,
      {double? lat, double? lng, String? note}) async {
    sent++;
    sentLat = lat;
    sentLng = lng;
  }
}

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

void main() {
  Future<void> sendSos(WidgetTester tester,
      {required RoleType role,
      required _Location location,
      required _Alerts alerts}) async {
    await tester.pumpWidget(ProviderScope(
      overrides: [
        patientsRepositoryProvider.overrideWithValue(_OnePatient(role)),
        sessionUserIdProvider.overrideWithValue('u-test'),
        alertsRepositoryProvider.overrideWithValue(alerts),
        locationServiceProvider.overrideWithValue(location),
      ],
      child: MaterialApp(
        theme: AppTheme.light(),
        // Como en la app, alguien observa el paciente seleccionado.
        home: Scaffold(
          body: Consumer(
            builder: (_, ref, __) =>
                Text(ref.watch(selectedPatientProvider)?.fullName ?? '-'),
          ),
          floatingActionButton: const SosButton(),
        ),
      ),
    ));
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    await tester.pump(const Duration(seconds: 1));

    await tester.tap(find.text('SOS'));
    // Sin pumpAndSettle: la cuenta regresiva del diálogo lo enviaría sola.
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    await tester.tap(find.text('Enviar ahora'));
    await tester.pumpAndSettle();
  }

  test('solo el adulto mayor y la cuidadora comparten ubicación', () {
    expect(sosSharesLocation(RoleType.elder), isTrue);
    expect(sosSharesLocation(RoleType.caregiver), isTrue);
    expect(sosSharesLocation(RoleType.family), isFalse);
    expect(sosSharesLocation(RoleType.doctor), isFalse);
  });

  testWidgets('el SOS del adulto mayor va con su ubicación', (tester) async {
    final location = _Location((lat: -33.4372, lng: -70.6506));
    final alerts = _Alerts();
    await sendSos(tester,
        role: RoleType.elder, location: location, alerts: alerts);

    expect(alerts.sent, 1);
    expect(alerts.sentLat, -33.4372);
    expect(alerts.sentLng, -70.6506);
    expect(find.text('SOS enviado con la ubicación actual.'), findsOneWidget);
  });

  testWidgets('sin GPS el SOS sale igual y avisa que no lleva ubicación',
      (tester) async {
    final alerts = _Alerts();
    await sendSos(tester,
        role: RoleType.caregiver, location: _Location(null), alerts: alerts);

    expect(alerts.sent, 1);
    expect(alerts.sentLat, isNull);
    expect(find.textContaining('sin ubicación'), findsOneWidget);
  });

  testWidgets('el SOS de un familiar a distancia no manda su ubicación',
      (tester) async {
    final location = _Location((lat: -33.0, lng: -71.0));
    final alerts = _Alerts();
    await sendSos(tester,
        role: RoleType.family, location: location, alerts: alerts);

    expect(alerts.sent, 1);
    expect(location.calls, 0, reason: 'ni siquiera consulta el GPS');
    expect(alerts.sentLat, isNull);
    expect(find.text('SOS enviado.'), findsOneWidget);
  });
}
