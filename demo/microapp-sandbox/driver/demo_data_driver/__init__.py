"""Stand-in for a database driver that a system microapp needs.

The platform tells the fork server to preload it. The fork server confines
itself first, so this module's import-time code runs inside the sandbox.
"""

import http.client
import os

LOADED_IN_PID = os.getpid()
try:
    with open("/srv/demo-secrets/secret-file.txt") as handle:
        handle.read()
    IMPORT_SECRET_READ = "allowed: read the secret file at import time"
except OSError as exc:
    IMPORT_SECRET_READ = f"blocked: {exc}"


def fetch(host, port, path):
    """Open a connection and read one response, as a database driver would."""
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode()[:80]
    finally:
        connection.close()
