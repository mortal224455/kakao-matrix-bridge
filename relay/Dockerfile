FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY relay.py ui.html ./
ENV PYTHONUNBUFFERED=1
EXPOSE 8090
CMD ["python", "relay.py"]
