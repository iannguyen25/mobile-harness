import 'package:dio/dio.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:get_it/get_it.dart';

import '../host/host_bridge.dart';
import '../network/api_client.dart';
import '../network/auth_interceptor.dart';
import '../notification/notification_service.dart';
import 'module_config.dart';

final GetIt sl = GetIt.instance;

/// Registers module dependencies. Called once from ModuleBootstrap.start().
Future<void> configureDependencies(HostBridge host, ModuleConfig config) async {
  sl.registerSingleton<HostBridge>(host);
  final dio = Dio();
  sl.registerLazySingleton<ApiClient>(
    () => ApiClient.create(
      baseUrl: config.baseUrlFor(host.environment),
      interceptor: AuthInterceptor(host, dio),
    ),
  );
  sl.registerLazySingleton<NotificationService>(
    () => NotificationService(
      FirebaseMessaging.instance,
      FlutterLocalNotificationsPlugin(),
      sl<ApiClient>(),
    ),
  );
}
