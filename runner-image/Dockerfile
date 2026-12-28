# Runner image for isolated ReqVerdict runs. Add your project's dependencies in an image that starts FROM this one.
ARG PYTHON=3.12
FROM python:${PYTHON}-slim
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check --no-compile -r /tmp/requirements.txt && rm /tmp/requirements.txt
USER 65534:65534
