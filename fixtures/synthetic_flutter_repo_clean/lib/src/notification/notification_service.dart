import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';

import '../network/api_client.dart';

const String kNotificationChannelId = 'synthetic_module_default';

class NotificationService {
  NotificationService(this._messaging, this._localNotifications, this._apiClient);

  final FirebaseMessaging _messaging;
  final FlutterLocalNotificationsPlugin _localNotifications;
  final ApiClient _apiClient;

  bool _initialized = false;

  /// Initializes push notifications. Safe to call more than once.
  Future<void> initialize() async {
    if (_initialized) return;

    final settings = await _messaging.requestPermission(alert: true, badge: true, sound: true);
    if (settings.authorizationStatus == AuthorizationStatus.denied) {
      return;
    }

    await _localNotifications.initialize(
      const InitializationSettings(
        android: AndroidInitializationSettings('@mipmap/ic_launcher'),
        iOS: DarwinInitializationSettings(),
      ),
    );

    final token = await _messaging.getToken();
    if (token != null) {
      await _apiClient.registerDeviceToken(token);
    }
    _messaging.onTokenRefresh.listen(_apiClient.registerDeviceToken);

    FirebaseMessaging.onMessage.listen(_showForegroundNotification);
    _initialized = true;
  }

  Future<void> _showForegroundNotification(RemoteMessage message) async {
    final notification = message.notification;
    if (notification == null) return;
    await _localNotifications.show(
      notification.hashCode,
      notification.title,
      notification.body,
      const NotificationDetails(
        android: AndroidNotificationDetails(kNotificationChannelId, 'Default'),
      ),
    );
  }
}
