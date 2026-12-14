#!/usr/bin/env python3
"""Entry point for the NICo cloud bootstrap Job."""

import argparse
from base64 import b64decode
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.parse import quote

# HTTP requests replace curl, the SDK handles Kubernetes API calls,
# and PyYAML handles YAML parsing and serialization.
from kubernetes import client, config as kube_config
import requests
import yaml

from bootstrap_utils import curl, oc_create_ns, oc_create_secrets, oc_exec, oc_get_pods, oc_get_secrets


DEFAULT_CONFIG = Path("/etc/nico/bootstrap/cloud-bootstrap.yaml")


def route_url(routes, reference):
    """Read the assigned HTTPS host from an OpenShift Route."""
    print(f"Reading Route {reference['namespace']}/{reference['name']}")
    route = routes.get_namespaced_custom_object(
        "route.openshift.io", "v1", reference["namespace"], "routes", reference["name"],
    )
    return "https://" + route["spec"]["host"]


def wait_for_keycloak(message, lookup):
    """Retry while Keycloak is starting or importing its realm."""
    for attempt in range(1, 31):
        try:
            result = lookup()
        except (requests.ConnectionError, requests.Timeout):
            result = None
        except requests.HTTPError as error:
            if error.response.status_code not in (404, 502, 503, 504):
                raise
            result = None
        if result:
            return result
        print(f"{message} ({attempt}/30)")
        if attempt < 30:
            sleep(5)
    raise RuntimeError(message)


