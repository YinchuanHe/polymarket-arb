FROM python:3.13-slim
WORKDIR /app
COPY __init__.py server.py sources.py telemetry.py funnel.py index.html style.css app.js ./portal/
ENTRYPOINT ["python", "-u", "-m", "portal.server"]
