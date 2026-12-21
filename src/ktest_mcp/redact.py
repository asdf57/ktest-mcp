"""The Kubernetes kinds that k8s_get and k8s_list read, and the removal of values that can hold a secret.

The field redact of the profile decides if the tools remove the secret values:
- api_object() gives a Kubernetes object for an answer. It always removes metadata.managedFields (noise,
  not a secret). With redact, it also removes the secret values (remove_secrets()).
- file_answer() gives a file for an answer. With redact, it removes the key material of a kubeconfig and of
  a .key file (redact_file())."""

import copy
import fnmatch
from typing import Any, Literal

import yaml
from ktest_api import FileContent
from mcp.server.mcpserver.exceptions import ToolError

# The kinds that k8s_get and k8s_list read, and their apiVersion. There is no Secret.
ReadKind = Literal[
    "Pod",
    "Node",
    "Namespace",
    "Deployment",
    "DaemonSet",
    "StatefulSet",
    "ReplicaSet",
    "Service",
    "Endpoints",
    "EndpointSlice",
    "Event",
    "ConfigMap",
    "Job",
    "CronJob",
    "PersistentVolume",
    "PersistentVolumeClaim",
    "StorageClass",
    "Ingress",
    "NetworkPolicy",
    "ServiceAccount",
    "Lease",
    "CustomResourceDefinition",
]

API_VERSIONS: dict[str, str] = {
    "Pod": "v1",
    "Node": "v1",
    "Namespace": "v1",
    "Service": "v1",
    "Endpoints": "v1",
    "Event": "v1",
    "ConfigMap": "v1",
    "PersistentVolume": "v1",
    "PersistentVolumeClaim": "v1",
    "ServiceAccount": "v1",
    "Deployment": "apps/v1",
    "DaemonSet": "apps/v1",
    "StatefulSet": "apps/v1",
    "ReplicaSet": "apps/v1",
    "Job": "batch/v1",
    "CronJob": "batch/v1",
    "StorageClass": "storage.k8s.io/v1",
    "Ingress": "networking.k8s.io/v1",
    "NetworkPolicy": "networking.k8s.io/v1",
    "Lease": "coordination.k8s.io/v1",
    "EndpointSlice": "discovery.k8s.io/v1",
    "CustomResourceDefinition": "apiextensions.k8s.io/v1",
}

LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"

REMOVED = "<removed>"


def api_version(kind: str) -> str:
    """Get the apiVersion of a kind that k8s_get and k8s_list read.

    Returns:
        The apiVersion, for example "apps/v1".

    Raises:
        ToolError: the kind is not in ReadKind (for example Secret)."""
    found = API_VERSIONS.get(kind)
    if found is None:
        raise ToolError(f"the tools do not read the kind {kind}; the kinds: {', '.join(API_VERSIONS)}")
    return found


def api_object(obj: dict[str, Any], redact: bool) -> dict[str, Any]:
    """Make a Kubernetes object for an answer: remove metadata.managedFields (noise, not a secret). With
    redact, also remove the values that can hold a secret (remove_secrets()).

    Returns:
        A copy of the object. The object of the caller does not change.

    Raises:
        Nothing."""
    found = copy.deepcopy(obj)
    metadata = found.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("managedFields", None)
    if redact:
        remove_secrets(found)
    return found


def remove_secrets(obj: dict[str, Any]) -> None:
    """Remove the values that can hold a secret from a Kubernetes object: the value of each env
    variable and of each httpHeaders entry of a probe (also in pod templates), the data of a ConfigMap
    and the parameters of a StorageClass (the keys stay), and the annotation
    kubectl.kubernetes.io/last-applied-configuration. It changes obj in place.

    Returns:
        Nothing.

    Raises:
        Nothing."""
    remove_values(obj)
    metadata = obj.get("metadata")
    if isinstance(metadata, dict):
        annotations = metadata.get("annotations")
        if isinstance(annotations, dict):
            annotations.pop(LAST_APPLIED, None)
    for key in KEYS_ONLY.get(str(obj.get("kind")), ()):
        if isinstance(obj.get(key), dict):
            obj[key] = {"keys": sorted(obj[key])}


# The fields of a kind whose values can hold a secret: only their keys stay.
KEYS_ONLY = {"ConfigMap": ("data", "binaryData"), "StorageClass": ("parameters",)}

# The lists whose entries have a "value" that can hold a secret: env variables, and the HTTP headers of
# a probe (for example an Authorization header).
VALUE_LISTS = ("env", "httpHeaders")


def remove_values(value: Any) -> None:
    """Replace each "value" in a list under a key of VALUE_LISTS with REMOVED. It changes value in place.
    Returns nothing. Raises nothing."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in VALUE_LISTS and isinstance(item, list):
                for var in item:
                    if isinstance(var, dict) and "value" in var:
                        var["value"] = REMOVED
            else:
                remove_values(item)
    elif isinstance(value, list):
        for item in value:
            remove_values(item)


# The files whose key material redact_file() removes: a kubeconfig of kubeadm, and a private key.
KUBECONFIG = "/etc/kubernetes/*.conf"  # an fnmatch pattern, as in allowed_file_paths
KEY_SUFFIX = ".key"
# The fields of users[].user in a kubeconfig that hold a secret.
USER_SECRETS = ("client-key-data", "token")


def file_answer(found: FileContent, redact: bool) -> dict[str, Any]:
    """Make the answer of node_file and node_file_sudo: truncated and text. With redact, the text is
    redact_file() of the text. The path is the path that the agent gave (FileContent.path).

    Returns:
        truncated and text.

    Raises:
        Nothing."""
    text = redact_file(found.path, found.text) if redact else found.text
    return {"truncated": found.truncated, "text": text}


def redact_file(path: str, text: str) -> str:
    """Remove the key material from the text of a file.
    - A kubeconfig (a path that matches KUBECONFIG): the value of each field of USER_SECRETS under
      users[].user becomes REMOVED. The rest stays. A text that is not a YAML mapping becomes REMOVED.
    - A private key (a path that ends with KEY_SUFFIX): the text becomes REMOVED.
    - Another file: the text stays.

    Returns:
        The text, with the key material removed.

    Raises:
        Nothing."""
    if path.endswith(KEY_SUFFIX):
        return REMOVED
    if not fnmatch.fnmatchcase(path, KUBECONFIG):
        return text
    try:
        config = yaml.safe_load(text)
    except yaml.YAMLError:
        return REMOVED
    if not isinstance(config, dict):
        return REMOVED
    users = config.get("users")
    for entry in users if isinstance(users, list) else []:
        user = entry.get("user") if isinstance(entry, dict) else None
        if isinstance(user, dict):
            for key in USER_SECRETS:
                if key in user:
                    user[key] = REMOVED
    return yaml.safe_dump(config, sort_keys=False)
