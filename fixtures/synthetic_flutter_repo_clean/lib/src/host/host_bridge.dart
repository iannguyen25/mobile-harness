/// Contract implemented by the PARENT application (not in this repository).
///
/// The child module never creates a HostBridge itself; the parent passes its own
/// implementation to [ModuleBootstrap.start].
abstract class HostBridge {
  /// Returns the current access token issued by the parent application's login flow.
  /// How the token is obtained or refreshed is decided by the parent application.
  Future<String?> accessToken();

  /// Asks the parent application to refresh the session. Returns true on success.
  Future<bool> refreshSession();

  /// Environment selected by the parent application: dev | staging | production.
  String get environment;

  /// Called when the module wants to return control to the parent application.
  void popToParent();
}

// ---------------------------------------------------------------------
// End of HostBridge contract.
// ---------------------------------------------------------------------
