FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ground_segment/ ./ground_segment/
COPY flight_sw/ ./flight_sw/
COPY tools/ ./tools/
ENV PYTHONUNBUFFERED=1 DB_PATH=/data/ground_segment.db STATUS_PORT=8080
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8080/status',timeout=4)"
CMD ["python", "-m", "ground_segment.supervisor"]
