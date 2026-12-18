#!/usr/bin/env python3
"""Entry point for the NICo site bootstrap Job."""

import argparse
from base64 import b64encode
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
from subprocess import CalledProcessError
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from urllib.parse import quote
from uuid import UUID

# HTTP requests replace curl, the SDK handles Kubernetes API calls,
# and PyYAML handles YAML parsing and serialization.
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from kubernetes import client, config as kube_config
from kubernetes.client.exceptions import ApiException
import requests
import yaml

from bootstrap_utils import (
    curl, oc_create_secrets, oc_exec, oc_get_secrets, progress, route_url, secret_value,
    validate_schema,
)


DEFAULT_CONFIG = Path("/etc/nico/bootstrap/site-bootstrap.yaml")


# Temporary Makefile reference. Core Helm installation owns this Route step.
# deploy-site:
# Only the API Route check and creation are shown. Helm installs Core separately.
# @oc get route nico-api-grpc -n nico-system >/dev/null 2>&1 || \
# 	oc create route passthrough nico-api-grpc --service=nico-api --port=grpc -n nico-system



SITE_NAMESPACE = "nico-system"


@contextmanager
def cluster_clients():
    try:
        kube_config.load_incluster_config()
    except kube_config.ConfigException:
        kube_config.load_kube_config()
    with client.ApiClient() as api:
        yield client.CoreV1Api(api), client.CustomObjectsApi(api)


def optional_resource(read, *args):
    try:
        return read(*args)
    except ApiException as error:
        if error.status != 404:
            raise
        return None


def referenced_secret(k8s_core, reference, namespace, name):
    return oc_get_secrets(k8s_core, reference.get("namespace", namespace), reference.get("name", name))


def trust_bundle(stack, k8s_core, reference, namespace, name, key):
    secret = referenced_secret(k8s_core, reference, namespace, name)
    certificate = secret_value(secret, reference.get("key", key))
    bundle = stack.enter_context(NamedTemporaryFile(mode="w"))
    bundle.write(certificate)
    bundle.flush()
    return bundle.name, certificate


def create_once(create, *args):
    try:
        return create(*args)
    except ApiException as error:
        if error.status != 409:
            raise
        return None


def configure_vault(settings):
    options = settings.get("vault") or {}
    with cluster_clients() as (k8s_core, objects), ExitStack() as stack:
        endpoint = options.get("endpoint") or "https://vault.nico-system.svc:8200"
        ca_ref = options.get("caSecretRef") or {}
        with progress("Resolving Vault trust bundle"):
            verify, certificate = trust_bundle(
                stack, k8s_core, ca_ref, SITE_NAMESPACE, "vault-tls", "ca.crt",
            )
        credential_ref = options.get("bootstrapCredentialSecretRef") or {}
        with progress("Resolving Vault bootstrap credential"):
            credential = referenced_secret(
                k8s_core, credential_ref, SITE_NAMESPACE, "vault-unseal-secret",
            )
            token = secret_value(credential, credential_ref.get("key", "root-token"))
        configure_vault_resources(k8s_core, objects, endpoint.rstrip("/"), verify, certificate, token)


