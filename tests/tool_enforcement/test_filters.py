"""The filters of the answers (filters/). No tool gives a Kubernetes object or a file without the pipeline.

- FilterCallTest reads each function of the package. It fails if a function reads a Kubernetes object
  (k8s.get, k8s.list, .raw) or a file (.file of a node), and does not call filtered(), api_row() or file_row(). A new
  module is in the scan automatically.
- FilterProfileTest checks the filters of each profile.
- FilterAnswerTest calls the tools against the fake site: the canaries of the fake site are not in the answers.
- FilterFunctionTest checks what each filter removes."""

import ast
import dataclasses
import json
import pathlib
import unittest
from typing import Any

from _fake import SiteTestCase
from ktest_api import Platform

from ktest_mcp.filters import Filter, files, filtered, k8s
from ktest_mcp.filters.files import removed_key_material
from ktest_mcp.filters.k8s import LAST_APPLIED, REMOVED
from ktest_mcp.profiles import PROFILES, Profile
from ktest_mcp.tools import ToolContext
from ktest_mcp.tools.privileged_read import PrivilegedReadTools
from ktest_mcp.tools.read import ReadTools

SRC = pathlib.Path(__file__).parents[2] / "src" / "ktest_mcp"
READ = PROFILES["read"]
PRIVILEGED = PROFILES["privileged-read"]

# The calls that put a Kubernetes object or a file through the filters of the profile: filtered(), and the rows
# that call it (rows.py).
FILTER_CALLS = ("filtered", "api_row", "file_row")

# The functions ("<module>:<function>") that read a source and do not call FILTER_CALLS.
EXEMPT = {
    "utils.py:file_text": "reads the fixed /proc and /sys files of node_resources; the tool parses them",
    "utils.py:get_pod": "gives a Pod (Pod.from_raw) for the probes; no tool gives its raw object",
}

# Each filter constant of filters/.
FILTERS = {
    f"{module.__name__}.{name}": value
    for module in (k8s, files)
    for name, value in vars(module).items()
    if name.startswith("FILTER_")
}


def reads_source(fn: ast.AST) -> bool:
    """True if the function reads a Kubernetes object (x.k8s.get, x.k8s.list, x.raw) or a file (x.file)."""
    for n in ast.walk(fn):
        if not isinstance(n, ast.Attribute):
            continue
        if n.attr in ("raw", "file"):
            return True
        if n.attr in ("get", "list") and isinstance(n.value, ast.Attribute) and n.value.attr == "k8s":
            return True
    return False


def calls_filter(fn: ast.AST) -> bool:
    """True if the function calls one of FILTER_CALLS."""
    for n in ast.walk(fn):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FILTER_CALLS:
            return True
    return False


def unfiltered(source: str, module: str) -> list[str]:
    """The functions ("<module>:<function>") that read a source and do not call FILTER_CALLS."""
    found = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.FunctionDef) and reads_source(n) and not calls_filter(n):
            found.append(f"{module}:{n.name}")
    return found


def all_unfiltered() -> list[str]:
    """unfiltered() of each module of the package."""
    found: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        found += unfiltered(path.read_text(encoding="utf-8"), str(path.relative_to(SRC)))
    return found


class FilterCallTest(unittest.TestCase):
    def test_each_source_goes_through_the_filters(self) -> None:
        self.assertEqual([f for f in all_unfiltered() if f not in EXEMPT], [])

    def test_each_exempt_function_reads_a_source(self) -> None:
        self.assertEqual(sorted(f for f in all_unfiltered() if f in EXEMPT), sorted(EXEMPT))

    def test_the_scan_finds_a_function_without_the_filters(self) -> None:
        bad = (
            "def a(self):\n    return ask(self.api.k8s.get, 'v1', 'Pod', 'p', 'ns')\n"
            "def b(self):\n    return ask(self.api.k8s.list, 'v1', 'Pod')\n"
            "def c(p):\n    return dict(row, raw=p.raw)\n"
            "def d(node):\n    return ask(node.file, '/etc/hosts', max_bytes=1)\n"
            "def e(self):\n    return filtered(f, 'k8s_object', ask(self.api.k8s.get, 'v1', 'Pod', 'p'))\n"
            "def g(p, f):\n    return api_row(plain(p), p.raw, f)\n"
            "def i(node, f):\n    return file_row(ask(node.file, '/etc/hosts', max_bytes=1), f)\n"
            "def h(d):\n    return d.get('x')\n"
        )
        self.assertEqual(unfiltered(bad, "m.py"), ["m.py:a", "m.py:b", "m.py:c", "m.py:d"])


