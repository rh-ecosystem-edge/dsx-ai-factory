# SPDX-License-Identifier: Apache-2.0

FROM registry.access.redhat.com/ubi9/python-312:latest

USER 0
WORKDIR /opt/nico/bootstrap

COPY scripts/bootstrap/requirements.txt ./
RUN python3 -m venv /opt/nico/venv \
    && /opt/nico/venv/bin/python -m pip install --no-cache-dir -r requirements.txt

COPY scripts/bootstrap/bootstrap_utils.py scripts/bootstrap/cloud-bootstrap.py scripts/bootstrap/site-bootstrap.py scripts/bootstrap/generate-site-values.py ./

LABEL name="nico-bootstrap" \
      summary="DSX AI Factory cloud and site bootstrap image" \
      description="Runs the DSX AI Factory cloud, site, and generated-values bootstrap jobs" \
      io.k8s.display-name="DSX AI Factory bootstrap" \
      io.k8s.description="DSX AI Factory cloud and site bootstrap image" \
      com.redhat.component="nico-bootstrap" \
      com.redhat.component-group="dsx-ai-factory"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER 1001
ENTRYPOINT ["/opt/nico/venv/bin/python"]
