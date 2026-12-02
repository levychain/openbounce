FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[mcp]" && useradd -r -m verify
USER verify
ENV OPENBOUNCE_HOST=0.0.0.0 OPENBOUNCE_PORT=8025
EXPOSE 8025
CMD ["openbounce", "serve"]