def configure_vault_resources(k8s_core, objects, endpoint, verify, certificate, token):
    def vault(method, path, data=None):
        response = curl(
            method, f"{endpoint}/v1/{path}", json=data, verify=verify,
            headers={"X-Vault-Token": token},
        )
        return response.json() if response.content else {}

    # vault-init:
    # Vault initialization and unseal remain customer steps in the plan. Credential literals are omitted below.
    # @echo "=== Initializing Vault (one-time) ===" && \
    # NS=nico-system && \
    # V=vault-0 && \
    # echo "Waiting for Vault pod..." && \
    # oc wait --for=condition=Ready pod/$$V -n $$NS --timeout=300s && \
    # if oc exec $$V -n $$NS -- vault status -tls-skip-verify -format=json 2>/dev/null | grep -q '"initialized".*true'; then \
    # 	echo "Vault already initialized" && \
    # 	if oc exec $$V -n $$NS -- vault status -tls-skip-verify -format=json 2>/dev/null | grep -q '"sealed".*true'; then \
    # 		echo "Unsealing..." && \
    # 		UK=$$(oc get secret vault-unseal-secret -n $$NS -o jsonpath='{.data.unseal-key}' | base64 -d) && \
    # 		oc exec $$V -n $$NS -- vault operator unseal -tls-skip-verify "$$UK"; \
    # 	fi && \
    # 	RT=$$(oc get secret vault-unseal-secret -n $$NS -o jsonpath='{.data.root-token}' | base64 -d); \
    # else \
    # 	echo "Initializing Vault..." && \
    # 	INIT=$$(oc exec $$V -n $$NS -- vault operator init -tls-skip-verify -key-shares=1 -key-threshold=1 -format=json) && \
    # 	UK=$$(echo "$$INIT" | python3 -c "import json,sys; print(json.load(sys.stdin)['unseal_keys_b64'][0])") && \
    # 	RT=$$(echo "$$INIT" | python3 -c "import json,sys; print(json.load(sys.stdin)['root_token'])") && \
    # 	echo "Unsealing..." && \
    # 	oc exec $$V -n $$NS -- vault operator unseal -tls-skip-verify "$$UK" && \
    # 	oc create secret generic vault-unseal-secret -n $$NS \
    # 		--from-literal=unseal-key="$$UK" --from-literal=root-token="$$RT" --from-literal=token="$$RT" \
    # 		--dry-run=client -o yaml | oc apply -f - && \
    # 	echo "Restarting Vault for postStart auto-unseal..." && \
    # 	oc delete pod $$V -n $$NS && sleep 10 && \
    # 	until oc exec $$V -n $$NS -- vault status -tls-skip-verify -format=json 2>/dev/null | grep -q '"sealed".*false'; do sleep 5; done; \
    # fi && \
    # echo "Unsealing all Raft replicas..." && \
    # UK=$$(oc get secret vault-unseal-secret -n $$NS -o jsonpath='{.data.unseal-key}' | base64 -d) && \
    # for pod in $$(oc get pods -n $$NS -l app.kubernetes.io/name=vault -o jsonpath='{.items[*].metadata.name}'); do \
    # 	if oc exec $$pod -n $$NS -- vault status -tls-skip-verify -format=json 2>/dev/null | grep -q '"sealed".*true'; then \
    # 		echo "Unsealing $$pod..." && \
    # 		oc exec $$pod -n $$NS -- vault operator unseal -tls-skip-verify "$$UK" >/dev/null; \
    # 	fi; \
    # done && \
    with progress(f"Checking that Vault is initialized and unsealed at {endpoint}"):
        status = vault("GET", "sys/seal-status")
        if not status.get("initialized") or status.get("sealed"):
            raise RuntimeError("Initialize and unseal Vault before running configure-vault")

    # echo "=== Configuring Vault ===" && \
    # oc exec $$V -n $$NS -- sh -c "export VAULT_TOKEN=$$RT VAULT_SKIP_VERIFY=true && \
    # 	vault secrets enable -path=secrets kv-v2 2>/dev/null || true && \
    # 	printf '{\"UsernamePassword\":{\"username\":\"root\",\"password\":\"<CUSTOMER_PASSWORD>\"}}' | vault kv put secrets/machines/all_dpus/factory_default/bmc-metadata-items/root - && \
    # 	printf '{\"UsernamePassword\":{\"username\":\"\",\"password\":\"<CUSTOMER_PASSWORD>\"}}' | vault kv put secrets/machines/all_dpus/factory_default/uefi-metadata-items/auth - && \
    # 	printf '{\"UsernamePassword\":{\"username\":\"root\",\"password\":\"<CUSTOMER_PASSWORD>\"}}' | vault kv put secrets/machines/bmc/site/root - && \
    # 	printf '{\"UsernamePassword\":{\"username\":\"\",\"password\":\"<CUSTOMER_PASSWORD>\"}}' | vault kv put secrets/machines/all_dpus/site_default/uefi-metadata-items/auth - && \
    # 	printf '{\"UsernamePassword\":{\"username\":\"\",\"password\":\"<CUSTOMER_PASSWORD>\"}}' | vault kv put secrets/machines/all_hosts/site_default/uefi-metadata-items/auth - && \
    # 	vault secrets enable -path=nicoca pki 2>/dev/null || true && \
    # 	vault secrets tune -max-lease-ttl=87600h nicoca" && \
    with progress("Ensuring Vault KV v2 and PKI mounts exist"):
        mounts = vault("GET", "sys/mounts")["data"]
        for name, kind, options in (
            ("secrets", "kv", {"version": "2"}), ("nicoca", "pki", {}),
        ):
            installed = mounts.get(f"{name}/")
            if installed is None:
                vault("POST", f"sys/mounts/{name}", {"type": kind, "options": options})
            elif installed["type"] != kind or (options and (installed.get("options") or {}).get("version") != "2"):
                raise RuntimeError(f"Vault mount {name} has an unexpected type or version")
        vault("POST", "sys/mounts/nicoca/tune", {"max_lease_ttl": "87600h"})

    # echo "Importing CA into Vault PKI..." && \
    # CA_CERT=$$(oc get secret nico-root-ca-secret -n cert-manager -o jsonpath='{.data.tls\.crt}' | base64 -d) && \
    # CA_KEY=$$(oc get secret nico-root-ca-secret -n cert-manager -o jsonpath='{.data.tls\.key}' | base64 -d) && \
    # echo "$$CA_CERT" > /tmp/vault-ca-bundle.pem && echo "$$CA_KEY" >> /tmp/vault-ca-bundle.pem && \
    # _VBUNDLE=$$(mktemp) && umask 077 && \
    # echo "$$CA_CERT" > $$_VBUNDLE && echo "$$CA_KEY" >> $$_VBUNDLE && \
    # { oc cp $$_VBUNDLE $$NS/$$V:/tmp/ca-bundle.pem -c vault; _cp=$$?; rm -f $$_VBUNDLE; [ $$_cp -eq 0 ]; } && \
    # oc exec $$V -n $$NS -- sh -c "export VAULT_TOKEN=$$RT VAULT_SKIP_VERIFY=true && \
    # 	vault write nicoca/config/ca pem_bundle=@/tmp/ca-bundle.pem && \
    # 	vault write nicoca/roles/nico-cluster allow_any_name=true allowed_uri_sans='spiffe://*' max_ttl=720h ttl=720h key_type=ec key_bits=256 require_cn=false use_csr_common_name=true && \
    # 	vault write nicoca/roles/nico-cli-client allow_any_name=true enforce_hostnames=false client_flag=true server_flag=false max_ttl=24h ttl=1h key_type=ec key_bits=256 ou=nico-cli-client && \
    # 	vault auth enable kubernetes 2>/dev/null || true && \
    # 	vault write auth/kubernetes/config kubernetes_host=https://\$$KUBERNETES_SERVICE_HOST:\$$KUBERNETES_SERVICE_PORT && \
    # 	echo 'path \"nicoca/sign/nico-cluster\" { capabilities = [\"create\", \"update\"] }' | vault policy write cert-manager-nico-policy - && \
    # 	vault write auth/kubernetes/role/cert-manager-nico-issuer bound_service_account_names=cert-manager-vault-nicoca-issuer bound_service_account_namespaces=cert-manager policies=cert-manager-nico-policy ttl=1h && \
    # 	echo 'path \"nicoca*\" { capabilities = [\"read\", \"list\"] } path \"nicoca/sign/nico-cluster\" { capabilities = [\"create\", \"update\"] } path \"nicoca/issue/nico-cluster\" { capabilities = [\"create\", \"update\"] } path \"secrets/data/*\" { capabilities = [\"read\", \"list\"] } path \"secrets/data/machines*\" { capabilities = [\"create\", \"read\", \"patch\", \"list\", \"update\", \"delete\"] } path \"secrets/data/machines/*\" { capabilities = [\"create\", \"read\", \"patch\", \"list\", \"update\", \"delete\"] } path \"secrets/metadata/machines/*\" { capabilities = [\"delete\"] } path \"secrets/destroy/machines/*\" { capabilities = [\"delete\"] } path \"secrets/data/ufm/*\" { capabilities = [\"create\", \"read\", \"patch\", \"list\", \"update\", \"delete\"] } path \"secrets/data/nmxm/*\" { capabilities = [\"create\", \"read\", \"patch\", \"list\", \"update\", \"delete\"] } path \"secrets/data/bgp/*\" { capabilities = [\"create\", \"read\", \"patch\", \"list\", \"update\", \"delete\"] }' | vault policy write nico-vault-policy - && \
    # 	vault write auth/kubernetes/role/nico-api bound_service_account_names=nico-api bound_service_account_namespaces=nico-system policies=nico-vault-policy ttl=1h && \
    # 	vault auth enable approle 2>/dev/null || true && \
    # 	vault write auth/approle/role/nico token_policies=nico-vault-policy token_ttl=1h token_max_ttl=4h" && \
    with progress("Configuring Vault PKI, Kubernetes authentication, and AppRole"):
        ca = oc_get_secrets(k8s_core, "cert-manager", "nico-root-ca-secret")
        try:
            issuers = vault("LIST", "nicoca/issuers").get("data", {}).get("keys", [])
        except requests.HTTPError as error:
            if error.response.status_code != 404:
                raise
            issuers = []
        if not issuers:
            vault("POST", "nicoca/config/ca", {
                "pem_bundle": secret_value(ca, "tls.crt") + "\n" + secret_value(ca, "tls.key"),
            })
        vault("POST", "nicoca/roles/nico-cluster", {
            "allow_any_name": True, "allowed_uri_sans": ["spiffe://*"],
            "max_ttl": "720h", "ttl": "720h", "key_type": "ec", "key_bits": 256,
            "require_cn": False, "use_csr_common_name": True,
        })
        vault("POST", "nicoca/roles/nico-cli-client", {
            "allow_any_name": True, "enforce_hostnames": False, "client_flag": True,
            "server_flag": False, "max_ttl": "24h", "ttl": "1h", "key_type": "ec",
            "key_bits": 256, "ou": ["nico-cli-client"],
        })
        auth = vault("GET", "sys/auth")["data"]
        for method in ("kubernetes", "approle"):
            if f"{method}/" not in auth:
                vault("POST", f"sys/auth/{method}", {"type": method})
        vault("POST", "auth/kubernetes/config", {"kubernetes_host": "https://kubernetes.default.svc"})
        vault("PUT", "sys/policies/acl/cert-manager-nico-policy", {
            "policy": 'path "nicoca/sign/nico-cluster" { capabilities = ["create", "update"] }',
        })
        vault("PUT", "sys/policies/acl/nico-vault-policy", {
            "policy": """
path "nicoca*" { capabilities = ["read", "list"] }
path "nicoca/sign/nico-cluster" { capabilities = ["create", "update"] }
path "nicoca/issue/nico-cluster" { capabilities = ["create", "update"] }
path "secrets/data/*" { capabilities = ["read", "list"] }
path "secrets/data/machines*" { capabilities = ["create", "read", "patch", "list", "update", "delete"] }
path "secrets/data/machines/*" { capabilities = ["create", "read", "patch", "list", "update", "delete"] }
path "secrets/metadata/machines/*" { capabilities = ["delete"] }
path "secrets/destroy/machines/*" { capabilities = ["delete"] }
path "secrets/data/ufm/*" { capabilities = ["create", "read", "patch", "list", "update", "delete"] }
path "secrets/data/nmxm/*" { capabilities = ["create", "read", "patch", "list", "update", "delete"] }
path "secrets/data/bgp/*" { capabilities = ["create", "read", "patch", "list", "update", "delete"] }
""",
        })
        for role, service_account, namespace, policy in (
            ("cert-manager-nico-issuer", "cert-manager-vault-nicoca-issuer", "cert-manager", "cert-manager-nico-policy"),
            ("nico-api", "nico-api", SITE_NAMESPACE, "nico-vault-policy"),
        ):
            vault("POST", f"auth/kubernetes/role/{role}", {
                "bound_service_account_names": [service_account],
                "bound_service_account_namespaces": [namespace],
                "token_policies": [policy], "token_ttl": "1h",
            })
        vault("POST", "auth/approle/role/nico", {
            "token_policies": ["nico-vault-policy"], "token_ttl": "1h", "token_max_ttl": "4h",
        })

    # echo "Creating AppRole credentials..." && \
    # ROLE_ID=$$(oc exec $$V -n $$NS -- sh -c "export VAULT_TOKEN=$$RT VAULT_SKIP_VERIFY=true; vault read -field=role_id auth/approle/role/nico/role-id") && \
    # SECRET_ID=$$(oc exec $$V -n $$NS -- sh -c "export VAULT_TOKEN=$$RT VAULT_SKIP_VERIFY=true; vault write -f -field=secret_id auth/approle/role/nico/secret-id") && \
    # oc patch secret nico-vault-approle-tokens -n $$NS --type=merge \
    # 	-p "{\"stringData\":{\"VAULT_ROLE_ID\":\"$$ROLE_ID\",\"VAULT_SECRET_ID\":\"$$SECRET_ID\"}}" && \
    with progress("Ensuring the NICo Vault AppRole Secret contains credentials"):
        approle = oc_get_secrets(k8s_core, SITE_NAMESPACE, "nico-vault-approle-tokens")
        existing = approle.data or {}
        if not (existing.get("VAULT_ROLE_ID") and existing.get("VAULT_SECRET_ID")):
            role_id = vault("GET", "auth/approle/role/nico/role-id")["data"]["role_id"]
            secret_id = vault("POST", "auth/approle/role/nico/secret-id")["data"]["secret_id"]
            k8s_core.patch_namespaced_secret("nico-vault-approle-tokens", SITE_NAMESPACE, {
                "metadata": {"resourceVersion": approle.metadata.resource_version},
                "stringData": {"VAULT_ROLE_ID": role_id, "VAULT_SECRET_ID": secret_id},
            })

    # echo "Creating Flow PSM/NSM tokens..." && \
    # PSM_TOKEN=$$(oc exec $$V -n $$NS -- sh -c "export VAULT_TOKEN=$$RT VAULT_SKIP_VERIFY=true; \
    # 	echo 'path \"secrets/data/psm/*\" { capabilities = [\"create\",\"read\",\"update\",\"delete\",\"list\"] } path \"secrets/metadata/psm/*\" { capabilities = [\"read\",\"list\",\"delete\"] } path \"nicoca/sign/nico-cluster\" { capabilities = [\"create\",\"update\"] }' | vault policy write psm-vault-policy - >/dev/null && \
    # 	vault token create -orphan -policy=psm-vault-policy -period=24h -field=token") && \
    # NSM_TOKEN=$$(oc exec $$V -n $$NS -- sh -c "export VAULT_TOKEN=$$RT VAULT_SKIP_VERIFY=true; \
    # 	echo 'path \"secrets/data/nsm/*\" { capabilities = [\"create\",\"read\",\"update\",\"delete\",\"list\"] } path \"secrets/metadata/nsm/*\" { capabilities = [\"read\",\"list\",\"delete\"] } path \"nicoca/sign/nico-cluster\" { capabilities = [\"create\",\"update\"] }' | vault policy write nsm-vault-policy - >/dev/null && \
    # 	vault token create -orphan -policy=nsm-vault-policy -period=24h -field=token") && \
    # oc create secret generic psm-vault-token -n $$NS --from-literal=token="$$PSM_TOKEN" --dry-run=client -o yaml | oc apply -f - && \
    # oc create secret generic nsm-vault-token -n $$NS --from-literal=token="$$NSM_TOKEN" --dry-run=client -o yaml | oc apply -f - && \
    with progress("Ensuring Flow policies and token Secrets exist"):
        for component in ("psm", "nsm"):
            policy_name = f"{component}-vault-policy"
            policy = f'''
path "secrets/data/{component}/*" {{ capabilities = ["create", "read", "update", "delete", "list"] }}
path "secrets/metadata/{component}/*" {{ capabilities = ["read", "list", "delete"] }}
path "nicoca/sign/nico-cluster" {{ capabilities = ["create", "update"] }}
'''
            vault("PUT", f"sys/policies/acl/{policy_name}", {"policy": policy})
            secret_name = f"{component}-vault-token"
            if optional_resource(oc_get_secrets, k8s_core, SITE_NAMESPACE, secret_name) is None:
                result = vault("POST", "auth/token/create-orphan", {
                    "policies": [policy_name], "period": "24h",
                })
                token_created = result["auth"]["client_token"]
                if create_once(oc_create_secrets, k8s_core, SITE_NAMESPACE, secret_name, {"token": token_created}) is None:
                    vault("POST", "auth/token/revoke", {"token": token_created})

    # echo "Creating cert-manager Vault SA and ClusterIssuer..." && \
    # oc create sa cert-manager-vault-nicoca-issuer -n cert-manager --dry-run=client -o yaml | oc apply -f - && \
    # echo '{"apiVersion":"v1","kind":"Secret","metadata":{"name":"vault-nicoca-issuer-token","namespace":"cert-manager","annotations":{"kubernetes.io/service-account.name":"cert-manager-vault-nicoca-issuer"}},"type":"kubernetes.io/service-account-token"}' | oc apply -f - && \
    # CA_B64=$$(oc get secret nico-root-ca-secret -n cert-manager -o jsonpath='{.data.ca\.crt}') && \
    # echo "{\"apiVersion\":\"cert-manager.io/v1\",\"kind\":\"ClusterIssuer\",\"metadata\":{\"name\":\"vault-nico-issuer\"},\"spec\":{\"vault\":{\"path\":\"nicoca/sign/nico-cluster\",\"server\":\"https://vault.nico-system.svc:8200\",\"caBundle\":\"$$CA_B64\",\"auth\":{\"kubernetes\":{\"role\":\"cert-manager-nico-issuer\",\"mountPath\":\"/v1/auth/kubernetes\",\"secretRef\":{\"name\":\"vault-nicoca-issuer-token\",\"key\":\"token\"}}}}}}" | oc apply -f - && \
    # echo "=== Vault fully configured ==="
    with progress("Applying the Vault ClusterIssuer and waiting for readiness"):
        namespace = "cert-manager"
        account = "cert-manager-vault-nicoca-issuer"
        secret_name = "vault-nicoca-issuer-token"
        issuer_name = "vault-nico-issuer"
        create_once(k8s_core.create_namespaced_service_account, namespace, client.V1ServiceAccount(
            metadata=client.V1ObjectMeta(name=account),
        ))
        create_once(k8s_core.create_namespaced_secret, namespace, client.V1Secret(
            metadata=client.V1ObjectMeta(name=secret_name, annotations={
                "kubernetes.io/service-account.name": account,
            }),
            type="kubernetes.io/service-account-token",
        ))
        issuer_body = {
            "apiVersion": "cert-manager.io/v1",
            "kind": "ClusterIssuer",
            "metadata": {"name": issuer_name},
            "spec": {"vault": {
                "path": "nicoca/sign/nico-cluster", "server": endpoint,
                "caBundle": b64encode(certificate.encode()).decode(),
                "auth": {"kubernetes": {
                    "role": "cert-manager-nico-issuer", "mountPath": "/v1/auth/kubernetes",
                    "secretRef": {"name": secret_name, "key": "token"},
                }},
            }},
        }
        issuer_api = ("cert-manager.io", "v1", "clusterissuers")
        if create_once(objects.create_cluster_custom_object, *issuer_api, issuer_body) is None:
            objects.patch_cluster_custom_object(*issuer_api, issuer_name, issuer_body)
        deadline = monotonic() + 180
        while monotonic() < deadline:
            issuer = objects.get_cluster_custom_object(
                "cert-manager.io", "v1", "clusterissuers", issuer_name,
            )
            if any(c["type"] == "Ready" and c["status"] == "True"
                   for c in issuer.get("status", {}).get("conditions", [])):
                return
            sleep(5)
        raise RuntimeError(f"ClusterIssuer {issuer_name} did not become Ready")



