FROM python:3.12-slim

WORKDIR /app

# webrtcvad (core/vad.py) is a C extension with no prebuilt wheel for
# every platform combo -- pip falls back to compiling it from source,
# which needs a compiler and libc headers. python:3.12-slim has neither
# by default, so pip install fails without this. build-essential (not
# just gcc) because bare gcc alone is missing libc6-dev headers that the
# compile also needs.
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

CMD uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 2
