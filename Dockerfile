FROM python:3.12-bullseye as base
ENV BIKESHED_DATA_DIR=/app/spec-data

# Get the latest spec-data, then cache it so we don't have to redo this on every rebuild
FROM base as specdata
RUN mkdir /bikeshed-main
WORKDIR /bikeshed-main
RUN git clone --depth=1 --branch=main https://github.com/speced/bikeshed.git /bikeshed-main
RUN pip install --editable /bikeshed-main
RUN bikeshed update

FROM base as builder
RUN mkdir /install
WORKDIR /install

COPY requirements.txt /requirements.txt
RUN pip install --prefix=/install -r /requirements.txt

FROM base
RUN mkdir -p /app/bikeshed
WORKDIR /app

COPY --from=builder /install /usr/local
COPY --from=specdata /app/spec-data /app/spec-data

# setup.py opens README.md, semver.txt and requirements.txt so they must be copied.
COPY setup.py README.md requirements.txt /app/
COPY bikeshed/semver.txt /app/bikeshed/
COPY bikeshed /app/bikeshed
COPY bikeshed.py /app/

RUN pip install --editable .

COPY .git /app/.git
