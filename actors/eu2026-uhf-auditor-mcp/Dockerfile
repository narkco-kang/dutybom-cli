FROM apify/actor-python:3.12

WORKDIR /usr/src/app

COPY actors/eu2026-uhf-auditor-mcp/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY dutybom_core ./dutybom_core
COPY actors/eu2026-uhf-auditor-mcp/main.py ./main.py
COPY actors/eu2026-uhf-auditor-mcp/.actor ./.actor
COPY actors/eu2026-uhf-auditor-mcp/server.json ./server.json

CMD ["python3", "main.py"]
