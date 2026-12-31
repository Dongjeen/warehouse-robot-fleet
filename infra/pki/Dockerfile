# One-shot container that makes the development certificates (see gen-certs.sh).
# python:3.12-slim already has the openssl tool, and the other services use the same base
# image, so this adds no download and installs nothing.
FROM python:3.12-slim
COPY gen-certs.sh /gen-certs.sh
ENTRYPOINT ["/bin/sh", "/gen-certs.sh"]
