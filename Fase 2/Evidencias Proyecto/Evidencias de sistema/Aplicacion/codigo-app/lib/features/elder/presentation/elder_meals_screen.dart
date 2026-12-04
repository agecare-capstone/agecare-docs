import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../core/network/api_client.dart';
import '../../../core/speech/voice_guide.dart';
import '../../../core/theme/app_theme.dart';
import '../../../core/widgets/common.dart';
import '../../nutrition/data/nutrition_repository.dart';
import '../../nutrition/domain/models.dart';
import '../../nutrition/presentation/nutrition_screen.dart';
import '../application/elder_providers.dart';

/// Cuánto comió, en palabras simples, para el adulto mayor.
const elderPortions = <int, String>{100: 'Todo', 50: 'La mitad', 25: 'Poco'};

/// "del desayuno", "del almuerzo", "de la once", "de la cena".
String _ofMeal(MealType type) {
  final what = type.withArticle;
  return what.startsWith('el ') ? 'del ${what.substring(3)}' : 'de $what';
}

/// "Mis comidas" del adulto mayor: las cuatro comidas de hoy. En las que aún no
/// registra aparece "Ya comí"; al confirmarla, la familia y la cuidadora
/// reciben el aviso y la familia lo ve en "Alimentación de hoy".
class ElderMealsScreen extends ConsumerWidget {
  const ElderMealsScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final patientId = ref.watch(elderPatientIdProvider);
    final speech = ref.read(voiceGuideProvider);

    return Scaffold(
      appBar: AppBar(
        toolbarHeight: 72,
        title: const Text('Mis comidas',
            style: TextStyle(fontSize: 28, fontWeight: FontWeight.w800)),
      ),
      body: patientId == null
          ? const SizedBox.shrink()
          : ref.watch(nutritionDayProvider(patientId)).when(
                loading: () => const Center(child: CircularProgressIndicator()),
                error: (_, __) => Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Text('No pudimos cargar tus comidas.',
                            textAlign: TextAlign.center,
                            style: TextStyle(fontSize: 22)),
                        const SizedBox(height: 16),
                        FilledButton(
                          onPressed: () =>
                              ref.invalidate(nutritionDayProvider(patientId)),
                          child: const Text('Intentar de nuevo',
                              style: TextStyle(fontSize: 20)),
                        ),
                      ],
                    ),
                  ),
                ),
                data: (day) => RefreshIndicator(
                  onRefresh: () async =>
                      ref.invalidate(nutritionDayProvider(patientId)),
                  child: ListView(
                    padding: const EdgeInsets.fromLTRB(20, 8, 20, 32),
                    children: [
                      const Text(
                        'Cuando termines de comer, toca "Ya comí". Tu familia '
                        'recibe el aviso.',
                        style: TextStyle(
                            fontSize: 20, color: AppColors.textSecondary),
                      ),
                      const SizedBox(height: 16),
                      for (final type in MealType.values)
                        _MealRow(
                          patientId: patientId,
                          meal: day.meal(type),
                          speech: speech,
                        ),
                    ],
                  ),
                ),
              ),
    );
  }
}

class _MealRow extends ConsumerStatefulWidget {
  const _MealRow(
      {required this.patientId, required this.meal, required this.speech});

  final String patientId;
  final MealSummary meal;
  final VoiceGuide speech;

  @override
  ConsumerState<_MealRow> createState() => _MealRowState();
}

class _MealRowState extends ConsumerState<_MealRow> {
  bool _busy = false;

  Future<void> _confirm() async {
    final type = widget.meal.type;
    final percent = await showDialog<int>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text('¿Cuánto comiste ${_ofMeal(type)}?',
            style: const TextStyle(fontSize: 26, fontWeight: FontWeight.w800)),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (final entry in elderPortions.entries) ...[
              FilledButton(
                key: Key('elder-meal-portion-${entry.key}'),
                style: FilledButton.styleFrom(
                    minimumSize: const Size.fromHeight(60)),
                onPressed: () => Navigator.of(ctx).pop(entry.key),
                child: Text(entry.value,
                    style: const TextStyle(
                        fontSize: 22, fontWeight: FontWeight.w700)),
              ),
              const SizedBox(height: 10),
            ],
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text('Todavía no', style: TextStyle(fontSize: 20)),
          ),
        ],
      ),
    );
    if (percent == null || !mounted) return;

    setState(() => _busy = true);
    try {
      await ref
          .read(nutritionRepositoryProvider)
          .logMeal(widget.patientId, type, percent);
      ref.invalidate(nutritionDayProvider(widget.patientId));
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
    final meal = widget.meal;
    final done = meal.logged;
    final status = done
        ? 'Ya comiste: ${portionLabel(meal.percentEaten).toLowerCase()}'
        : 'Todavía no la anotas';
    return Card(
      key: Key('elder-meal-${meal.type.apiValue}'),
      margin: const EdgeInsets.only(bottom: 10),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 14, 16, 14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Semantics(
              button: true,
              label: '${meal.type.label}. $status.',
              excludeSemantics: true,
              child: InkWell(
                borderRadius: BorderRadius.circular(12),
                onTap: () =>
                    widget.speech.speak('${meal.type.label}. $status.'),
                child: Row(
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(meal.type.label,
                              style: const TextStyle(
                                  fontSize: 26,
                                  fontWeight: FontWeight.w800,
                                  color: AppColors.textPrimary)),
                          Text(status,
                              style: const TextStyle(
                                  fontSize: 20,
                                  color: AppColors.textSecondary)),
                        ],
                      ),
                    ),
                    Icon(
                      done
                          ? Icons.check_circle_rounded
                          : Icons.restaurant_rounded,
                      size: 34,
                      color:
                          done ? AppColors.statusOk : AppColors.textSecondary,
                    ),
                  ],
                ),
              ),
            ),
            if (!done) ...[
              const SizedBox(height: 12),
              FilledButton.icon(
                key: Key('elder-meal-ate-${meal.type.apiValue}'),
                style: FilledButton.styleFrom(
                  backgroundColor: AppColors.statusOk,
                  minimumSize: const Size.fromHeight(56),
                ),
                onPressed: _busy ? null : _confirm,
                icon: _busy
                    ? const SizedBox(
                        width: 22,
                        height: 22,
                        child: CircularProgressIndicator(
                            strokeWidth: 2.5, color: Colors.white),
                      )
                    : const Icon(Icons.check_rounded, size: 28),
                label: const Text('Ya comí',
                    style:
                        TextStyle(fontSize: 22, fontWeight: FontWeight.w700)),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
