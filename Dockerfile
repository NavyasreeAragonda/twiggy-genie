FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PORT=8000 TWIGGY_DB=/data/twiggy.db TWIGGY_SIM_SPEED=20
VOLUME /data
CMD ["python", "run.py"]
