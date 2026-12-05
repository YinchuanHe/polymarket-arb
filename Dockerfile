FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY pmarb/ ./pmarb/
COPY strategies/ ./strategies/

ENTRYPOINT ["python", "-u", "-m", "pmarb.registry"]
CMD ["run", "--out", "/data/paper"]
