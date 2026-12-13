import 'package:dio/dio.dart';

import '../host/host_bridge.dart';

/// Adds the parent-issued access token to every request and retries once on 401
/// after asking the parent application to refresh the session.
class AuthInterceptor extends Interceptor {
  AuthInterceptor(this._host, this._dio);

  final HostBridge _host;
  final Dio _dio;

  @override
  Future<void> onRequest(RequestOptions options, RequestInterceptorHandler handler) async {
    final token = await _host.accessToken();
    if (token != null) {
      options.headers['Authorization'] = 'Bearer $token';
    }
    handler.next(options);
  }

  @override
  Future<void> onError(DioException err, ErrorInterceptorHandler handler) async {
    final alreadyRetried = err.requestOptions.extra['retried'] == true;
    if (err.response?.statusCode == 401 && !alreadyRetried) {
      final refreshed = await _host.refreshSession();
      if (refreshed) {
        final retry = err.requestOptions..extra['retried'] = true;
        return handler.resolve(await _dio.fetch(retry));
      }
      _host.popToParent();
    }
    handler.next(err);
  }
}
