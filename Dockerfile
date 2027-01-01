FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY tokendiet_mcp_lite ./tokendiet_mcp_lite

RUN pip install --no-cache-dir .

ENTRYPOINT ["tokendiet-mcp-lite"]
