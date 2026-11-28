FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp

RUN useradd --system --user-group --uid 10001 --no-create-home app

WORKDIR /srv

COPY requirements.txt .

RUN pip install -r requirements.txt

COPY --chown=app:app app.py .
COPY --chown=app:app .streamlit/ ./.streamlit/

USER app

EXPOSE 8501

CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true", "--browser.gatherUsageStats=false"]
