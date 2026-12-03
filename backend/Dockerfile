FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt requirements-ml.txt requirements-registration.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-ml.txt -r requirements-registration.txt
COPY app ./app
COPY models ./models
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
