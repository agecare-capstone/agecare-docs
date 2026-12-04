import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../core/network/api_client.dart';
import '../../../core/speech/voice_guide.dart';
import '../../../core/theme/app_theme.dart';
import '../../../core/widgets/common.dart';
import '../../../core/widgets/medical_disclaimer.dart';
import '../../medications/data/medications_repository.dart';
import '../../medications/domain/models.dart';
import '../application/elder_providers.dart';

/// "Mis remedios" del adulto mayor: lo que tiene que tomar hoy y el resto de
/// la semana, con hora, nombre, cantidad y fecha. No agrega ni cambia remedios
/// (los indica el médico y los cargan la familia o la cuidadora), pero sí marca
/// "Ya me lo tomé" en las tomas que ya le tocan; la familia recibe el aviso.
class ElderMedicinesScreen extends ConsumerWidget {
  const ElderMedicinesScreen({super.key});

  static const weekDays = 7;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final week = ref.watch(elderDosesProvider(weekDays));
    final speech = ref.read(voiceGuideProvider);

    return Scaffold(
      appBar: AppBar(
        toolbarHeight: 72,
        title: const Text('Mis remedios',
            style: TextStyle(fontSize: 28, fontWeight: FontWeight.w800)),
      ),
      body: week.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (_, __) => _Message(
          text: 'No pudimos cargar tus remedios.',
          action: 'Intentar de nuevo',
          onAction: () => ref.invalidate(elderDosesProvider(weekDays)),
        ),
        data: (doses) {
          final byDay = _groupByDay(doses);
          final today = _dayOnly(DateTime.now());
          return RefreshIndicator(
            onRefresh: () async => ref.invalidate(elderDosesProvider(weekDays)),
            child: ListView(
              padding: const EdgeInsets.fromLTRB(20, 8, 20, 32),
              children: [
                const Text(
                  'Si algo no coincide con lo que te indicó tu médico, avísale '
                  'a tu familia o a tu cuidadora.',
                  style:
                      TextStyle(fontSize: 20, color: AppColors.textSecondary),
                ),
                const SizedBox(height: 16),
                if (doses.isEmpty)
                  const _Message(
                      text: 'No tienes remedios programados esta semana.')
                else
                  for (final entry in byDay.entries) ...[
                    _DayHeader(day: entry.key, isToday: entry.key == today),
                    for (final d in entry.value)
                      _DoseRow(dose: d, speech: speech),
                    const SizedBox(height: 12),
                  ],
                const SizedBox(height: 8),
                const MedicalDisclaimer(forElder: true),
              ],
            ),
          );
        },
      ),
    );
  }

  static DateTime _dayOnly(DateTime d) => DateTime(d.year, d.month, d.day);

  static Map<DateTime, List<Dose>> _groupByDay(List<Dose> doses) {
    final sorted = [...doses]
      ..sort((a, b) => a.scheduledAt.compareTo(b.scheduledAt));
    final map = <DateTime, List<Dose>>{};
    for (final d in sorted) {
      map.putIfAbsent(_dayOnly(d.scheduledAt), () => []).add(d);
    }
    return map;
  }
}

/// Fecha en palabras: "Hoy", "Mañana" o "Jueves 12 de noviembre".
String elderDayLabel(DateTime day) {
  final now = DateTime.now();
  final today = DateTime(now.year, now.month, now.day);
  final diff = DateTime(day.year, day.month, day.day).difference(today).inDays;
  if (diff == 0) return 'Hoy';
  if (diff == 1) return 'Mañana';
  const days = [
    'Lunes',
    'Martes',
    'Miércoles',
    'Jueves',
    'Viernes',
    'Sábado',
    'Domingo'
  ];
  const months = [
    'enero',
    'febrero',
    'marzo',
    'abril',
    'mayo',
    'junio',
    'julio',
    'agosto',
    'septiembre',
    'octubre',
    'noviembre',
    'diciembre'
  ];
  return '${days[day.weekday - 1]} ${day.day} de ${months[day.month - 1]}';
}

