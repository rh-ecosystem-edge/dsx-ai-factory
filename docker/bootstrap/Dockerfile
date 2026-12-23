# SPDX-License-Identifier: Apache-2.0

FROM registry.access.redhat.com/ubi9/python-312:latest

USER 0
WORKDIR /opt/nico/bootstrap

COPY scripts/bootstrap/requirements.txt ./
RUN python3 -m venv /opt/nico/venv \
    && /opt/nico/venv/bin/python -m pip install --no-cache-dir -r requirements.txt

COPY scripts/bootstrap/bootstrap_utils.py scripts/bootstrap/cloud-bootstrap.py scripts/bootstrap/site-bootstrap.py scripts/bootstrap/generate-site-values.py ./

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER 1001
ENTRYPOINT ["/opt/nico/venv/bin/python"]
