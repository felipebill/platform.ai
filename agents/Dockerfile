# The image of the workers, the source and the pages. It has no key or token: Compose gives them when it starts.
# Pinned by digest: the tag is only there for people to read.

# The pages are only files, so Node stays out of the final image. Compose gives the folder `ui/` as `ui-source`.
FROM node:26.15.1-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS ui
WORKDIR /ui
COPY --from=ui-source package.json package-lock.json .npmrc ./
RUN npm ci --no-audit --no-fund
COPY --from=ui-source . .
RUN npm run build

FROM python:3.13.18-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY definitions ./definitions
COPY pipelines ./pipelines
COPY flow.yaml ./
# Editable, because the definitions of the agents are found next to the code.
RUN pip install --no-cache-dir --editable .

# The program looks for the pages next to its own folder, like in the repository.
COPY --from=ui /ui/dist /ui/dist

# Each attempt of a run records it. `up.sh` gives it, and without it the records say "unknown".
ARG PLATFORM_COMMIT=""
ENV PLATFORM_COMMIT=${PLATFORM_COMMIT}
ENV PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["platform-agent"]
