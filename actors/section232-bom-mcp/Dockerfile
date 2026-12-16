FROM apify/actor-python:3.12

WORKDIR /usr/src/app

# Copy requirements and install Apify SDK in cloud deployment
COPY actors/section232-bom-mcp/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Copy shared deterministic core library and Actor entrypoint
COPY dutybom_core ./dutybom_core
COPY actors/section232-bom-mcp/main.py ./main.py
COPY actors/section232-bom-mcp/.actor ./.actor
COPY actors/section232-bom-mcp/server.json ./server.json

CMD ["python3", "main.py"]
