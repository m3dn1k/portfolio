FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY flow.py bot.py questions.json ./
ENV PYTHONUNBUFFERED=1 DATA_DIR=/data
CMD ["python", "bot.py"]