class FilterProfileTest(unittest.TestCase):
    def test_the_filters_of_each_profile(self) -> None:
        for name in ("read", "diagnose"):
            for f in (k8s.FILTER_MANAGED_FIELDS, k8s.FILTER_SECRETS, files.FILTER_SECRETS):
                self.assertIn(f, PROFILES[name].filters, name)
        self.assertIn(k8s.FILTER_MANAGED_FIELDS, PRIVILEGED.filters)

    def test_each_filter_is_in_a_profile(self) -> None:
        used = {f for p in PROFILES.values() for f in p.filters}
        self.assertEqual(len(FILTERS), 3)
        for name, f in FILTERS.items():
            self.assertIn(f, used, name)

    def test_the_names_are_unique(self) -> None:
        names = [f.name for f in FILTERS.values()]
        self.assertEqual(len(names), len(set(names)), names)


def answers(profile: Profile, api: Platform) -> dict[str, Any]:
    """The answers of the Kubernetes tools for the pod env/p and the ConfigMap ns/cm."""
    read = ReadTools(ToolContext(api, profile, None))
    return {
        "k8s_get": read.k8s_get("Pod", "p", "env"),
        "k8s_get cm": read.k8s_get("ConfigMap", "cm", "ns"),
        "k8s_list": read.k8s_list("Pod", "env"),
        "k8s_pods": read.k8s_pods(namespace="env", include_raw=True),
        "k8s_nodes": read.k8s_nodes(include_raw=True),
        "k8s_events": read.k8s_events(include_raw=True),
    }


def file_answers(profile: Profile, api: Platform) -> dict[str, Any]:
    """The answers of node_file and node_file_sudo for the kubeconfig and the key of the fake site."""
    read = ReadTools(ToolContext(api, profile, None))
    sudo = PrivilegedReadTools(ToolContext(api, profile, None))
    found = {}
    for path in ("/etc/kubernetes/admin.conf", "/etc/kubernetes/pki/ca.key"):
        found[f"node_file {path}"] = read.node_file("w1", path)
        found[f"node_file_sudo {path}"] = sudo.node_file_sudo("w1", path)
    return found


