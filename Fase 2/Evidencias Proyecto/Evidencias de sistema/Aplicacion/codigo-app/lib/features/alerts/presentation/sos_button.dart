import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../core/location/location_service.dart';
import '../../../core/network/api_client.dart';
import '../../../core/theme/app_theme.dart';
import '../../../core/widgets/common.dart';
import '../../auth/domain/models.dart';
import '../../patients/application/patients_providers.dart';
import '../application/alerts_providers.dart';
import '../data/alerts_repository.dart';

/// Botón SOS autocontenido, reutilizable en Inicio y en la vista del adulto
/// mayor. Confirma, intenta obtener ubicación (best-effort) y envía la alerta.
///
/// La ubicación es la del teléfono que envía el SOS, así que solo se adjunta
/// cuando lo envía el adulto mayor o la cuidadora (que están con él). Si lo
/// envía un familiar a distancia, su ubicación confundiría a la red.
class SosButton extends ConsumerStatefulWidget {
  const SosButton({super.key});

  @override
  ConsumerState<SosButton> createState() => _SosButtonState();
}

class _SosButtonState extends ConsumerState<SosButton> {
  bool _sending = false;

  Future<void> _onPressed() async {
    final patient = ref.read(selectedPatientProvider);
    if (patient == null) {
      showAppSnackBar(
        context,
        'Selecciona un paciente antes de enviar un SOS.',
        error: true,
      );
      return;
    }

    final confirmed = await showDialog<bool>(
      context: context,
      builder: (_) => SosCountdownDialog(patientName: patient.fullName),
    );

    if (confirmed != true) return;

    setState(() => _sending = true);
    try {
      final withLocation = sosSharesLocation(patient.role);
      final pos = withLocation
          ? await ref.read(locationServiceProvider).current()
          : null;
      await ref.read(alertsRepositoryProvider).sendSos(
            patient.patientId,
            lat: pos?.lat,
            lng: pos?.lng,
          );
      refreshAlertsFromWidget(ref);
      if (!mounted) return;
      showAppSnackBar(
        context,
        !withLocation
            ? 'SOS enviado.'
            : pos != null
                ? 'SOS enviado con la ubicación actual.'
                : 'SOS enviado (sin ubicación: revisa el GPS y el permiso).',
      );
    } on ApiException catch (e) {
      if (mounted) showAppSnackBar(context, e.message, error: true);
    } catch (_) {
      if (mounted) {
        showAppSnackBar(context, 'No se pudo enviar el SOS.', error: true);
      }
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return FloatingActionButton.extended(
      heroTag: null,
      onPressed: _sending ? null : _onPressed,
      backgroundColor: AppColors.critical,
      foregroundColor: Colors.white,
      icon: _sending
          ? const SizedBox(
              width: 20,
              height: 20,
              child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
            )
          : const Icon(Icons.emergency_rounded),
      label: Text(_sending ? 'Enviando...' : 'SOS'),
    );
  }
}

/// El SOS lleva la ubicación del teléfono solo si quien lo envía está con el
/// paciente: el propio adulto mayor o su cuidadora.
bool sosSharesLocation(RoleType role) =>
    role == RoleType.elder || role == RoleType.caregiver;

/// Confirmación anti-toque accidental (AGE-506): cuenta 3 segundos y envía
/// el SOS sola, salvo que se cancele. "Enviar ahora" lo manda sin esperar,
/// así el SOS nunca necesita más de 2 toques.
///
/// Devuelve true si hay que enviar el SOS y false (o null, si se cierra
/// tocando fuera) si se canceló.
class SosCountdownDialog extends StatefulWidget {
  const SosCountdownDialog({super.key, required this.patientName});

  final String patientName;

  static const seconds = 3;

  @override
  State<SosCountdownDialog> createState() => _SosCountdownDialogState();
}

class _SosCountdownDialogState extends State<SosCountdownDialog> {
  int _remaining = SosCountdownDialog.seconds;
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    _timer = Timer.periodic(const Duration(seconds: 1), (_) {
      if (_remaining <= 1) {
        _close(true);
      } else {
        setState(() => _remaining--);
      }
    });
  }

  void _close(bool send) {
    _timer?.cancel();
    if (mounted) Navigator.of(context).pop(send);
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      icon: const Icon(Icons.sos_rounded, color: AppColors.critical, size: 40),
      title: Text('Enviando SOS en $_remaining...'),
      content: Text(
        'Se notificará de inmediato a la red de cuidado de ${widget.patientName}. '
        'Si fue un toque accidental, presiona Cancelar.',
      ),
      actions: [
        TextButton(
          onPressed: () => _close(false),
          child: const Text('Cancelar'),
        ),
        FilledButton(
          style: FilledButton.styleFrom(backgroundColor: AppColors.critical),
          onPressed: () => _close(true),
          child: const Text('Enviar ahora'),
        ),
      ],
    );
  }
}