def ensure_console_key(settings):
    # ensure-ssh-host-key:
    # @oc get secret ssh-host-key -n nico-system >/dev/null 2>&1 || ( \
    # 	TMPDIR=$$(mktemp -d) && \
    # 	trap "rm -rf $$TMPDIR" EXIT && \
    # 	ssh-keygen -t ed25519 -N "" -f "$$TMPDIR/ssh_host_ed25519_key" -q && \
    # 	oc create namespace nico-system --dry-run=client -o yaml | oc apply -f - && \
    # 	oc create secret generic ssh-host-key -n nico-system \
    # 		--from-file=ssh_host_ed25519_key="$$TMPDIR/ssh_host_ed25519_key" \
    # 		--from-file=ssh_host_ed25519_key_pub="$$TMPDIR/ssh_host_ed25519_key.pub" \
    # )
    with cluster_clients() as (k8s_core, _):
        with progress(f"Checking for the installed SSH host key in {SITE_NAMESPACE}/ssh-host-key"):
            if optional_resource(oc_get_secrets, k8s_core, SITE_NAMESPACE, "ssh-host-key") is not None:
                return
        with progress(f"Generating an Ed25519 host key in {SITE_NAMESPACE}/ssh-host-key"):
            key = Ed25519PrivateKey.generate()
            create_once(oc_create_secrets, k8s_core, SITE_NAMESPACE, "ssh-host-key", {
                "ssh_host_ed25519_key": key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                    serialization.NoEncryption(),
                ).decode(),
                "ssh_host_ed25519_key_pub": key.public_key().public_bytes(
                    serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH,
                ).decode() + "\n",
            })