class FilterAnswerTest(SiteTestCase):
    """The canaries of the fake site: the env value "secret" and managedFields of the pod env/p, the client
    key S0VZ and the token abc of admin.conf, and the private key ca.key."""

    def platform(self, profile: Profile) -> Platform:
        return self.enterContext(Platform(inventory=self.inventory, kubeconfig=self.kubeconfig, limits=profile.limits))

    def test_no_canary_in_the_kubernetes_answers(self) -> None:
        for name in ("read", "diagnose"):
            for tool, found in answers(PROFILES[name], self.t).items():
                text = json.dumps(found)
                with self.subTest(profile=name, tool=tool):
                    self.assertNotIn("secret", text)
                    self.assertNotIn("managedFields", text)
                    self.assertNotIn(LAST_APPLIED, text)
        pods = answers(READ, self.t)["k8s_pods"]
        self.assertEqual(pods["items"][0]["raw"]["spec"]["containers"][0]["env"], [{"name": "TOKEN", "value": REMOVED}])

    def test_no_canary_in_the_file_answers(self) -> None:
        # The paths of privileged-read, with the filters of read and diagnose: their own limits refuse the paths.
        for name in ("read", "diagnose"):
            profile = dataclasses.replace(PRIVILEGED, filters=PROFILES[name].filters)
            for tool, found in file_answers(profile, self.platform(profile)).items():
                text = json.dumps(found)
                with self.subTest(profile=name, tool=tool):
                    self.assertNotIn("S0VZ", text)
                    self.assertNotIn("abc", text)
                    self.assertNotIn("PRIVATE KEY", text)
                    self.assertEqual(set(found), {"truncated", "text"})  # no path in the answer

    def test_the_reversed_order_gives_the_same_answers(self) -> None:
        reverse = dataclasses.replace(READ, filters=tuple(reversed(READ.filters)))
        self.assertEqual(answers(reverse, self.t), answers(READ, self.t))
        privileged = dataclasses.replace(PRIVILEGED, filters=READ.filters)
        reverse = dataclasses.replace(PRIVILEGED, filters=tuple(reversed(READ.filters)))
        self.assertEqual(
            file_answers(reverse, self.platform(reverse)), file_answers(privileged, self.platform(privileged))
        )


class FilteredTest(unittest.TestCase):
    def test_no_filter_of_the_kind_gives_the_data_as_it_is(self) -> None:
        data: dict[str, Any] = {"metadata": {"managedFields": []}}
        self.assertIs(filtered((), "k8s_object", data), data)
        self.assertIs(filtered((files.FILTER_SECRETS,), "k8s_object", data), data)

    def test_each_filter_of_the_kind_runs_in_order_on_one_copy(self) -> None:
        seen: list[str] = []
        first = Filter("t.first", "file", lambda d: seen.append(f"first {d['text']}"))
        second = Filter("t.second", "file", lambda d: d.update(text="changed"))
        third = Filter("t.third", "file", lambda d: seen.append(f"third {d['text']}"))
        other = Filter("t.other", "k8s_object", lambda d: seen.append("other"))
        data = {"path": "/p", "text": "t", "truncated": False}
        out = filtered((first, other, second, third), "file", data)
        self.assertEqual(seen, ["first t", "third changed"])
        self.assertEqual((out["text"], data["text"]), ("changed", "t"))