def bootstrap_cloud(k8s_core, routes, settings, tls_verify):
    print("Resolving cloud bootstrap settings")
    keycloak = settings.get("keycloak") or {}
    admin = keycloak.get("admin") or {}
    service = keycloak.get("service") or {}
    rest = settings.get("api") or {}
    # User-supplied route settings will override the defaults below.
    effective_keycloak_route = {"name": "keycloak", "namespace": "rhbk-operator"}
    effective_keycloak_route.update({k: v for k, v in (keycloak.get("route") or {}).items() if k in ("name", "namespace")})
    rest_route = {"name": "nico-rest-api", "namespace": "nico-rest"}
    rest_route.update({k: v for k, v in (rest.get("route") or {}).items() if k in ("name", "namespace")})
    keycloak_url = (keycloak.get("baseURL") or route_url(routes, effective_keycloak_route)).rstrip("/")
    api_url = (rest.get("baseURL") or route_url(routes, rest_route)).rstrip("/")
    admin_realm = quote(admin.get("realm", "master"), safe="")
    realm = quote(service.get("realm", "nico"), safe="")
    client_id = service.get("clientId", "ncx-service")
    token_path = "/protocol/openid-connect/token"

    # patch-keycloak-route:
    # Verify whether the packaged Route already supplies the CA.
    # @echo "=== Patching Keycloak route with CA certificate ===" && \
    # CA=$$(oc get secret nico-root-ca-secret -n cert-manager \
    # 	-o jsonpath='{.data.tls\.crt}' | base64 -d) && \
    # oc patch route keycloak -n rhbk-operator \
    # 	--type merge -p "$$(jq -n --arg ca "$$CA" '{"spec":{"tls":{"destinationCACertificate":$$ca}}}')"
    if not keycloak.get("baseURL"):
        print(
            f"Patching Route {effective_keycloak_route['namespace']}/{effective_keycloak_route['name']} "
            "using cert-manager/nico-root-ca-secret key tls.crt"
        )
        route_ca = oc_get_secrets(k8s_core, "cert-manager", "nico-root-ca-secret")
        certificate = b64decode(route_ca.data["tls.crt"]).decode("utf-8")
        routes.patch_namespaced_custom_object(
            "route.openshift.io", "v1", effective_keycloak_route["namespace"], "routes",
            effective_keycloak_route["name"],
            {"spec": {"tls": {"destinationCACertificate": certificate}}},
        )
        print("Keycloak route patched")

    # bootstrap-org:
    # @echo "=== Bootstrapping NICo organization ===" && \
    # _ADMIN_USER=$$(oc get secret keycloak-admin-secret -n rhbk-operator \
    # 	-o jsonpath='{.data.username}' | base64 -d) && \
    # _ADMIN_PASS=$$(oc get secret keycloak-admin-secret -n rhbk-operator \
    # 	-o jsonpath='{.data.password}' | base64 -d) && \
    credentials = {
        "namespace": "rhbk-operator",
        "name": "keycloak-admin-secret",
        "usernameKey": "username",
        "passwordKey": "password",
    }
    credentials.update(admin.get("secretRef") or {})
    print(
        f"Reading admin Secret {credentials['namespace']}/{credentials['name']} "
        f"with keys {credentials['usernameKey']} and {credentials['passwordKey']}"
    )
    secret = oc_get_secrets(k8s_core, credentials["namespace"], credentials["name"])
    username = b64decode(secret.data[credentials["usernameKey"]]).decode("utf-8")
    password = b64decode(secret.data[credentials["passwordKey"]]).decode("utf-8")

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
    def get_admin_token():
        response = curl(
            "POST", f"{keycloak_url}/realms/{admin_realm}{token_path}",
            data={
                "grant_type": "password", "client_id": admin.get("clientId", "admin-cli"),
                "username": username, "password": password,
            },
            verify=tls_verify,
        )
        return response.json().get("access_token")

    print(
        f"Requesting Keycloak admin token from {keycloak_url}, "
        f"realm {admin_realm}, client {admin.get('clientId', 'admin-cli')}"
    )
    admin_token = wait_for_keycloak("Waiting for Keycloak admin token", get_admin_token)
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    clients_url = f"{keycloak_url}/admin/realms/{realm}/clients"

    # 	_CLIENT_UUID="" && \
    # 	for attempt in $$(seq 1 30); do \
    # 		_CLIENTS_JSON=$$(curl -sk -H "Authorization: Bearer $$_ADMIN_TOKEN" \
    # 			"$(KC_URL)/admin/realms/nico/clients?clientId=ncx-service") && \
    # 		_CLIENT_UUID=$$(printf '%s' "$$_CLIENTS_JSON" | jq -r 'if type == "array" and length > 0 then .[0].id else empty end') && \
    # 		if [ -n "$$_CLIENT_UUID" ]; then break; fi && \
    # 		echo "Waiting for Keycloak nico realm and ncx-service client... ($$attempt/30)" && \
    # 		sleep 5; \
    # 	done && \
    # 	[ -n "$$_CLIENT_UUID" ] || { echo "ERROR: Keycloak nico realm or ncx-service client is unavailable"; exit 1; } && \
    def get_client_id():
        response = curl(
            "GET", clients_url, headers=admin_headers, params={"clientId": client_id},
            verify=tls_verify,
        )
        return next(
            (item["id"] for item in response.json() if item.get("clientId") == client_id),
            None,
        )

    print(f"Looking up Keycloak client {client_id} at {clients_url}")
    client_uuid = wait_for_keycloak("Waiting for Keycloak service client", get_client_id)

    # _CLIENT_SECRET=$$(curl -sk -H "Authorization: Bearer $$_ADMIN_TOKEN" \
    # 	"$(KC_URL)/admin/realms/nico/clients/$$_CLIENT_UUID" | jq -r .secret) && \
    # TOKEN=$$(curl -sk -X POST "$(KC_URL)/realms/nico/protocol/openid-connect/token" \
    # 	--data-urlencode "grant_type=client_credentials" \
    # 	--data-urlencode "client_id=ncx-service" \
    # 	--data-urlencode "client_secret=$$_CLIENT_SECRET" \
    # 	| jq -r .access_token) && \
    # { [ -n "$$TOKEN" ] && [ "$$TOKEN" != null ] || { echo "ERROR: failed to acquire token"; exit 1; }; } && \
    print(f"Reading credentials for Keycloak client {client_id}, ID {client_uuid}")
    client_details = curl(
        "GET", f"{clients_url}/{quote(client_uuid, safe='')}",
        headers=admin_headers, verify=tls_verify,
    ).json()
    client_secret = client_details.get("secret")
    if not client_secret:
        raise RuntimeError("Keycloak service client credential is unavailable")

    print(f"Requesting service token from {keycloak_url}, realm {realm}, client {client_id}")
    token = curl(
        "POST", f"{keycloak_url}/realms/{realm}{token_path}",
        data={
            "grant_type": "client_credentials", "client_id": client_id,
            "client_secret": client_secret,
        },
        verify=tls_verify,
    ).json().get("access_token")
    if not token:
        raise RuntimeError("Failed to acquire NICo service token")

    # curl -sk -H "Authorization: Bearer $$TOKEN" \
    # 	"$(API_URL)/v2/org/ncx/nico/infrastructure-provider/current" | jq . && \
    # curl -sk -H "Authorization: Bearer $$TOKEN" \
    # 	"$(API_URL)/v2/org/ncx/nico/tenant/current" | jq .
    # @echo "=== Organization bootstrapped ==="
    headers = {"Authorization": f"Bearer {token}"}
    organization = quote(rest.get("org", "ncx"), safe="")
    for resource in ("infrastructure-provider", "tenant"):
        url = f"{api_url}/v2/org/{organization}/nico/{resource}/current"
        print(f"Calling NICo {resource} endpoint at {url}")
        curl(
            "GET", url,
            headers=headers, verify=tls_verify,
        ).json()
    print("Organization bootstrapped")


