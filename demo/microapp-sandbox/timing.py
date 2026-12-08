"""Time BFF calls through the microapp proxy from inside the container.

Run inside the container after install: docker exec pytincture-sandbox-demo python /demo/timing.py
"""

import json
import statistics
import time
import urllib.request

BASE = "http://127.0.0.1:8000"
catalog = json.load(urllib.request.urlopen(BASE + "/_microapps/catalog"))
url = BASE + catalog["apps"][0]["bff_base"] + "/classcall/probe.py/Probe/ping"


def call():
    request = urllib.request.Request(url, data=b'{"args":[],"kwargs":{}}', method="POST",
                                     headers={"content-type": "application/json"})
    started = time.perf_counter()
    urllib.request.urlopen(request).read()
    return (time.perf_counter() - started) * 1000


first = call()
samples = sorted(call() for _ in range(50))
print(json.dumps({"first_ms": round(first, 1), "median_ms": round(statistics.median(samples), 1),
                  "p95_ms": round(samples[47], 1)}))
