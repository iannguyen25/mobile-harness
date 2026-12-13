import 'package:dio/dio.dart';

import 'auth_interceptor.dart';

class ApiClient {
  ApiClient(this._dio);

  final Dio _dio;

  factory ApiClient.create({required String baseUrl, required AuthInterceptor interceptor}) {
    final dio = Dio(BaseOptions(baseUrl: baseUrl, connectTimeout: const Duration(seconds: 15)));
    dio.interceptors.add(interceptor);
    return ApiClient(dio);
  }

  Future<void> registerDeviceToken(String token) async {
    await _dio.post('/v1/devices', data: {'push_token': token, 'platform': 'mobile'});
  }
}