def register_site(settings):
    options = settings.get("registration") or {}
    name = options.get("siteName")
    site_id = str(UUID(options["siteId"])) if options.get("siteId") else None
    if not (name or site_id):
        raise ValueError("Set registration.siteName or registration.siteId")
    with cluster_clients() as (k8s_core, objects), ExitStack() as stack:
        with progress("Checking the existing site registration"):
            existing = optional_resource(oc_get_secrets, k8s_core, SITE_NAMESPACE, "site-registration")
            if site_id and not name:
                # The legacy SITE_ID path lets the agent chart obtain registration data.
                if existing is not None and secret_value(existing, "site-uuid") != site_id:
                    raise RuntimeError("The existing registration Secret belongs to a different site")
                return

        cloud = options.get("cloud") or {}
        api_url = cloud.get("apiURL") or route_url(objects, "nico-rest", "nico-rest-api")
        token_url = cloud.get("tokenURL") or (
            route_url(objects, "rhbk-operator", "keycloak") + "/realms/nico/protocol/openid-connect/token"
        )
        credential_ref = cloud.get("credentialSecretRef") or {}
        with progress("Reading the Keycloak client credential Secret"):
            credential = referenced_secret(k8s_core, credential_ref, "nico-rest", "keycloak-client-secret")
            client_id = (
                secret_value(credential, credential_ref["clientIdKey"])
                if credential_ref.get("clientIdKey") else "ncx-service"
            )
            client_secret = secret_value(
                credential, credential_ref.get("clientSecretKey", "keycloak-client-secret"),
            )
        ca_ref = cloud.get("caSecretRef") or {}
        verify = True
        if ca_ref:
            # nico-roots is the site profile's ESO-synced copy of cert-manager/nico-root-ca-secret's
            # public certificate (no private key), kept fresh locally so bootstrap doesn't need
            # cross-namespace access into cert-manager for anything that only needs to trust the CA.
            with progress("Reading the NICo API CA Secret"):
                verify, _ = trust_bundle(
                    stack, k8s_core, ca_ref, SITE_NAMESPACE, "nico-roots", "ca.crt",
                )
        manager_ca_ref = cloud.get("credentialsCASecretRef") or {}
        with progress("Reading the site manager CA Secret"):
            ca = referenced_secret(k8s_core, manager_ca_ref, SITE_NAMESPACE, "nico-roots")
            certificate = secret_value(ca, manager_ca_ref.get("key", "ca.crt"))

        return register_named_site(
            k8s_core, options, cloud, name, site_id, existing,
            api_url, token_url, client_id, client_secret, verify, certificate,
        )


