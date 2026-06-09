FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
# Wait for service to be ready, then run steady load test
CMD ["python", "main.py", "--url", "http://classifier-service:8080/classify", "--mode", "steady", "--rps", "3", "--duration", "3600"]