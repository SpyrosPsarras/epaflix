# mt-translate: local English -> Greek/Russian subtitle MT for HolyArrs (see README.md).
# Build stage: torch and the pinned Hugging Face checkpoints, converted to CTranslate2 int8.
FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS build
WORKDIR /build
COPY requirements.txt requirements-build.txt ./
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.16.0 \
 && pip install --no-cache-dir -r requirements-build.txt
COPY build_models.py ./
RUN python build_models.py

# Runtime: no torch, no network, no credentials; only the converted models.
FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=build /models /models
COPY seg.py server.py test_server.py ./
ENV MT_MODELS=/models MT_THREADS=4 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HOME=/tmp/hf PYTHONDONTWRITEBYTECODE=1
# Contract tests with a fake model, then the real models on a few lines.
RUN python seg.py && python -m unittest test_server && python server.py --selftest
USER 568:568
EXPOSE 8000
CMD ["python", "server.py"]
