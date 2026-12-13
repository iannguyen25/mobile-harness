import '../di/injector.dart';
import '../di/module_config.dart';
import '../host/host_bridge.dart';
import '../notification/notification_service.dart';

/// Entry point used by the parent application.
class ModuleBootstrap {
  static bool _started = false;

  /// The parent application calls this once, after its own Firebase.initializeApp().
  static Future<void> start(HostBridge host, ModuleConfig config) async {
    if (_started) return;
    await configureDependencies(host, config);
    await sl<NotificationService>().initialize();
    _started = true;
  }
}
