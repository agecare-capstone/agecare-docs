// La familia comparte fotos con el adulto mayor desde su perfil.
import 'dart:typed_data';

import 'package:agecare_app/core/network/upload_service.dart';
import 'package:agecare_app/core/theme/app_theme.dart';
import 'package:agecare_app/features/elder/data/elder_repository.dart';
import 'package:agecare_app/features/elder/domain/models.dart';
import 'package:agecare_app/features/elder/presentation/family_photos_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker/image_picker.dart';

class _FakeUpload implements UploadService {
  final purposes = <String?>[];

  @override
  Future<UploadedFile> uploadFile(XFile file,
      {required String kind, String? contentType, String? purpose}) async {
    purposes.add(purpose);
    return const UploadedFile(fileUrl: 'https://x/foto.jpg', uploadId: 'up-1');
  }

  @override
  Future<UploadedFile> uploadBytes(Uint8List bytes,
          {required String filename,
          required String kind,
          String? contentType,
          String? purpose}) =>
      throw UnimplementedError();
}

class _Repo extends ElderRepositoryMock {
  final shared = <String, String?>{};

  @override
  Future<void> addPhoto(String patientId,
      {required String uploadId, String? fileUrl, String? caption}) async {
    shared[uploadId] = caption;
    await super.addPhoto(patientId,
        uploadId: uploadId, fileUrl: fileUrl, caption: caption);
  }
}

void main() {
  Future<(_Repo, _FakeUpload)> pump(WidgetTester tester) async {
    tester.view.physicalSize = const Size(430, 3000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final repo = _Repo();
    final upload = _FakeUpload();
    await tester.pumpWidget(ProviderScope(
      overrides: [
        elderRepositoryProvider.overrideWithValue(repo),
        uploadServiceProvider.overrideWithValue(upload),
        photoPickerProvider.overrideWithValue((source) async => XFile.fromData(
            Uint8List.fromList([1, 2, 3]),
            name: 'foto.jpg',
            mimeType: 'image/jpeg')),
      ],
      child: MaterialApp(
          theme: AppTheme.light(),
          home: const FamilyPhotosScreen(patientId: 'p-elena')),
    ));
    await tester.pumpAndSettle(const Duration(milliseconds: 500));
    return (repo, upload);
  }

  testWidgets('comparte una foto con texto y aparece en la lista',
      (tester) async {
    final (repo, upload) = await pump(tester);
    expect(find.text('Compartir fotos'), findsOneWidget);

    await tester.tap(find.byKey(const Key('photo-share')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('photo-from-gallery')));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const Key('photo-caption')), 'Sofía en su graduación');
    await tester.tap(find.byKey(const Key('photo-send')));
    await tester.pumpAndSettle(const Duration(milliseconds: 800));

    expect(upload.purposes, ['gallery_photo']);
    expect(repo.shared, {'up-1': 'Sofía en su graduación'});
    expect(find.text('Sofía en su graduación'), findsOneWidget);
  });

  testWidgets('cancelar el texto no sube nada', (tester) async {
    final (repo, upload) = await pump(tester);
    await tester.tap(find.byKey(const Key('photo-share')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('photo-from-camera')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Cancelar'));
    await tester.pumpAndSettle();
    expect(upload.purposes, isEmpty);
    expect(repo.shared, isEmpty);
  });

  testWidgets('se puede quitar una foto compartida', (tester) async {
    await pump(tester);
    final cards = find.byWidgetPredicate(
        (w) => w.key is ValueKey<String> &&
            (w.key! as ValueKey<String>).value.startsWith('shared-photo-'));
    final before = cards.evaluate().length;
    expect(before, greaterThan(0));

    final delete = find.byWidgetPredicate((w) =>
        w.key is ValueKey<String> &&
        (w.key! as ValueKey<String>).value.startsWith('photo-delete-') &&
        (w.key! as ValueKey<String>).value != 'photo-delete-confirm');
    await tester.tap(delete.first);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('photo-delete-confirm')));
    await tester.pumpAndSettle(const Duration(milliseconds: 600));
    expect(cards.evaluate().length, before - 1);
  });

  test('FamilyPhoto lee lo que manda el servidor', () {
    final photo = FamilyPhoto.fromJson({
      'photo_id': 'ph-1',
      'photo_url': 'https://x/ph-1.jpg',
      'caption': 'En la playa',
      'shared_by': {'user_id': 'u-1', 'full_name': 'Carlos Pérez'},
      'reactions': [
        {'reaction_id': 'r-1', 'user_id': 'u-9', 'kind': 'heart'},
        {'reaction_id': 'r-2', 'user_id': 'u-8', 'kind': 'heart'},
      ],
      'created_at': '2026-12-04T12:00:00Z',
    });
    expect(photo.id, 'ph-1');
    expect(photo.url, 'https://x/ph-1.jpg');
    expect(photo.fromName, 'Carlos Pérez');
    expect(photo.reactionCount('love'), 2);
  });
}