def register_named_site(
    k8s_core, options, cloud, name, site_id, existing,
    api_url, token_url, client_id, client_secret, verify, certificate,
):
    # deploy-site-agent:
    # Only the registration portion is shown. Helm installs the agent separately.
    # @SITE_ID_VAL="$(SITE_ID)"; \
    # if [ -z "$$SITE_ID_VAL" ]; then \
    # 	echo "=== Acquiring service-account token ===" && \
    # 	_ADMIN_USER=$$(oc get secret keycloak-admin-secret -n rhbk-operator \
    # 		-o jsonpath='{.data.username}' | base64 -d) && \
    # 	_ADMIN_PASS=$$(oc get secret keycloak-admin-secret -n rhbk-operator \
    # 		-o jsonpath='{.data.password}' | base64 -d) && \
    # 	_ADMIN_TOKEN="" && \
    # 	for attempt in $$(seq 1 30); do \
    # 		_ADMIN_TOKEN=$$(curl -sk -X POST "$(KC_URL)/realms/master/protocol/openid-connect/token" \
    # 			-d grant_type=password -d client_id=admin-cli \
    # 			-d "username=$$_ADMIN_USER" -d "password=$$_ADMIN_PASS" | jq -r '.access_token // empty') && \
    # 		if [ -n "$$_ADMIN_TOKEN" ] && [ "$$_ADMIN_TOKEN" != null ]; then break; fi && \
    # 		echo "Waiting for Keycloak master realm... ($$attempt/30)" && \
    # 		sleep 5; \
    # 	done && \
    # 	{ [ -n "$$_ADMIN_TOKEN" ] && [ "$$_ADMIN_TOKEN" != null ] || { echo "ERROR: failed to acquire Keycloak admin token"; exit 1; }; } && \
    # 	_CLIENT_UUID=$$(curl -sk -H "Authorization: Bearer $$_ADMIN_TOKEN" \
    # 		"$(KC_URL)/admin/realms/nico/clients?clientId=ncx-service" | jq -r '.[0].id') && \
    # 	_CLIENT_SECRET=$$(curl -sk -H "Authorization: Bearer $$_ADMIN_TOKEN" \
    # 		"$(KC_URL)/admin/realms/nico/clients/$$_CLIENT_UUID" | jq -r .secret) && \
    # 	TOKEN=$$(curl -sk -X POST "$(KC_URL)/realms/nico/protocol/openid-connect/token" \
    # 		--data-urlencode "grant_type=client_credentials" \
    # 		--data-urlencode "client_id=ncx-service" \
    # 		--data-urlencode "client_secret=$$_CLIENT_SECRET" | jq -r .access_token) && \
    # 	{ [ -n "$$TOKEN" ] && [ "$$TOKEN" != null ] || { echo "ERROR: failed to acquire token"; exit 1; }; } && \
    with progress(f"Requesting a cloud registration token for client {client_id}"):
        token = curl("POST", token_url, verify=verify, data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }).json().get("access_token")
        if not token:
            raise RuntimeError("Keycloak did not issue a registration token")
    headers = {"Authorization": f"Bearer {token}"}
    organization = quote(cloud.get("org", "ncx"), safe="")
    sites_url = f"{api_url.rstrip('/')}/v2/org/{organization}/nico/site"

    # 	echo "=== Site: $(SITE_NAME) ===" && \
    # 	_SITE_HTTP=$$(curl -sk -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $$TOKEN" \
    # 		-H "Content-Type: application/json" \
    # 		-d "{\"name\":\"$(SITE_NAME)\",\"description\":\"$(SITE_DESCRIPTION)\"}" \
    # 		"$(API_URL)/v2/org/ncx/nico/site") && \
    # 	if [ "$$_SITE_HTTP" = "200" ] || [ "$$_SITE_HTTP" = "201" ]; then echo "  -> created new site"; \
    # 	elif [ "$$_SITE_HTTP" = "409" ]; then echo "  -> site already exists, reusing"; \
    # 	else echo "  -> WARNING: unexpected HTTP $$_SITE_HTTP from create (continuing via lookup)"; fi && \
    with progress(f"Looking up site {name} in the NICo cloud"):
        sites = curl("GET", sites_url, headers=headers, verify=verify).json()
        if not any(site.get("name") == name for site in sites):
            if existing is not None or site_id is not None:
                raise RuntimeError(f"Could not confirm the existing registration belongs to site {name}")
            curl(
                "POST", sites_url, headers=headers, verify=verify, allowed_statuses=(409,),
                json={"name": name, "description": options.get("description", "Managed by Helm")},
            )
            sites = curl("GET", sites_url, headers=headers, verify=verify).json()

    # 	SITE_JSON=$$(curl -sk -H "Authorization: Bearer $$TOKEN" "$(API_URL)/v2/org/ncx/nico/site") && \
    # 	SITE_ID_VAL=$$(echo "$$SITE_JSON" | python3 -c "import json,sys; m=[s for s in json.load(sys.stdin) if s.get('name')=='$(SITE_NAME)']; print(m[0]['id'] if m else '')") && \
    # 	OTP=$$(echo "$$SITE_JSON" | python3 -c "import json,sys; m=[s for s in json.load(sys.stdin) if s.get('name')=='$(SITE_NAME)']; print((m[0].get('registrationToken') or '') if m else '')") && \
    # 	{ [ -n "$$SITE_ID_VAL" ] || { echo 'ERROR: cannot resolve site id for $(SITE_NAME)'; exit 1; }; } && \
    # 	echo "Site ID: $$SITE_ID_VAL" && \

    with progress(f"Resolving the registration UUID for site {name}"):
        matches = [site for site in sites if site.get("name") == name]
        if len(matches) != 1:
            raise RuntimeError(f"Expected exactly one registration for site {name}")
        site = matches[0]
        resolved_id = str(UUID(site["id"]))
        if site_id is not None and resolved_id != site_id:
            raise RuntimeError("registration.siteName and registration.siteId identify different sites")

    # 	oc create namespace nico-system 2>/dev/null || true && \
    # 	if oc get secret site-registration -n nico-system >/dev/null 2>&1; then \
    # 		echo "  -> site-registration secret already exists, keeping it (delete it to re-register)"; \
    # 	else \
    # 		{ [ -n "$$OTP" ] || { echo 'ERROR: no registrationToken for $(SITE_NAME) (already paired? delete the site-registration secret only if you intend to re-register)'; exit 1; }; } && \
    # 		CA_CERT=$$(oc get secret nico-root-ca-secret -n cert-manager \
    # 			-o jsonpath='{.data.ca\.crt}' | base64 -d) && \
    # 		oc create secret generic site-registration -n nico-system \
    # 			--from-literal=site-uuid="$$SITE_ID_VAL" \
    # 			--from-literal=otp="$$OTP" \
    # 			--from-literal=creds-url=https://nico-rest-site-manager.nico-rest:8100/v1/sitecreds \
    # 			--from-literal=cacert="$$CA_CERT"; \
    # 	fi; \
    # fi
    with progress(f"Ensuring {SITE_NAMESPACE}/site-registration exists for site {resolved_id}"):
        if existing is None:
            otp = site.get("registrationToken")
            if not otp:
                raise RuntimeError("No registration token is available. Reuse the existing registration or recover it in NICo.")
            existing = create_once(oc_create_secrets, k8s_core, SITE_NAMESPACE, "site-registration", {
                "site-uuid": resolved_id,
                "otp": otp,
                "creds-url": cloud.get("credentialsURL", "https://nico-rest-site-manager.nico-rest:8100/v1/sitecreds"),
                "cacert": certificate,
            })
            if existing is None:
                existing = oc_get_secrets(k8s_core, SITE_NAMESPACE, "site-registration")
        if secret_value(existing, "site-uuid") != resolved_id:
            raise RuntimeError("The existing registration Secret belongs to a different site")



