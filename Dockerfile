# acroscope: the player and the API over a plain bind mount of the data dir (see compose.yaml).

# Which commit this is a build of, for `acroscope --version` and the configuration page: the build argument when
# one is given (a release's build), else what the context's .git says when the build is from a clone (`docker
# compose build`), else none, and the image says its version alone. The bracket in `.gi[t]` makes a pattern of the
# name, and a pattern may match nothing: a context without .git builds too (the Dockerfile is copied along so that
# there is always a file to copy). A stage of its own: the image gets the one file, not the clone's refs.
FROM python:3.13-slim AS commit
ARG GIT_SHA=
WORKDIR /src
COPY acroscope/__init__.py acroscope/
COPY Dockerfile .gi[t]/HEAD .gi[t]/packed-ref[s] .git/
COPY Dockerfile .gi[t]/refs .git/refs/
RUN if [ -n "$GIT_SHA" ]; then echo "$GIT_SHA"; else python -c "import acroscope; print(acroscope.COMMIT)"; fi > /COMMIT

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core sqlite3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md ./
COPY acroscope ./acroscope
COPY --from=commit /COMMIT ./acroscope/COMMIT
# orangebox 0.5.0's wheel declares a broken console script (`bb2csv = scripts`, no callable), so pip exits 1
# AFTER installing the package. Install it on its own, tolerate that exit code, and prove the import instead.
RUN pip install --no-cache-dir orangebox==0.5.0 || true; python -c "import orangebox" \
    && pip install --no-cache-dir --no-deps . && mkdir -p /data /cache /state && chmod 777 /cache /state
ENV ACROSCOPE_DATA=/data ACROSCOPE_CACHE=/cache ACROSCOPE_DB=/state/acroscope.db
EXPOSE 8070
# runs as whatever `user:` compose sets (the bind mount's owner); root when unset
CMD ["acroscope", "serve", "--host", "0.0.0.0", "--port", "8070"]
