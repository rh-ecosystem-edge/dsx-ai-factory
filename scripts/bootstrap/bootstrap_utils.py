"""HTTP and Kubernetes helpers for the NICo bootstrap Jobs."""

from base64 import b64decode
from contextlib import closing, contextmanager
import subprocess

from kubernetes import client
from kubernetes.stream import stream
import requests


GREEN_CHECK = "\033[32m✓\033[0m"
RED_CROSS = "\033[31m✗\033[0m"


@contextmanager
def progress(message):
    """Log a step inline and mark success or failure when its block finishes."""
    print(f"{message}...", end="", flush=True)
    try:
        yield
    except BaseException:
        print(f" {RED_CROSS}", flush=True)
        raise
    else:
        print(f" {GREEN_CHECK}", flush=True)


def curl(
    method, url, *, headers=None, data=None, json=None, params=None,
    verify=True, timeout=30, allowed_statuses=(),
):
    """Send an HTTP request and return the response, raising on HTTP errors."""
    response = requests.request(
        method, url, headers=headers, data=data, json=json, params=params,
        verify=verify, timeout=timeout,
    )
    if response.status_code not in allowed_statuses:
        response.raise_for_status()
    return response


def oc_exec(api, namespace, pod_name, command):
    """Run an argument list in the pod and return its stdout."""
    with closing(stream(
        api.connect_get_namespaced_pod_exec,
        pod_name,
        namespace,
        command=command,
        stdout=True,
        stderr=True,
        stdin=False,
        tty=False,
        _preload_content=False,
    )) as execution:
        execution.run_forever()
        stdout = execution.read_stdout()
        if execution.returncode != 0:
            raise subprocess.CalledProcessError(
                execution.returncode, command, output=stdout,
                stderr=execution.read_stderr(),
            )
        return stdout


def oc_get_secrets(api, namespace, name):
    """Fetch one named Secret. Its data values are base64-encoded."""
    return api.read_namespaced_secret(name, namespace)


def oc_get_pods(api, namespace):
    """List the pods in a namespace."""
    return api.list_namespaced_pod(namespace).items


def oc_create_secrets(api, namespace, name, string_data):
    """Create one Secret from a mapping of string keys and values."""
    secret = client.V1Secret(
        metadata=client.V1ObjectMeta(name=name),
        string_data=string_data,
    )
    return api.create_namespaced_secret(namespace, secret)


def oc_create_ns(api, name):
    """Create a namespace."""
    namespace = client.V1Namespace(metadata=client.V1ObjectMeta(name=name))
    return api.create_namespace(namespace)


def route_url(objects, namespace, name):
    """Read the assigned HTTPS host from an OpenShift Route."""
    with progress(f"Reading Route {namespace}/{name}"):
        route = objects.get_namespaced_custom_object(
            "route.openshift.io", "v1", namespace, "routes", name,
        )
        return "https://" + route["spec"]["host"]


def secret_value(secret, key):
    """Decode one key from a Secret's base64-encoded data, raising if it's absent."""
    if not (secret.data or {}).get(key):
        raise ValueError(f"Missing key {key} in Secret {secret.metadata.name}")
    return b64decode(secret.data[key]).decode()


def validate_fields(settings, schema, prefix=""):
    """Validate a mapping against a schema of expected field types, recursing into nested mappings."""
    for field, value in settings.items():
        path = f"{prefix}{field}"
        if field not in schema:
            raise ValueError(f"{path}: unknown field")
        expected = schema[field]
        if value is None:
            continue
        if isinstance(expected, dict) and isinstance(value, dict):
            validate_fields(value, expected, f"{path}.")
        elif isinstance(expected, dict):
            raise ValueError(f"{path}: expected a mapping")
        elif not isinstance(value, expected) or (
            isinstance(value, str) and not value.strip()
        ):
            raise ValueError(f"{path}: expected a non-empty string")


def validate_schema(config, schema):
    """Validate a bootstrap config mapping against schema version 1, then its fields."""
    if not isinstance(config, dict):
        raise ValueError("expected a YAML mapping")
    version = config.get("schemaVersion")
    if type(version) is not int or version != 1:
        raise ValueError("schemaVersion must be 1")
    validate_fields(config, schema)
