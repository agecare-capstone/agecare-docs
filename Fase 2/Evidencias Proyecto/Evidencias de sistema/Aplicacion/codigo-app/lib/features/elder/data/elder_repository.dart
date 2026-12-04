import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../core/config/app_config.dart';
import '../../../core/network/api_client.dart';
import '../domain/models.dart';

/// Repositorio del módulo Adulto Mayor: fotos familiares, reacciones y feed
/// de contenido de entretenimiento.
abstract class ElderRepository {
  Future<List<FamilyPhoto>> listPhotos(String patientId);
  /// La familia comparte una foto ya subida (POST /uploads con purpose
  /// gallery_photo); el adulto mayor recibe el aviso.
  Future<void> addPhoto(String patientId,
      {required String uploadId, String? fileUrl, String? caption});
  Future<void> reactPhoto(String photoId, String reaction);
  Future<void> deletePhoto(String photoId);
  Future<List<ContentItem>> contentFeed({String? category});

  /// Tareas de la agenda desde hoy durante [days] días (comidas, citas...).
  Future<List<AgendaTask>> agenda(String patientId,
      {int days = 1, String? category});

  /// Cómo dijo sentirse hoy; null si aún no responde.
  Future<Feeling?> todayFeeling(String patientId);

  /// Registra cómo se siente hoy (se puede cambiar durante el día).
  Future<void> sendFeeling(String patientId, Feeling feeling);
}

// ---------------------------------------------------------------------------
// HTTP
// ---------------------------------------------------------------------------
class ElderRepositoryHttp implements ElderRepository {
  ElderRepositoryHttp(this._api);
  final ApiClient _api;

