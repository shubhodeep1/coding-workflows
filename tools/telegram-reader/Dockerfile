# Telegram reader image (#11431), built by DigitalOcean App Platform from
# tools/telegram-reader (app.yaml: source_dir). login.py is not copied: the
# one-time sign-in runs on the owner's machine only.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY telegram_reader.py telegram_reader_telethon.py telegram_reader_main.py /app/

USER nobody
CMD ["python", "telegram_reader_main.py"]
