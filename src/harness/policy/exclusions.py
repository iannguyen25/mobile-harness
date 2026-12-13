"""Explicit, versioned exclusion policy.

Every path component (directory names and the file name) is matched case-insensitively
with fnmatch against these patterns. The same policy is used by list_files, read_file and
search_code (both backends), so the three tools share one boundary.

This list is deliberately independent of .gitignore.
"""

from __future__ import annotations

from fnmatch import fnmatchcase

EXCLUSION_POLICY_VERSION = "2026-12-13.1"

# Generated output, dependency caches, VCS internals, IDE state.
EXCLUDED_DIRECTORY_NAMES: tuple[str, ...] = (
    ".git",
    ".hg",
    ".svn",
    ".dart_tool",
    ".pub-cache",
    ".pub",
    ".fvm",
    ".gradle",
    ".cxx",
    ".externalnativebuild",
    ".idea",
    ".vscode",
    ".symlinks",
    "build",
    "pods",
    "deriveddata",
    "ephemeral",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
)

# Secrets, credentials, signing material, local machine config.
SENSITIVE_FILE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    ".envrc",
    "*.pem",
    "*.key",
    "*.p8",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.mobileprovision",
    "*.provisionprofile",
    "*.cer",
    "*.crt",
    "*.der",
    "*.gpg",
    "*.asc",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "key.properties",
    "local.properties",
    "google-services.json",
    "googleservice-info.plist",
    "firebase_options.dart",
    "credentials*",
    "*credentials.json",
    "service-account*.json",
    "*secret*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "*.sqlite",
    "*.db",
)

# Extensions treated as binary without reading them.
BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".icns", ".tiff",
        ".ttf", ".otf", ".woff", ".woff2", ".eot",
        ".jar", ".aar", ".so", ".dylib", ".dll", ".a", ".o", ".class", ".dex",
        ".zip", ".gz", ".tgz", ".xz", ".bz2", ".7z", ".rar",
        ".pdf", ".mp3", ".mp4", ".mov", ".wav", ".ogg",
        ".apk", ".aab", ".ipa", ".app", ".exe", ".bin",
    }
)  # fmt: skip


def all_patterns(extra: tuple[str, ...] = ()) -> tuple[str, ...]:
    return EXCLUDED_DIRECTORY_NAMES + SENSITIVE_FILE_PATTERNS + tuple(p.lower() for p in extra)


def excluded_component(component: str, extra: tuple[str, ...] = ()) -> str | None:
    """Return the matching pattern if this single path component is excluded, else None."""
    lowered = component.lower()
    for pattern in all_patterns(extra):
        if fnmatchcase(lowered, pattern):
            return pattern
    return None
