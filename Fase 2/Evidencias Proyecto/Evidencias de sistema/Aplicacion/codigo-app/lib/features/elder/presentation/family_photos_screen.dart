import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:image_picker/image_picker.dart';

import '../../../core/network/api_client.dart';
import '../../../core/network/upload_service.dart';
import '../../../core/theme/app_theme.dart';
import '../../../core/widgets/common.dart';
import '../../patients/application/patients_providers.dart';
import '../data/elder_repository.dart';
import '../domain/models.dart';

/// Fotos compartidas con el adulto mayor (vista de la familia).
final familyPhotosProvider = FutureProvider.autoDispose
    .family<List<FamilyPhoto>, String>((ref, patientId) {
  return ref.watch(elderRepositoryProvider).listPhotos(patientId);
});

/// Elige una foto (galería o cámara). Se puede reemplazar en tests.
typedef PhotoPicker = Future<XFile?> Function(ImageSource source);

final photoPickerProvider = Provider<PhotoPicker>((ref) => (source) =>
    ImagePicker().pickImage(source: source, imageQuality: 85, maxWidth: 2000));

/// "Compartir fotos": la familia sube fotos (con un texto opcional) a la
/// galería del adulto mayor, que recibe el aviso y las ve en "Mis fotos".
class FamilyPhotosScreen extends ConsumerStatefulWidget {
  const FamilyPhotosScreen({super.key, required this.patientId});

  final String patientId;

  @override
  ConsumerState<FamilyPhotosScreen> createState() => _FamilyPhotosScreenState();
}

class _FamilyPhotosScreenState extends ConsumerState<FamilyPhotosScreen> {
  bool _uploading = false;

  String get _patientName {
    final selected = ref.read(selectedPatientProvider);
    final name = selected?.patientId == widget.patientId ? selected?.fullName : null;
    return (name ?? '').trim().split(RegExp(r'\s+')).first;
  }

