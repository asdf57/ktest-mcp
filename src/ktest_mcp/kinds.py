"""The Kubernetes kinds that k8s_get and k8s_list read, and their apiVersion."""

from typing import Literal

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
