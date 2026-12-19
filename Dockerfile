# renderdiff with poppler, built from this checkout. The README's "Run it in a container" shows
# how to run it. No image is published: build it yourself.
#
# poppler-utils is not pinned to a Debian version: a superseded version leaves the archive and
# the build would break. summary.json records the poppler version each run used.

FROM python:3.15-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/renderdiff \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# The runtime dependencies at the versions and hashes in uv.lock, and renderdiff as a wheel.
RUN uv sync --locked --no-dev --no-editable

FROM python:3.15-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/renderdiff /opt/renderdiff
# numpy's OpenBLAS otherwise starts a thread per CPU core when it loads, which fails under
# the README's --pids-limit on a host with many cores. renderdiff does no linear algebra.
ENV PATH=/opt/renderdiff/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    OPENBLAS_NUM_THREADS=1
USER 65532:65532
WORKDIR /work
ENTRYPOINT ["renderdiff"]
