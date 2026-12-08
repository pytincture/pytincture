# Test client for check.sh: OpenSSL 3.5+ (ML-KEM) and curl.
FROM docker.io/library/alpine:3.24@sha256:0f49f331d9212aff11b932863be4eb01cdf962969aa86dab7d1ee21ac6f5f52b
RUN apk add --no-cache openssl curl
