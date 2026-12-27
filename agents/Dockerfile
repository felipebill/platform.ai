# The image of the workers and of the source. It has no key or token: Compose gives them when it starts.
# Pinned by digest: the tag is only there for people to read.
FROM python:3.13.18-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY definitions ./definitions
# Editable, because the definitions of the agents are found next to the code.
RUN pip install --no-cache-dir --editable .

ENV PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["platform-agent"]
