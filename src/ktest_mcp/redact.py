"""The Kubernetes kinds that k8s_get and k8s_list read, and the removal of values that can hold a secret."""

import copy
from typing import Any, Literal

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


def redact(obj: dict[str, Any]) -> dict[str, Any]:
    """Remove the values that can hold a secret from a Kubernetes object: the value of each env
    variable (also in pod templates), the data of a ConfigMap (the keys stay), and the annotation
    kubectl.kubernetes.io/last-applied-configuration.

    Returns:
        A copy of the object. The object of the caller does not change.

    Raises:
        Nothing."""
    found = copy.deepcopy(obj)
    remove_env_values(found)
    annotations = (found.get("metadata") or {}).get("annotations")
    if isinstance(annotations, dict):
        annotations.pop(LAST_APPLIED, None)
    if found.get("kind") == "ConfigMap":
        for key in ("data", "binaryData"):
            if isinstance(found.get(key), dict):
                found[key] = {"keys": sorted(found[key])}
    return found


def remove_env_values(value: Any) -> None:
    """Replace the value of each env variable in value with REMOVED: each "value" in a list under the
    key "env". It changes value in place. Returns nothing. Raises nothing."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "env" and isinstance(item, list):
                for var in item:
                    if isinstance(var, dict) and "value" in var:
                        var["value"] = REMOVED
            else:
                remove_env_values(item)
    elif isinstance(value, list):
        for item in value:
            remove_env_values(item)
