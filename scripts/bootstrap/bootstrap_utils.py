"""HTTP and Kubernetes helpers for the NICo bootstrap Jobs."""

from contextlib import closing
import subprocess

from kubernetes import client
from kubernetes.stream import stream
import requests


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
