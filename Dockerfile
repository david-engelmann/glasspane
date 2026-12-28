FROM python:3.12-slim

LABEL io.modelcontextprotocol.server.name="io.github.david-engelmann/glasspane"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Include clang + lldb + nodejs so lldb-dap and the zero-dependency Node/TS bridge work out of the box alongside debugpy.
RUN apt-get update && \
    apt-get install -y --no-install-recommends clang lldb nodejs && \
    rm -rf /var/lib/apt/lists/* && \
    if ! command -v lldb-dap >/dev/null 2>&1; then \
      candidate="$(find /usr/bin -maxdepth 1 -name 'lldb-dap-*' | sort -V | tail -n 1)"; \
      if [ -n "$candidate" ]; then ln -sf "$candidate" /usr/local/bin/lldb-dap; fi; \
    fi

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY glasspane ./glasspane
RUN pip install . && useradd --create-home --shell /usr/sbin/nologin glasspane
USER glasspane

ENTRYPOINT ["glasspane"]
