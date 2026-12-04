// Un familiar puede cuidar a varias personas: agrega otro paciente desde
// Inicio, el nuevo queda seleccionado (las invitaciones van a él) y "Invitar"
// no ofrece "Adulto mayor" si ese paciente ya tiene su cuenta vinculada.
import 'package:agecare_app/core/theme/app_theme.dart';
import 'package:agecare_app/features/auth/application/auth_controller.dart';
import 'package:agecare_app/features/auth/domain/models.dart';
import 'package:agecare_app/features/caregiver/presentation/caregiver_today_screen.dart';
import 'package:agecare_app/features/home/data/dashboard_repository.dart';
import 'package:agecare_app/features/home/presentation/screens/home/family_home_screen.dart';
import 'package:agecare_app/features/patients/application/patients_providers.dart';
import 'package:agecare_app/features/patients/data/patients_repository.dart';
import 'package:agecare_app/features/patients/domain/models.dart';
import 'package:agecare_app/features/patients/presentation/create_patient_screen.dart';
import 'package:agecare_app/features/patients/presentation/invite_member_screen.dart';
import 'package:agecare_app/features/shell/patient_selector_bar.dart';
import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:intl/date_symbol_data_local.dart';

const _familiar =
    User(userId: 'u-felipe', fullName: 'Felipe Varas', email: 'felipe@x.cl');

class _Auth extends AuthController {
  @override
  AuthState build() => const Authenticated(_familiar);

  @override
  Future<void> refreshProfile() async {}
}

/// Repositorio demo con Elena y José; [withElder] simula que el paciente ya
/// tiene su cuenta de adulto mayor aceptada.
class _Patients extends PatientsRepositoryMock {
  _Patients({this.withElder = false});

  final bool withElder;

  @override
  Future<List<CircleMember>> listCircleMembers(String patientId) async => [
        if (withElder)
          CircleMember(
            memberId: 'm-elena',
            fullName: 'Elena Ramírez',
            email: 'elena@agecare.app',
            role: RoleType.elder,
            status: InvitationState.accepted,
            joinedAt: DateTime(2026, 1, 1),
          ),
      ];
}

void main() {
  setUpAll(() => initializeDateFormatting('es'));

  // Pumps explícitos: la lista demo tarda y la auto-selección del paciente
  // llega en cascada (igual que en patient_selector_bar_test).
  Future<void> settle(WidgetTester tester) async {
    await tester.pump();
    await tester.pump(const Duration(seconds: 1));
    await tester.pump(const Duration(seconds: 1));
    await tester.pumpAndSettle();
  }

  void bigView(WidgetTester tester) {
    tester.view.physicalSize = const Size(900, 1600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
  }

  testWidgets(
      'el familiar agrega otro paciente desde Inicio y queda seleccionado',
      (tester) async {
    bigView(tester);
    final router = GoRouter(initialLocation: '/home', routes: [
      GoRoute(path: '/home', builder: (_, __) => const FamilyHomeScreen()),
      GoRoute(
          path: '/patients/create',
          builder: (_, __) => const CreatePatientScreen()),
    ]);
    final container = ProviderContainer(overrides: [
      authControllerProvider.overrideWith(_Auth.new),
      patientsRepositoryProvider.overrideWithValue(_Patients()),
      dashboardRepositoryProvider.overrideWithValue(DashboardRepositoryMock()),
    ]);
    addTearDown(container.dispose);
    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: MaterialApp.router(
        theme: AppTheme.light(),
        routerConfig: router,
        localizationsDelegates: const [
          GlobalMaterialLocalizations.delegate,
          GlobalWidgetsLocalizations.delegate,
          GlobalCupertinoLocalizations.delegate,
        ],
        supportedLocales: const [Locale('es'), Locale('en')],
      ),
    ));
    await tester.pumpAndSettle();
    expect(container.read(selectedPatientProvider)?.fullName, 'Elena Ramírez');

    await tester.tap(find.byKey(const Key('add-patient')));
    await tester.pumpAndSettle();
    expect(find.byType(CreatePatientScreen), findsOneWidget);

    await tester.enterText(find.byType(TextFormField).first, 'Rosa Soto');
    await tester.tap(find.text('Fecha de nacimiento'));
    await tester.pumpAndSettle();
    // Confirma la fecha propuesta (último botón del calendario).
    await tester.tap(find
        .descendant(
            of: find.byType(DatePickerDialog),
            matching: find.byType(TextButton))
        .last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Crear perfil'));
    await tester.pumpAndSettle();

    expect(find.byType(FamilyHomeScreen), findsOneWidget);
    final patients = container.read(myPatientsProvider).requireValue;
    expect(patients.map((p) => p.fullName),
        containsAll(['Elena Ramírez', 'José Ramírez', 'Rosa Soto']));
    expect(container.read(selectedPatientProvider)?.fullName, 'Rosa Soto',
        reason: 'las invitaciones deben ir al paciente recién creado');
  });

  Future<void> pumpInvite(WidgetTester tester, PatientsRepository repo) async {
    bigView(tester);
    await tester.pumpWidget(ProviderScope(
      overrides: [
        patientsRepositoryProvider.overrideWithValue(repo),
        sessionUserIdProvider.overrideWithValue('u-felipe'),
      ],
      child: MaterialApp(
          theme: AppTheme.light(), home: const InviteMemberScreen()),
    ));
    await settle(tester);
  }

  testWidgets(
      'si el paciente ya tiene adulto mayor, Invitar no lo ofrece y lo explica',
      (tester) async {
    await pumpInvite(tester, _Patients(withElder: true));

    expect(find.byKey(const Key('elder-already-linked')), findsOneWidget);
    // Tocar "Adulto mayor" no hace nada: el código sale para cuidadora.
    await tester.tap(find.text('Adulto mayor'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Generar código'));
    await tester.pumpAndSettle();
    expect(find.text('Código para cuidadora'), findsOneWidget);
  });

  testWidgets('sin adulto mayor vinculado, se puede invitar uno',
      (tester) async {
    await pumpInvite(tester, _Patients());

    expect(find.byKey(const Key('elder-already-linked')), findsNothing);
    await tester.tap(find.text('Adulto mayor'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Generar código'));
    await tester.pumpAndSettle();
    expect(find.text('Código para adulto mayor'), findsOneWidget);
  });

  testWidgets('el saludo muestra el rol y la barra dice "(adulto mayor)"',
      (tester) async {
    await tester.pumpWidget(ProviderScope(
      overrides: [
        patientsRepositoryProvider.overrideWithValue(_Patients()),
        sessionUserIdProvider.overrideWithValue('u-felipe'),
      ],
      child: MaterialApp(
        theme: AppTheme.light(),
        home: const Scaffold(
          body: Column(children: [
            HomeGreeting(name: 'Felipe Varas', roleLabel: 'familiar'),
            PatientSelectorBar(),
          ]),
        ),
      ),
    ));
    await settle(tester);

    expect(find.textContaining('Felipe (familiar)'), findsOneWidget);
    expect(find.text('Elena Ramírez'), findsOneWidget);
    expect(find.text('(adulto mayor)'), findsOneWidget);
  });

  testWidgets('el saludo de la cuidadora dice "(Cuidador)"', (tester) async {
    await tester.pumpWidget(ProviderScope(
      overrides: [authControllerProvider.overrideWith(_Auth.new)],
      child: MaterialApp(
        theme: AppTheme.light(),
        home: const Scaffold(body: CaregiverGreetingBar()),
      ),
    ));
    await tester.pump();

    expect(find.text('Hola, Felipe (Cuidador)'), findsOneWidget);
  });
}
