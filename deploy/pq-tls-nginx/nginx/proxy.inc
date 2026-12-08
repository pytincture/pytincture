# The location block from docs/production-deployment.md ("Reverse proxy").
# Every forwarded header is replaced; caller-supplied values are never passed on.
location / {
    proxy_pass http://pytincture_upstream;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Request-ID $request_id;
    proxy_buffering off;
    proxy_read_timeout 310s;
}
