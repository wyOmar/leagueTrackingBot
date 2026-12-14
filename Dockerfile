FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY scripts/update_assets.py scripts/update_assets.py
RUN python scripts/update_assets.py
COPY . .
# Run the bot
CMD ["python", "main.py"]