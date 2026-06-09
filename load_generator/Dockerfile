FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
CMD ["python", "main.py", "--url", "http://classifier-service:8080/classify", "--mode", "steady", "--rps", "3", "--duration", "3600"]