# Direct-play V2. Resolve both bases to immutable digests before cloud acceptance.
ARG BUILD_BASE=rust:1-bookworm
FROM ${BUILD_BASE} AS build
RUN apt-get update && apt-get install -y --no-install-recommends python3-dev && rm -r /var/lib/apt/lists/*
COPY engine/ /engine/
RUN CARGO_BUILD_JOBS=1 cargo build --release --features view-only --manifest-path /engine/Cargo.toml
FROM python:3.12-slim-bookworm AS contestant
RUN pip install --no-cache-dir numpy==2.2.6 && useradd -m -u 10001 contestant && mkdir /reference /work && chown contestant /work
COPY --from=build /engine/target/release/libbench_engine.so /usr/local/lib/python3.12/site-packages/bench_engine.so
COPY --from=build /engine/src/ /reference/engine/src/
COPY RULES.md /reference/RULES.md
COPY view_worker.py /reference/view_worker.py
COPY limited_worker.py /reference/limited_worker.py
RUN chmod -R a-w /reference
ENV OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 RAYON_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
USER 10001:10001
CMD ["python3", "/reference/limited_worker.py"]