/// Cantidad legible: "50 mg", "850 mg"...
String doseAmount(Dose d) {
  final amount = (d.dose ?? '').trim();
  final unit = (d.unit ?? '').trim();
  if (amount.isEmpty) return unit;
  if (unit.isEmpty || amount.toLowerCase().contains(unit.toLowerCase())) {
    return amount;
  }
  return '$amount $unit';
}

class _DayHeader extends StatelessWidget {
  const _DayHeader({required this.day, required this.isToday});

  final DateTime day;
  final bool isToday;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(bottom: 8, top: 4),
        child: Text(
          elderDayLabel(day),
          style: TextStyle(
            fontSize: 26,
            fontWeight: FontWeight.w800,
            color: isToday ? AppColors.primaryDark : AppColors.textPrimary,
          ),
        ),
      );
}

/// El adulto mayor puede marcar una toma desde este rato antes de su hora
/// (igual que el servidor); antes no aparece el botón.
const elderEarlyMargin = Duration(minutes: 60);

/// Si el adulto mayor puede marcar esta toma como tomada ahora:
/// - pendiente y desde [elderEarlyMargin] antes de su hora;
/// - o de hoy, ya pasada, que el servidor dejó "No tomada" porque nadie la
///   confirmó a tiempo (sin registro de nadie): aún puede avisar que se la
///   tomó más tarde. Si la cuidadora la marcó omitida, no.
bool elderCanMarkTaken(Dose dose, {DateTime? now}) {
  final n = now ?? DateTime.now();
  if (dose.status == DoseStatus.pending) {
    return dose.scheduledAt.isBefore(n.add(elderEarlyMargin));
  }
  return dose.status == DoseStatus.missed &&
      dose.loggedAt == null &&
      dose.scheduledAt.isBefore(n) &&
      _sameDay(dose.scheduledAt, n);
}

/// Hora desde la que podrá marcar una toma de hoy que todavía no le toca
/// ("Podrás marcarlo desde las 19:00"); null si no corresponde.
String? elderTakeFromLabel(Dose dose, {DateTime? now}) {
  final n = now ?? DateTime.now();
  if (dose.status != DoseStatus.pending ||
      !_sameDay(dose.scheduledAt, n) ||
      elderCanMarkTaken(dose, now: n)) {
    return null;
  }
  final from = dose.scheduledAt.subtract(elderEarlyMargin);
  return '${from.hour.toString().padLeft(2, '0')}:'
      '${from.minute.toString().padLeft(2, '0')}';
}

bool _sameDay(DateTime a, DateTime b) =>
    a.year == b.year && a.month == b.month && a.day == b.day;

class _DoseRow extends ConsumerStatefulWidget {
  const _DoseRow({required this.dose, required this.speech});

  final Dose dose;
  final VoiceGuide speech;

  @override
  ConsumerState<_DoseRow> createState() => _DoseRowState();
}

class _DoseRowState extends ConsumerState<_DoseRow> {
  bool _busy = false;

