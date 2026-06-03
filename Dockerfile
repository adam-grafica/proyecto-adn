# Proyecto ADN — Vault Visualization Dashboard
# Python 3.11-slim (stdlib-only, no deps needed)
FROM python:3.11-slim

LABEL org.adamos.project="proyecto-adn"
LABEL org.adamos.version="2.1"

WORKDIR /app

# Copy all project files
COPY . .

# Nothing to install — all dependencies are stdlib
# parser.py: re, os, pathlib, json
# server.py: json, os, sys, time, http.server, pathlib, urllib.parse, traceback

EXPOSE 8080

CMD ["python3", "server.py"]
