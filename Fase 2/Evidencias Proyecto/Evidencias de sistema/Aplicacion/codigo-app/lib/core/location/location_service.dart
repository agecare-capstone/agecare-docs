import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:geolocator/geolocator.dart';

/// Ubicación del teléfono o tablet que acompaña al adulto mayor.
///
/// El reloj no entrega su GPS a la app (ni Health Connect ni Spike lo
/// exponen en tiempo real), así que el SOS usa el GPS de este dispositivo.
/// Todo es best-effort: ante cualquier problema devuelve null y el SOS se
/// envía igual, sin coordenadas.
class LocationService {
  const LocationService();

  /// Pide el permiso de ubicación si aún no se decidió. Devuelve true si
  /// quedó concedido. No vuelve a preguntar si el usuario lo negó para
  /// siempre (eso se cambia en los ajustes del teléfono).
  Future<bool> ensurePermission() async {
    try {
      var permission = await Geolocator.checkPermission();
      if (permission == LocationPermission.denied) {
        permission = await Geolocator.requestPermission();
      }
      return permission == LocationPermission.whileInUse ||
          permission == LocationPermission.always;
    } catch (e) {
      debugPrint('Permiso de ubicación no disponible: $e');
      return false;
    }
  }

  /// Ubicación actual; si el GPS tarda más de [timeout], usa la última
  /// conocida del sistema (Android). null si no hay permiso o GPS apagado.
  Future<({double lat, double lng})?> current(
      {Duration timeout = const Duration(seconds: 8)}) async {
    try {
      if (!await Geolocator.isLocationServiceEnabled()) return null;
      if (!await ensurePermission()) return null;
      Position? pos;
      try {
        pos = await Geolocator.getCurrentPosition().timeout(timeout);
      } catch (_) {
        if (!kIsWeb) pos = await Geolocator.getLastKnownPosition();
      }
      return pos == null ? null : (lat: pos.latitude, lng: pos.longitude);
    } catch (e) {
      debugPrint('No se pudo obtener la ubicación: $e');
      return null;
    }
  }
}

final locationServiceProvider =
    Provider<LocationService>((_) => const LocationService());
