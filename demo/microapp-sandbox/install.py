"""Build the demo microapp's wheels and install them into the running host.

Run inside the container:
    docker exec pytincture-sandbox-demo python /demo/install.py            # standard
    docker exec pytincture-sandbox-demo python /demo/install.py system     # system microapp
"""

import json
import sys
import urllib.request

profile = sys.argv[1] if len(sys.argv) > 1 else "standard"
request = urllib.request.Request(f"http://127.0.0.1:8000/demo/install?profile={profile}",
                                 method="POST")
with urllib.request.urlopen(request, timeout=120) as response:
    print(json.dumps(json.load(response)))