  @override
  Future<List<FamilyPhoto>> listPhotos(String patientId) async {
    final data =
        await _api.get<Map<String, dynamic>>('/patients/$patientId/photos');
    return ((data['items'] ?? []) as List)
        .map((e) => FamilyPhoto.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  @override
  Future<void> addPhoto(String patientId,
          {required String uploadId, String? fileUrl, String? caption}) =>
      _api.post<Map<String, dynamic>>(
        '/patients/$patientId/photos',
        data: {
          'upload_id': uploadId,
          if (caption != null && caption.isNotEmpty) 'caption': caption,
        },
      );

  /// El servidor guarda corazones (una vez por persona y foto).
  @override
  Future<void> reactPhoto(String photoId, String reaction) =>
      _api.post<void>('/photos/$photoId/reactions', data: {'kind': 'heart'});

  @override
  Future<void> deletePhoto(String photoId) =>
      _api.delete<void>('/photos/$photoId');

  @override
  Future<List<ContentItem>> contentFeed({String? category}) async {
    final data = await _api.get<Map<String, dynamic>>(
      '/content/feed',
      query: {
        if (category != null && category.isNotEmpty) 'kind': category,
        'limit': 20,
      },
    );
    return ((data['items'] ?? []) as List)
        .map((e) => ContentItem.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  @override
  Future<List<AgendaTask>> agenda(String patientId,
      {int days = 1, String? category}) async {
    final data = await _api.get<Map<String, dynamic>>(
      '/patients/$patientId/daily-tasks',
      query: {'days': days, if (category != null) 'category': category},
    );
    return ((data['items'] ?? []) as List)
        .map((e) => AgendaTask.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  @override
  Future<Feeling?> todayFeeling(String patientId) async {
    // El check-in del día aparece en la bitácora como categoría "mood".
    final now = DateTime.now();
    final today = DateTime(now.year, now.month, now.day);
    final data = await _api.get<Map<String, dynamic>>(
      '/patients/$patientId/observations',
      query: {
        'category': 'mood',
        'date_from': today.toIso8601String(),
        'page_size': 20,
      },
    );
    for (final e in (data['items'] ?? []) as List) {
      final feeling = Feeling.fromCheckinText(
          ((e as Map<String, dynamic>)['text'] ?? '') as String);
      if (feeling != null) return feeling;
    }
    return null;
  }

  @override
  Future<void> sendFeeling(String patientId, Feeling feeling) =>
      _api.post<void>('/patients/$patientId/checkin',
          data: {'feeling': feeling.apiValue});
}

// ---------------------------------------------------------------------------
// Mock
// ---------------------------------------------------------------------------
class ElderRepositoryMock implements ElderRepository {
  ElderRepositoryMock() {
    _seed();
  }

  final List<FamilyPhoto> _photos = [];
  Feeling? _feeling;

  void _seed() {
    final now = DateTime.now();
    _photos.addAll([
      FamilyPhoto(
        id: 'ph-1',
        url: 'https://picsum.photos/seed/nietos/800/600',
        caption: 'Tus nietos en la playa',
        fromName: 'María',
        createdAt: now.subtract(const Duration(days: 1)),
        reactions: const {'love': 2, 'smile': 1},
      ),
      FamilyPhoto(
        id: 'ph-2',
        url: 'https://picsum.photos/seed/familia/800/600',
        caption: 'La comida del domingo, todos juntos',
        fromName: 'Carlos',
        createdAt: now.subtract(const Duration(days: 3)),
        reactions: const {'love': 1, 'like': 1},
      ),
      FamilyPhoto(
        id: 'ph-3',
        url: 'https://picsum.photos/seed/jardin/800/600',
        caption: 'Las flores de tu jardín este año',
        fromName: 'Lucía',
        createdAt: now.subtract(const Duration(days: 6)),
        reactions: const {'smile': 2},
      ),
    ]);
  }

  @override
  Future<List<FamilyPhoto>> listPhotos(String patientId) async {
    await Future.delayed(const Duration(milliseconds: 300));
    return List.of(_photos)..sort((a, b) => b.createdAt.compareTo(a.createdAt));
  }

  @override
  Future<void> addPhoto(String patientId,
      {required String uploadId, String? fileUrl, String? caption}) async {
    await Future.delayed(const Duration(milliseconds: 350));
    final photo = FamilyPhoto(
      id: 'ph-${DateTime.now().millisecondsSinceEpoch}',
      url: fileUrl ?? '',
      caption: caption,
      fromName: 'Tú',
      createdAt: DateTime.now(),
      reactions: const {},
    );
    _photos.insert(0, photo);
  }

  @override
  Future<void> reactPhoto(String photoId, String reaction) async {
    await Future.delayed(const Duration(milliseconds: 200));
    final i = _photos.indexWhere((p) => p.id == photoId);
    if (i < 0) return;
    final current = Map<String, int>.from(_photos[i].reactions ?? const {});
    current[reaction] = (current[reaction] ?? 0) + 1;
    _photos[i] = _photos[i].copyWith(reactions: current);
  }

  @override
  Future<void> deletePhoto(String photoId) async {
    await Future.delayed(const Duration(milliseconds: 250));
    _photos.removeWhere((p) => p.id == photoId);
  }

  @override
  Future<List<ContentItem>> contentFeed({String? category}) async {
    await Future.delayed(const Duration(milliseconds: 300));
    final all = <ContentItem>[
      const ContentItem(
        id: 'c-news',
        type: ContentType.news,
        title: 'Santiago tendrá un fin de semana soleado',
        body: 'Meteorología',
        source: 'Meteorología',
        url: 'https://news.google.com/',
      ),
      const ContentItem(
        id: 'c-joke',
        type: ContentType.joke,
        title: 'Una sonrisa para hoy',
        body: '¿Qué le dice un semáforo a otro? No me mires que me estoy '
            'cambiando.',
      ),
      const ContentItem(
        id: 'c-memory',
        type: ContentType.memory,
        title: 'Un recuerdo bonito',
        body: 'Hace tiempo, en las tardes de verano, las familias se sentaban '
            'en la puerta a conversar y a ver pasar la vida. ¿Lo recuerdas?',
        imageUrl: 'https://picsum.photos/seed/recuerdo/800/500',
      ),
      const ContentItem(
        id: 'c-exercise',
        type: ContentType.exercise,
        title: 'Ejercicio suave: hombros',
        body: 'Sentado y cómodo, sube los hombros despacio hacia las orejas, '
            'mantén dos segundos y baja. Repite cinco veces, sin prisa.',
      ),
      const ContentItem(
        id: 'c-tip',
        type: ContentType.tip,
        title: 'Consejo del día',
        body: 'Recuerda beber un vaso de agua ahora. Mantenerte hidratado te '
            'ayuda a sentirte con más energía.',
      ),
    ];
    if (category == null || category.isEmpty) return all;
    return all.where((c) => c.type.apiValue == category).toList();
  }

  @override
  Future<List<AgendaTask>> agenda(String patientId,
      {int days = 1, String? category}) async {
    await Future.delayed(const Duration(milliseconds: 200));
    final now = DateTime.now();
    final day = DateTime(now.year, now.month, now.day);
    final all = [
      AgendaTask(id: 't-desayuno', title: 'Desayuno', category: 'meal', date: day, time: '08:30', status: 'completed'),
      AgendaTask(id: 't-almuerzo', title: 'Almuerzo', category: 'meal', date: day, time: '13:00'),
      AgendaTask(id: 't-once', title: 'Once', category: 'meal', date: day, time: '18:00'),
      AgendaTask(id: 't-cardio', title: 'Control con cardiólogo', category: 'appointment', date: day.add(const Duration(days: 2)), time: '10:30'),
      AgendaTask(id: 't-kine', title: 'Kinesiología', category: 'appointment', date: day.add(const Duration(days: 5)), time: '16:00'),
    ];
    final last = day.add(Duration(days: days - 1));
    return all
        .where((t) => !t.date.isAfter(last))
        .where((t) => category == null || t.category == category)
        .toList();
  }

  @override
  Future<Feeling?> todayFeeling(String patientId) async => _feeling;

  @override
  Future<void> sendFeeling(String patientId, Feeling feeling) async {
    await Future.delayed(const Duration(milliseconds: 200));
    _feeling = feeling;
  }
}

final elderRepositoryProvider = Provider<ElderRepository>((ref) {
  if (AppConfig.useMocks) return ElderRepositoryMock();
  return ElderRepositoryHttp(ref.watch(apiClientProvider));
});
