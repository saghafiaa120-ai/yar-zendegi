FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && addgroup --system zendegios \
    && adduser --system --ingroup zendegios zendegios
COPY app.py models.py planner.py analytics.py practice.py ./
COPY templates templates
COPY static static
USER zendegios
EXPOSE 5000
CMD ["sh", "-c", "flask --app app init-db && exec waitress-serve --listen=0.0.0.0:5000 --call app:create_app"]
