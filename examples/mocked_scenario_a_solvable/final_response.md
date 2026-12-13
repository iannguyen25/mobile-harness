## Summary
Push-notification initialization is triggered by `ModuleBootstrap.start`, which the parent app calls; `NotificationService.initialize` then requests permission, initializes local notifications, registers the FCM token with the backend and subscribes to foreground messages.

## Verified Findings
1. `ModuleBootstrap.start` registers dependencies and then calls `NotificationService.initialize()` once — `lib/src/bootstrap/module_bootstrap.dart:11-16`.
2. `NotificationService` is a lazy singleton built from `FirebaseMessaging.instance`, `FlutterLocalNotificationsPlugin()` and `ApiClient` — `lib/src/di/injector.dart:24-30`.
3. `initialize()` is idempotent via `_initialized` and returns early if permission is denied — `lib/src/notification/notification_service.dart:18-24`.
4. The FCM token is sent with `registerDeviceToken` and re-sent on token refresh — `lib/src/notification/notification_service.dart:33-37`.
5. Foreground messages are shown through local notifications — `lib/src/notification/notification_service.dart:39-55`.

## Reasoning Summary
Search located the service; bootstrap and DI files show the call order; the service file shows each initialization step.

## Assumptions
- The parent calls `ModuleBootstrap.start` after `Firebase.initializeApp()` as the doc comment states (`module_bootstrap.dart:10`); not verifiable here.

## Missing Evidence
- Parent application call site of `ModuleBootstrap.start`.
- Backend handling of `POST /v1/devices`.

## External Dependencies Requiring Clarification
- Parent app Firebase initialization order; backend device-token API contract.

## Conclusion
The child-module side of the flow is fully visible and consistent; ordering guarantees depend on the parent.

## Recommended Next Steps
- Confirm the parent call site and Firebase init order with the parent-app team.
