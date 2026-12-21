"""The filters of the content of a file (kind "file"). The data is the dict {"path", "text", "truncated"}."""

import fnmatch
from typing import Any

import yaml

from . import Filter
from .k8s import REMOVED

# The files whose key material remove_key_material() removes: a kubeconfig of kubeadm, and a private key.
KUBECONFIG = "/etc/kubernetes/*.conf"  # an fnmatch pattern, as in allowed_file_paths
KEY_SUFFIX = ".key"
# The fields of users[].user in a kubeconfig that hold a secret.
USER_SECRETS = ("client-key-data", "token")


def remove_key_material(found: dict[str, Any]) -> None:
    """Remove the key material from the text of a file (FILTER_SECRETS). It changes found["text"] in place.

    Returns:
        Nothing.

    Raises:
        Nothing."""
    found["text"] = removed_key_material(str(found.get("path")), str(found.get("text")))


def removed_key_material(path: str, text: str) -> str:
    """Get the text of a file without its key material.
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


# Removes the key material of a file:
# - a kubeconfig (a path that matches /etc/kubernetes/*.conf): client-key-data and token under users[].user
#   become "<removed>". A text that does not parse as YAML, or is not a mapping, becomes "<removed>".
# - a private key (a path that ends with .key): the text becomes "<removed>".
# It keeps the text of each other file.
FILTER_SECRETS = Filter("files.secrets", "file", remove_key_material)
