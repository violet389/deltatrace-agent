FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 12001 -M -s /usr/sbin/nologin delta
COPY agent.py planner.py ledger.py service.py storage.py semantic.py reasoner.py reviewer.py app.py importer.py warehouse.py acceptance.py council.py index.html ./
COPY example/ ./example/
USER delta
EXPOSE 8717
CMD ["uvicorn","app:app","--host","0.0.0.0","--port","8717","--no-access-log","--limit-concurrency","40","--no-proxy-headers"]