def verify_agent(settings):
    pod_name = "nico-rest-site-agent-0"
    certificates = [
        "sh", "-c",
        "test -s /etc/temporal-certs/client/tls.crt && "
        "test -s /etc/temporal-certs/client/tls.key",
    ]
    with cluster_clients() as (k8s_core, _):
        with progress(f"Waiting for the Temporal certificates in {SITE_NAMESPACE}/{pod_name}"):
            deadline = monotonic() + 180
            while True:
                try:
                    oc_exec(k8s_core, SITE_NAMESPACE, pod_name, certificates)
                    break
                except CalledProcessError as error:
                    if error.returncode != 1:
                        raise
                if monotonic() >= deadline:
                    raise RuntimeError("Temporal certificate files did not become available")
                sleep(5)

        with progress(f"Waiting for the Temporal worker in {SITE_NAMESPACE}/{pod_name}"):
            deadline = monotonic() + 60
            while True:
                logs = k8s_core.read_namespaced_pod_log(pod_name, SITE_NAMESPACE)
                for line in logs.splitlines():
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and (entry.get("msg") or entry.get("message")) == "Started Worker":
                        return
                if monotonic() >= deadline:
                    raise RuntimeError("Temporal worker did not start after certificate projection")
                sleep(5)


def validate_settings(config):
    """Validate the site bootstrap YAML before contacting the cluster."""
    secret_ref = {"name": str, "namespace": str, "key": str}
    schema = {
        "schemaVersion": int,
        "vault": {
            "endpoint": str,
            "caSecretRef": secret_ref,
            "bootstrapCredentialSecretRef": secret_ref,
        },
        "registration": {
            "siteName": str,
            "siteId": str,
            "description": str,
            "cloud": {
                "apiURL": str,
                "tokenURL": str,
                "credentialSecretRef": {
                    "name": str, "namespace": str, "clientIdKey": str, "clientSecretKey": str,
                },
                "caSecretRef": secret_ref,
                "credentialsCASecretRef": secret_ref,
                "credentialsURL": str,
                "org": str,
            },
        },
    }
    validate_schema(config, schema)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    phases = {
        "configure-vault": configure_vault,
        "ensure-console-key": ensure_console_key,
        "register-site": register_site,
        "verify-agent": verify_agent,
    }
    parser.add_argument("phase", choices=phases, help="Site bootstrap phase to run")
    parser.add_argument(
        "--config",
        type=Path,
        help=f"Path to the bootstrap YAML (default: {DEFAULT_CONFIG} for Vault and registration)",
    )
    args = parser.parse_args()

    config = {}
    if args.config is not None or args.phase in {"configure-vault", "register-site"}:
        config_path = args.config or DEFAULT_CONFIG
        with progress(f"Reading bootstrap configuration from {config_path}"):
            try:
                with config_path.open(encoding="utf-8") as config_file:
                    config = yaml.safe_load(config_file)
            except OSError as error:
                parser.error(str(error))
            except yaml.YAMLError:
                parser.error(f"{config_path}: invalid YAML")

        with progress(f"Validating {config_path} against schema version 1"):
            try:
                validate_settings(config)
            except ValueError as error:
                parser.error(f"{config_path}: {error}")

    phases[args.phase](config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
