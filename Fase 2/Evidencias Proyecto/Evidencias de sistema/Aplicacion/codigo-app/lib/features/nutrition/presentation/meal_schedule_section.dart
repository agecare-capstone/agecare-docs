import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../core/theme/app_theme.dart';
import '../../../core/widgets/common.dart';
import '../data/nutrition_repository.dart';
import '../domain/models.dart';

/// Horario de comidas del adulto mayor (se repite todos los días).
final mealScheduleProvider = FutureProvider.autoDispose
    .family<List<MealScheduleItem>, String>((ref, patientId) {
  return ref.watch(nutritionRepositoryProvider).mealSchedule(patientId);
});

/// "Horario de comidas": la familia y la cuidadora agregan las comidas del día
/// con su hora; 5 minutos antes, el adulto mayor recibe el aviso en su teléfono.
class MealScheduleSection extends ConsumerWidget {
  const MealScheduleSection(
      {super.key, required this.patientId, required this.canEdit});

  final String patientId;
  final bool canEdit;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final schedule = ref.watch(mealScheduleProvider(patientId));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text('Horario de comidas',
            style: Theme.of(context).textTheme.titleMedium),
        const SizedBox(height: 4),
        const Text(
          'Se repite todos los días. 5 minutos antes le avisamos al adulto '
          'mayor para que coma y luego confirme.',
          style: TextStyle(color: AppColors.textSecondary),
        ),
        const SizedBox(height: 8),
        schedule.when(
          loading: () => const Padding(
            padding: EdgeInsets.all(12),
            child: Center(child: CircularProgressIndicator()),
          ),
          error: (_, __) => const Text('No se pudo cargar el horario.',
              style: TextStyle(color: AppColors.textSecondary)),
          data: (items) => AppCard(
            key: const Key('meal-schedule'),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (items.isEmpty)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: 4),
                    child: Text('Aún no hay comidas con horario.',
                        style: TextStyle(color: AppColors.textSecondary)),
                  ),
                for (final item in items)
                  Row(
                    key: Key('meal-schedule-${item.id}'),
                    children: [
                      const Icon(Icons.schedule_rounded,
                          size: 20, color: AppColors.primary),
                      const SizedBox(width: 8),
                      Text(item.time ?? '--:--',
                          style: const TextStyle(fontWeight: FontWeight.w700)),
                      const SizedBox(width: 12),
                      Expanded(child: Text(item.title)),
                      if (canEdit)
                        IconButton(
                          key: Key('meal-schedule-remove-${item.id}'),
                          tooltip: 'Quitar del horario',
                          icon: const Icon(Icons.delete_outline_rounded),
                          onPressed: () => _remove(context, ref, item),
                        ),
                    ],
                  ),
                if (canEdit) ...[
                  const SizedBox(height: 8),
                  OutlinedButton.icon(
                    key: const Key('meal-schedule-add'),
                    onPressed: () => _add(context, ref),
                    icon: const Icon(Icons.add_rounded),
                    label: const Text('Agregar comida'),
                  ),
                ],
              ],
            ),
          ),
        ),
      ],
    );
  }

  Future<void> _add(BuildContext context, WidgetRef ref) async {
    final picked = await showDialog<(MealType, TimeOfDay)>(
      context: context,
      builder: (_) => const _AddMealDialog(),
    );
    if (picked == null) return;
    final (type, time) = picked;
    try {
      await ref
          .read(nutritionRepositoryProvider)
          .addMealToSchedule(patientId, type, time.hour, time.minute);
      ref.invalidate(mealScheduleProvider(patientId));
      if (context.mounted) {
        showAppSnackBar(context,
            '${type.label} a las ${_hhmm(time)} agregado al horario.');
      }
    } catch (_) {
      if (context.mounted) {
        showAppSnackBar(context, 'No se pudo agregar la comida.', error: true);
      }
    }
  }

  Future<void> _remove(
      BuildContext context, WidgetRef ref, MealScheduleItem item) async {
    try {
      await ref.read(nutritionRepositoryProvider).removeMealFromSchedule(item.id);
      ref.invalidate(mealScheduleProvider(patientId));
      if (context.mounted) {
        showAppSnackBar(context, '${item.title} quitado del horario.');
      }
    } catch (_) {
      if (context.mounted) {
        showAppSnackBar(context, 'No se pudo quitar la comida.', error: true);
      }
    }
  }
}

String _hhmm(TimeOfDay t) =>
    '${t.hour.toString().padLeft(2, '0')}:${t.minute.toString().padLeft(2, '0')}';

/// Hora sugerida para cada comida.
const _defaultTimes = {
  MealType.breakfast: TimeOfDay(hour: 8, minute: 30),
  MealType.lunch: TimeOfDay(hour: 13, minute: 0),
  MealType.snack: TimeOfDay(hour: 18, minute: 0),
  MealType.dinner: TimeOfDay(hour: 20, minute: 30),
};

class _AddMealDialog extends StatefulWidget {
  const _AddMealDialog();

  @override
  State<_AddMealDialog> createState() => _AddMealDialogState();
}

class _AddMealDialogState extends State<_AddMealDialog> {
  MealType _type = MealType.lunch;
  TimeOfDay _time = _defaultTimes[MealType.lunch]!;

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Agregar comida'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              for (final t in MealType.values)
                ChoiceChip(
                  key: Key('meal-type-${t.apiValue}'),
                  label: Text(t.label),
                  selected: _type == t,
                  onSelected: (_) => setState(() {
                    _type = t;
                    _time = _defaultTimes[t]!;
                  }),
                ),
            ],
          ),
          const SizedBox(height: 16),
          OutlinedButton.icon(
            key: const Key('meal-time'),
            icon: const Icon(Icons.schedule_rounded),
            label: Text('Hora: ${_hhmm(_time)}'),
            onPressed: () async {
              final picked =
                  await showTimePicker(context: context, initialTime: _time);
              if (picked != null) setState(() => _time = picked);
            },
          ),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('Cancelar'),
        ),
        FilledButton(
          key: const Key('meal-schedule-save'),
          onPressed: () => Navigator.of(context).pop((_type, _time)),
          child: const Text('Agregar'),
        ),
      ],
    );
  }
}
