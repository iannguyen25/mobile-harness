class ModuleConfig {
  const ModuleConfig(this._baseUrls);

  final Map<String, String> _baseUrls;

  /// Throws if the parent passes an environment that is not configured.
  String baseUrlFor(String environment) {
    final url = _baseUrls[environment];
    if (url == null) {
      throw StateError('No base_url configured for environment "$environment"');
    }
    return url;
  }
}
