import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/location/location_service.dart';
import '../../core/wearable/health_connect_sync.dart';
import '../../core/wearable/live_sync.dart';
import '../alerts/presentation/sos_button.dart';
import '../auth/application/auth_controller.dart';
import '../auth/domain/models.dart';
import '../caregiver/presentation/caregiver_log_screen.dart';
import '../caregiver/presentation/caregiver_tasks_screen.dart';
import '../caregiver/presentation/caregiver_today_screen.dart';
import '../comms/presentation/comms_screen.dart';
import '../elder/presentation/elder_home_screen.dart';
import '../health/presentation/health_screen.dart';
import '../home/application/home_providers.dart';
import '../home/presentation/screens/home/family_home_screen.dart';
import '../medications/presentation/medications_screen.dart';
import '../patients/application/patients_providers.dart';
import 'more_screen.dart';
import 'patient_selector_bar.dart';

/// Contenedor principal con navegación inferior según el rol del usuario.
/// - familiar/médico: Inicio · Salud · Medicamentos · Comunicación · Más
/// - cuidadora:       Hoy · Tareas · Bitácora · Comunicación · Más
/// - adulto mayor:    experiencia de mosaico a pantalla completa
class MainShell extends ConsumerStatefulWidget {
  const MainShell({super.key});

  @override
  ConsumerState<MainShell> createState() => _MainShellState();
}

class _MainShellState extends ConsumerState<MainShell>
    with WidgetsBindingObserver {
  int _index = 0;

  /// Cada 10 s mientras la app está abierta: envía lo nuevo del reloj y
  /// recarga los signos vitales en pantalla.
  late final LiveSync _live = LiveSync(onTick: _liveTick);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _autoSyncWearable();
      _askLocationPermission();
    });
    _live.start();
  }

  @override
  void dispose() {
    _live.stop();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _autoSyncWearable();
      _live.start();
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      _live.stop(); // en segundo plano no se sincroniza (batería)
    }
  }

  Future<void> _liveTick() async {
    final result = await ref.read(healthConnectSyncProvider).autoSync(
        minInterval: HealthConnectSync.liveInterval,
        window: HealthConnectSync.liveWindow);
    if (!mounted) return;
    // En el teléfono con el reloj solo se recarga si llegó algo; en los demás
    // (familia) se consulta al servidor para ver los datos nuevos.
    if (result != null && result.accepted == 0) return;
    ref.invalidate(latestVitalsProvider);
    ref.invalidate(selectedPatientDetailProvider);
    ref.invalidate(todaySummaryProvider);
  }

  /// El adulto mayor y la cuidadora dan el permiso de ubicación al entrar,
  /// no en medio de una emergencia: así el SOS sale con la ubicación sin
  /// esperar a que respondan el diálogo del sistema.
  Future<void> _askLocationPermission() async {
    final role = ref.read(currentUserProvider)?.primaryRole;
    if (role != RoleType.elder && role != RoleType.caregiver) return;
    await ref.read(locationServiceProvider).ensurePermission();
  }

  /// Al abrir la app o volver a ella, envía las lecturas nuevas del reloj
  /// (Health Connect) y recarga Inicio y Salud si llegó algo.
  Future<void> _autoSyncWearable() async {
    try {
      final result = await ref.read(healthConnectSyncProvider).autoSync();
      if (!mounted || result == null || result.accepted == 0) return;
      ref.invalidate(todaySummaryProvider);
      ref.invalidate(selectedPatientDetailProvider);
      ref.invalidate(latestVitalsProvider);
    } catch (e) {
      debugPrint('Sincronización automática de Health Connect falló: $e');
    }
  }

  @override
  Widget build(BuildContext context) {
    final user = ref.watch(currentUserProvider);
    final role = user?.primaryRole ?? RoleType.family;

    if (role == RoleType.elder) {
      return const ElderHomeScreen();
    }

    final isCaregiver = role == RoleType.caregiver;
    final tabs = isCaregiver ? _caregiverTabs : _familyTabs;
    final safeIndex = _index.clamp(0, tabs.length - 1);
    final hasPatient = ref.watch(selectedPatientProvider) != null;

    return Scaffold(
      // AGE-506: la cuidadora tiene el SOS en todas sus pestañas. Va a la
      // izquierda para no tapar los botones propios de cada pantalla
      // (p. ej. "Nueva tarea").
      floatingActionButton:
          isCaregiver && hasPatient ? const SosButton() : null,
      floatingActionButtonLocation: FloatingActionButtonLocation.startFloat,
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            // Inicio de familia y médico: primero el saludo, luego la barra
            // del paciente.
            if (!isCaregiver && safeIndex == 0)
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: HomeGreeting(
                      name: user?.fullName,
                      roleLabel: role.label.toLowerCase()),
                ),
              ),
            // Hoy de la cuidadora: también el saludo arriba de la barra.
            if (isCaregiver && safeIndex == 0) const CaregiverGreetingBar(),
            const PatientSelectorBar(),
            Expanded(
              child: IndexedStack(
                index: safeIndex,
                children: [for (final t in tabs) t.screen],
              ),
            ),
          ],
        ),
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: safeIndex,
        onDestinationSelected: (i) => setState(() => _index = i),
        destinations: [
          for (final t in tabs)
            NavigationDestination(
              icon: Icon(t.icon),
              selectedIcon: Icon(t.selectedIcon),
              label: t.label,
            ),
        ],
      ),
    );
  }

  static const _familyTabs = <_Tab>[
    _Tab('Inicio', Icons.home_outlined, Icons.home_rounded, FamilyHomeScreen()),
    _Tab('Salud', Icons.favorite_outline, Icons.favorite_rounded,
        HealthScreen()),
    _Tab('Medicinas', Icons.medication_outlined, Icons.medication_rounded,
        MedicationsScreen()),
    _Tab('Chat', Icons.forum_outlined, Icons.forum_rounded, CommsScreen()),
    _Tab('Más', Icons.menu_rounded, Icons.menu_rounded, MoreScreen()),
  ];

  static const _caregiverTabs = <_Tab>[
    _Tab('Hoy', Icons.today_outlined, Icons.today_rounded,
        CaregiverTodayScreen()),
    _Tab('Tareas', Icons.checklist_outlined, Icons.checklist_rounded,
        CaregiverTasksScreen()),
    _Tab('Bitácora', Icons.edit_note_outlined, Icons.edit_note_rounded,
        CaregiverLogScreen()),
    _Tab('Chat', Icons.forum_outlined, Icons.forum_rounded, CommsScreen()),
    _Tab('Más', Icons.menu_rounded, Icons.menu_rounded, MoreScreen()),
  ];
}

class _Tab {
  const _Tab(this.label, this.icon, this.selectedIcon, this.screen);
  final String label;
  final IconData icon;
  final IconData selectedIcon;
  final Widget screen;
}
