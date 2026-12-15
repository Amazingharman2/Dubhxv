FROM python:3.11-slim
WORKDIR /app
COPY harmandub.py .
CMD ["python3", "harmandub.py"]