class FilterFunctionTest(unittest.TestCase):
    """The filters of read and diagnose (READ.filters) and of privileged-read (PRIVILEGED.filters), as functions."""

    def test_env_values_in_pods_and_templates(self) -> None:
        env = [{"name": "A", "value": "secret"}, {"name": "B", "valueFrom": {"secretKeyRef": {"name": "s"}}}]
        removed = [{"name": "A", "value": REMOVED}, {"name": "B", "valueFrom": {"secretKeyRef": {"name": "s"}}}]
        pod = {"kind": "Pod", "spec": {"containers": [{"env": env}], "initContainers": [{"env": env}]}}
        cron = {
            "kind": "CronJob",
            "spec": {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"env": env}]}}}}},
        }
        self.assertEqual(filtered(READ.filters, "k8s_object", pod)["spec"]["containers"][0]["env"], removed)
        self.assertEqual(filtered(READ.filters, "k8s_object", pod)["spec"]["initContainers"][0]["env"], removed)
        self.assertEqual(
            filtered(READ.filters, "k8s_object", cron)["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][
                0
            ]["env"],
            removed,
        )
        self.assertEqual(env[0]["value"], "secret")  # the object of the caller does not change

    def test_config_map_data_last_applied_and_managed_fields(self) -> None:
        cm: dict[str, Any] = {
            "kind": "ConfigMap",
            "metadata": {
                "annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{}", "a": "b"},
                "managedFields": [{"manager": "kubectl", "fieldsV1": {"f:data": {}}}],
            },
            "data": {"b": "2", "a": "1"},
            "binaryData": {"c": "AA=="},
        }
        out = filtered(READ.filters, "k8s_object", cm)
        self.assertEqual((out["data"], out["binaryData"]), ({"keys": ["a", "b"]}, {"keys": ["c"]}))
        self.assertEqual(out["metadata"], {"annotations": {"a": "b"}})  # no managedFields

    def test_probe_headers_and_storage_class_parameters(self) -> None:
        probe = {"httpGet": {"path": "/", "httpHeaders": [{"name": "Authorization", "value": "Bearer x"}]}}
        pod = {"kind": "Pod", "spec": {"containers": [{"livenessProbe": probe}]}}
        headers = filtered(READ.filters, "k8s_object", pod)["spec"]["containers"][0]["livenessProbe"]["httpGet"][
            "httpHeaders"
        ]
        self.assertEqual(headers, [{"name": "Authorization", "value": REMOVED}])
        sc = {"kind": "StorageClass", "parameters": {"secret": "s", "fs": "ext4"}}
        self.assertEqual(filtered(READ.filters, "k8s_object", sc)["parameters"], {"keys": ["fs", "secret"]})

    def test_objects_without_the_fields(self) -> None:
        self.assertEqual(
            filtered(READ.filters, "k8s_object", {"kind": "Node", "metadata": {"annotations": None}}),
            {"kind": "Node", "metadata": {"annotations": None}},
        )

    def test_privileged_read_removes_only_the_managed_fields(self) -> None:
        cm: dict[str, Any] = {
            "kind": "ConfigMap",
            "metadata": {"annotations": {LAST_APPLIED: "{}"}, "managedFields": [{"manager": "kubectl"}]},
            "data": {"a": "1"},
        }
        out = filtered(PRIVILEGED.filters, "k8s_object", cm)
        self.assertEqual(
            out, {"kind": "ConfigMap", "metadata": {"annotations": {LAST_APPLIED: "{}"}}, "data": {"a": "1"}}
        )
        self.assertIn("managedFields", cm["metadata"])  # the object of the caller does not change

    def test_a_kubeconfig_loses_the_client_keys_and_the_tokens(self) -> None:
        text = (
            "clusters:\n- cluster: {server: 'https://10.0.0.1:6443'}\n  name: k\n"
            "users:\n- name: a\n  user: {client-certificate-data: Q0VSVA==, client-key-data: S0VZ}\n"
            "- name: b\n  user: {token: abc}\n- name: c\n- x\n"
        )
        out = removed_key_material("/etc/kubernetes/admin.conf", text)
        self.assertNotIn("S0VZ", out)
        self.assertNotIn("abc", out)
        self.assertIn("https://10.0.0.1:6443", out)
        self.assertIn("Q0VSVA==", out)  # a certificate is not a secret
        self.assertEqual(out.count(REMOVED), 2)

    def test_a_key_or_a_bad_kubeconfig_is_removed(self) -> None:
        self.assertEqual(removed_key_material("/etc/kubernetes/pki/ca.key", "KEY"), REMOVED)
        self.assertEqual(removed_key_material("/etc/kubernetes/kubelet.conf", "users: [\n"), REMOVED)  # not valid YAML
        self.assertEqual(removed_key_material("/etc/kubernetes/kubelet.conf", "a string"), REMOVED)  # not a mapping
        self.assertEqual(removed_key_material("/etc/kubernetes/kubelet.conf", ""), REMOVED)
        self.assertEqual(removed_key_material("/etc/hosts", "users: [\n"), "users: [\n")  # not a kubeconfig

    def test_the_file_filter_keeps_truncated(self) -> None:
        found = {"path": "/etc/kubernetes/pki/ca.key", "text": "KEY", "truncated": True}
        self.assertEqual(filtered(READ.filters, "file", found), dict(found, text=REMOVED))
        self.assertEqual(filtered(PRIVILEGED.filters, "file", found), found)
        self.assertEqual(found["text"], "KEY")  # the data of the caller does not change


if __name__ == "__main__":
    unittest.main()
