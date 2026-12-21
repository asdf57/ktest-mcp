"""The filters of a Kubernetes object (kind "k8s_object")."""

from typing import Any

from . import Filter

LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"

REMOVED = "<removed>"

# The fields of a kind whose values can hold a secret: only their keys stay.
KEYS_ONLY = {"ConfigMap": ("data", "binaryData"), "StorageClass": ("parameters",)}

# The lists whose entries have a "value" that can hold a secret: env variables, and the HTTP headers of
# a probe (for example an Authorization header).
VALUE_LISTS = ("env", "httpHeaders")


def remove_managed_fields(obj: dict[str, Any]) -> None:
    """Remove metadata.managedFields from a Kubernetes object. It is noise, not a secret. It changes obj
    in place.

    Returns:
        Nothing.

    Raises:
        Nothing."""
    metadata = obj.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("managedFields", None)


def remove_secrets(obj: dict[str, Any]) -> None:
    """Remove the values that can hold a secret from a Kubernetes object (FILTER_SECRETS). It changes obj
    in place.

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


# Removes metadata.managedFields. It is noise, not a secret.
FILTER_MANAGED_FIELDS = Filter("k8s.managed_fields", "k8s_object", remove_managed_fields)

# Removes the values that can hold a secret. It is a deny-list. It removes only these values:
# - the "value" of each entry of an env list and of an httpHeaders list (a probe), at each depth: also in
#   pod templates and in initContainers. The value becomes "<removed>". valueFrom stays.
# - the data and binaryData of a ConfigMap, and the parameters of a StorageClass: only the keys stay.
# - the annotation kubectl.kubernetes.io/last-applied-configuration.
# It does not remove a secret in args or command, in another annotation, or in the message of an event.
FILTER_SECRETS = Filter("k8s.secrets", "k8s_object", remove_secrets)
