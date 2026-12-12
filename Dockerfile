# One image for the API, the UI and the one-shot bootstrap. CPU only, no PyTorch.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 HOME=/home/app \
    PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
RUN useradd --create-home --uid 1000 app
WORKDIR /app

COPY requirements.txt .
# xgboost-cpu is the same library without the GPU (NVIDIA) packages, which are large and unused.
RUN sed -i 's/^xgboost==/xgboost-cpu==/' requirements.txt \
    && pip install -r requirements.txt \
    && (pip list 2>/dev/null | grep -iE "^(torch|nvidia|sentence)" && exit 1 || true)

COPY --chown=app:app . .
# Folders the bootstrap fills; named volumes copy this ownership on first use.
RUN mkdir -p models chroma_db data/generated && chown -R app:app models chroma_db data/generated
USER app

# Download the small ONNX embedding model now, so the container needs no download at run time.
RUN python -c "from chromadb.utils.embedding_functions import DefaultEmbeddingFunction as D; D()(['x'])"

EXPOSE 8000 8501
CMD ["python", "-m", "api"]