  Future<void> _markTaken() async {
    final dose = widget.dose;
    final amount = doseAmount(dose);
    final what = '${dose.medicationName}${amount.isEmpty ? '' : ' $amount'}';
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('¿Ya te lo tomaste?',
            style: TextStyle(fontSize: 26, fontWeight: FontWeight.w800)),
        content: Text('$what de las ${dose.timeLabel}.',
            style: const TextStyle(fontSize: 22)),
        actionsAlignment: MainAxisAlignment.spaceBetween,
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: const Text('Todavía no', style: TextStyle(fontSize: 20)),
          ),
          FilledButton(
            key: const Key('elder-take-confirm'),
            onPressed: () => Navigator.of(ctx).pop(true),
            child: const Text('Sí, ya me lo tomé',
                style: TextStyle(fontSize: 20)),
          ),
        ],
      ),
    );
    if (ok != true || !mounted) return;

    setState(() => _busy = true);
    try {
      await ref
          .read(medicationsRepositoryProvider)
          .logDose(dose.id, DoseStatus.taken);
      ref.invalidate(elderDosesProvider);
      const message = 'Listo, quedó anotado. Tu familia ya lo sabe.';
      widget.speech.speak(message);
      if (mounted) showAppSnackBar(context, message);
    } on ApiException catch (e) {
      if (mounted) showAppSnackBar(context, e.message, error: true);
    } catch (_) {
      if (mounted) {
        showAppSnackBar(context, 'No pudimos anotarlo. Intenta de nuevo.',
            error: true);
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final dose = widget.dose;
    final taken = dose.status == DoseStatus.taken;
    final takeFrom = elderTakeFromLabel(dose);
    final amount = doseAmount(dose);
    final spoken = 'A las ${dose.timeLabel}, ${dose.medicationName}'
        '${amount.isEmpty ? '' : ', $amount'}. ${taken ? 'Ya la tomaste' : dose.status.label}.';
    return Card(
      key: Key('elder-dose-${dose.id}'),
      margin: const EdgeInsets.only(bottom: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Semantics(
            button: true,
            label: spoken,
            excludeSemantics: true,
            child: InkWell(
              borderRadius: BorderRadius.circular(16),
              onTap: () => widget.speech.speak(spoken),
              child: Padding(
                padding:
                    const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                child: Row(
                  children: [
                    Text(
                      dose.timeLabel,
                      style: const TextStyle(
                          fontSize: 28,
                          fontWeight: FontWeight.w800,
                          color: AppColors.textPrimary),
                    ),
                    const SizedBox(width: 16),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(dose.medicationName,
                              style: const TextStyle(
                                  fontSize: 24,
                                  fontWeight: FontWeight.w700,
                                  color: AppColors.textPrimary)),
                          if (amount.isNotEmpty)
                            Text(amount,
                                style: const TextStyle(
                                    fontSize: 20,
                                    color: AppColors.textSecondary)),
                        ],
                      ),
                    ),
                    Icon(
                      taken
                          ? Icons.check_circle_rounded
                          : Icons.schedule_rounded,
                      size: 32,
                      color:
                          taken ? AppColors.statusOk : AppColors.textSecondary,
                    ),
                  ],
                ),
              ),
            ),
          ),
          if (elderCanMarkTaken(dose))
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
              child: FilledButton.icon(
                key: Key('elder-take-${dose.id}'),
                style: FilledButton.styleFrom(
                  backgroundColor: AppColors.statusOk,
                  minimumSize: const Size.fromHeight(56),
                ),
                onPressed: _busy ? null : _markTaken,
                icon: _busy
                    ? const SizedBox(
                        width: 22,
                        height: 22,
                        child: CircularProgressIndicator(
                            strokeWidth: 2.5, color: Colors.white),
                      )
                    : const Icon(Icons.check_rounded, size: 28),
                label: const Text('Ya me lo tomé',
                    style:
                        TextStyle(fontSize: 22, fontWeight: FontWeight.w700)),
              ),
            )
          else if (takeFrom != null)
            Padding(
              key: Key('elder-take-later-${dose.id}'),
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
              child: Text(
                'Podrás marcarlo desde las $takeFrom.',
                style: const TextStyle(
                    fontSize: 18, color: AppColors.textSecondary),
              ),
            ),
        ],
      ),
    );
  }
}

class _Message extends StatelessWidget {
  const _Message({required this.text, this.action, this.onAction});

  final String text;
  final String? action;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Text(text,
                textAlign: TextAlign.center,
                style: const TextStyle(fontSize: 22)),
            if (action != null) ...[
              const SizedBox(height: 16),
              FilledButton(
                  onPressed: onAction,
                  child: Text(action!, style: const TextStyle(fontSize: 20))),
            ],
          ],
        ),
      );
}