def validate_settings(config):
    """Validate the cloud bootstrap YAML before contacting the cluster."""
    if not isinstance(config, dict):
        raise ValueError("expected a YAML mapping")
    version = config.get("schemaVersion")
    if type(version) is not int or version != 1:
        raise ValueError("schemaVersion must be 1")

    route_fields = {"name": str, "namespace": str}
    identity_fields = {"realm": str, "clientId": str}
    schema = {
        "schemaVersion": int,
        "keycloak": {
            "baseURL": str,
            "route": route_fields,
            "admin": {
                **identity_fields,
                "secretRef": {
                    **route_fields, "usernameKey": str, "passwordKey": str,
                },
            },
            "service": identity_fields,
        },
        "api": {"baseURL": str, "route": route_fields, "org": str},
        "tls": {"caSecretRef": {**route_fields, "key": str}},
    }
    _validate_fields(config, schema)


def _validate_fields(settings, schema, prefix=""):
    """Validate supplied overrides before contacting the cluster."""
    for field, value in settings.items():
        path = f"{prefix}{field}"
        if field not in schema:
            raise ValueError(f"{path}: unknown field")
        expected = schema[field]
        if value is None and field in {"baseURL", "key"}:
            continue
        if isinstance(expected, dict) and isinstance(value, dict):
            _validate_fields(value, expected, f"{path}.")
        elif isinstance(expected, dict):
            raise ValueError(f"{path}: expected a mapping")
        elif not isinstance(value, expected) or (
            isinstance(value, str) and not value.strip()
        ):
            raise ValueError(f"{path}: expected a non-empty string")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"Path to the bootstrap YAML (default: {DEFAULT_CONFIG})",
    )
    args = parser.parse_args()

    print(f"Reading bootstrap configuration from {args.config}")
    try:
        with args.config.open(encoding="utf-8") as config_file:
            config = yaml.safe_load(config_file)
    except OSError as error:
        parser.error(str(error))
    except yaml.YAMLError:
        parser.error(f"{args.config}: invalid YAML")

    print("Validating cloud bootstrap configuration against schema version 1")
    try:
        validate_settings(config)
    except ValueError as error:
        parser.error(f"{args.config}: {error}")

    print("Loading Kubernetes in-cluster configuration")
    try:
        kube_config.load_incluster_config()
    except kube_config.ConfigException:
        print("Loading local Kubernetes configuration")
        kube_config.load_kube_config()

    with client.ApiClient() as api_client, NamedTemporaryFile() as ca_bundle:
        k8s_core = client.CoreV1Api(api_client)
        routes = client.CustomObjectsApi(api_client)

        print("Resolving TLS verification settings")
        tls_verify = get_tls_verification(config, ca_bundle, k8s_core)

        print("Starting cloud bootstrap")
        bootstrap_cloud(k8s_core, routes, config, tls_verify)
    return 0

def get_tls_verification(config, ca_bundle, k8s_core):
    ca_ref = (config.get("tls") or {}).get("caSecretRef") or {}
    tls_verify = True
    if ca_ref.get("key"):
        namespace = ca_ref.get("namespace", "cert-manager")
        name = ca_ref.get("name", "nico-root-ca-secret")
        print(f"Reading TLS CA Secret {namespace}/{name}, key {ca_ref['key']}")
        ca = oc_get_secrets(k8s_core, namespace, name)
        ca_bundle.write(b64decode(ca.data[ca_ref["key"]]))
        ca_bundle.flush()
        tls_verify = ca_bundle.name
    return tls_verify


if __name__ == "__main__":
    sys.exit(main())