  Future<void> _share() async {
    final source = await showModalBottomSheet<ImageSource>(
      context: context,
      showDragHandle: true,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ListTile(
              key: const Key('photo-from-gallery'),
              leading: const Icon(Icons.photo_library_outlined),
              title: const Text('Elegir de la galería'),
              onTap: () => Navigator.pop(ctx, ImageSource.gallery),
            ),
            ListTile(
              key: const Key('photo-from-camera'),
              leading: const Icon(Icons.photo_camera_outlined),
              title: const Text('Tomar una foto'),
              onTap: () => Navigator.pop(ctx, ImageSource.camera),
            ),
          ],
        ),
      ),
    );
    if (source == null || !mounted) return;
    final picked = await ref.read(photoPickerProvider)(source);
    if (picked == null || !mounted) return;
    final caption = await _askCaption();
    if (caption == null || !mounted) return; // canceló

    setState(() => _uploading = true);
    try {
      final uploaded = await ref
          .read(uploadServiceProvider)
          .uploadFile(picked, kind: 'photo', purpose: 'gallery_photo');
      await ref.read(elderRepositoryProvider).addPhoto(widget.patientId,
          uploadId: uploaded.uploadId,
          fileUrl: uploaded.fileUrl,
          caption: caption.isEmpty ? null : caption);
      ref.invalidate(familyPhotosProvider(widget.patientId));
      if (mounted) {
        final who = _patientName.isEmpty ? 'El adulto mayor' : _patientName;
        showAppSnackBar(context, 'Foto compartida. $who ya la puede ver.');
      }
    } on ApiException catch (e) {
      if (mounted) showAppSnackBar(context, e.message, error: true);
    } catch (_) {
      if (mounted) {
        showAppSnackBar(context, 'No se pudo compartir la foto.', error: true);
      }
    } finally {
      if (mounted) setState(() => _uploading = false);
    }
  }

  /// Texto opcional. Devuelve null si cancela y '' si la envía sin texto.
  Future<String?> _askCaption() {
    final controller = TextEditingController();
    return showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('¿Qué muestra la foto?'),
        content: TextField(
          key: const Key('photo-caption'),
          controller: controller,
          autofocus: true,
          maxLength: 300,
          decoration: const InputDecoration(
              hintText: 'Ej.: Sofía en su graduación (opcional)'),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('Cancelar'),
          ),
          FilledButton(
            key: const Key('photo-send'),
            onPressed: () => Navigator.pop(ctx, controller.text.trim()),
            child: const Text('Compartir'),
          ),
        ],
      ),
    );
  }

  Future<void> _delete(FamilyPhoto photo) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('¿Quitar esta foto?'),
        content: const Text('Ya no aparecerá en "Mis fotos" del adulto mayor.'),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(ctx, false),
              child: const Text('Cancelar')),
          FilledButton(
              key: const Key('photo-delete-confirm'),
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Quitar')),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    try {
      await ref.read(elderRepositoryProvider).deletePhoto(photo.id);
      ref.invalidate(familyPhotosProvider(widget.patientId));
      if (mounted) showAppSnackBar(context, 'Foto quitada.');
    } on ApiException catch (e) {
      if (mounted) {
        showAppSnackBar(
            context,
            e.statusCode == 403
                ? 'Solo quien la compartió puede quitarla.'
                : e.message,
            error: true);
      }
    } catch (_) {
      if (mounted) {
        showAppSnackBar(context, 'No se pudo quitar la foto.', error: true);
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final photos = ref.watch(familyPhotosProvider(widget.patientId));
    final name = _patientName;
    return Scaffold(
      appBar: AppBar(
          title: Text(name.isEmpty ? 'Compartir fotos' : 'Fotos para $name')),
      floatingActionButton: FloatingActionButton.extended(
        key: const Key('photo-share'),
        heroTag: null,
        onPressed: _uploading ? null : _share,
        icon: _uploading
            ? const SizedBox(
                width: 20,
                height: 20,
                child: CircularProgressIndicator(
                    strokeWidth: 2, color: Colors.white))
            : const Icon(Icons.add_a_photo_outlined),
        label: Text(_uploading ? 'Subiendo…' : 'Compartir foto'),
      ),
      body: photos.when(
        loading: () => const LoadingView(),
        error: (_, __) => ErrorView(
          message: 'No se pudieron cargar las fotos.',
          onRetry: () => ref.invalidate(familyPhotosProvider(widget.patientId)),
        ),
        data: (items) => RefreshIndicator(
          onRefresh: () async =>
              ref.invalidate(familyPhotosProvider(widget.patientId)),
          child: ListView(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 96),
            children: [
              Text(
                'Las fotos que compartas aparecen en "Mis fotos" del adulto '
                'mayor y le llega un aviso. Si le gusta, te enviará un corazón.',
                style: Theme.of(context)
                    .textTheme
                    .bodyMedium
                    ?.copyWith(color: AppColors.textSecondary),
              ),
              const SizedBox(height: 16),
              if (items.isEmpty)
                const EmptyView(
                  icon: Icons.photo_library_outlined,
                  title: 'Aún no hay fotos',
                  subtitle: 'Comparte la primera con "Compartir foto".',
                )
              else
                for (final p in items) ...[
                  _SharedPhotoCard(photo: p, onDelete: () => _delete(p)),
                  const SizedBox(height: 12),
                ],
            ],
          ),
        ),
      ),
    );
  }
}

class _SharedPhotoCard extends StatelessWidget {
  const _SharedPhotoCard({required this.photo, required this.onDelete});

  final FamilyPhoto photo;
  final VoidCallback onDelete;

  @override
  Widget build(BuildContext context) {
    final hearts = photo.reactionCount('love');
    return AppCard(
      key: Key('shared-photo-${photo.id}'),
      padding: EdgeInsets.zero,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          ClipRRect(
            borderRadius: const BorderRadius.vertical(top: Radius.circular(16)),
            child: AspectRatio(
              aspectRatio: 4 / 3,
              child: Image.network(
                photo.url,
                fit: BoxFit.cover,
                errorBuilder: (_, __, ___) => Container(
                  color: AppColors.primary.withValues(alpha: .06),
                  alignment: Alignment.center,
                  child: const Icon(Icons.broken_image_outlined,
                      size: 40, color: AppColors.textSecondary),
                ),
              ),
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 10, 4, 10),
            child: Row(
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      if (photo.caption != null && photo.caption!.isNotEmpty)
                        Text(photo.caption!,
                            style: const TextStyle(fontWeight: FontWeight.w700)),
                      Text('Compartida por ${photo.fromName}',
                          style:
                              const TextStyle(color: AppColors.textSecondary)),
                    ],
                  ),
                ),
                if (hearts > 0) ...[
                  const Icon(Icons.favorite_rounded,
                      color: AppColors.critical, size: 20),
                  const SizedBox(width: 4),
                  Text('$hearts'),
                ],
                IconButton(
                  key: Key('photo-delete-${photo.id}'),
                  tooltip: 'Quitar foto',
                  icon: const Icon(Icons.delete_outline_rounded),
                  onPressed: onDelete,
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
