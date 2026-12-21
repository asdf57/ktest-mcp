"""The probe tools: ProbeTools. Only the profile diagnose has them.

A probe sends test packets from one pod to another pod: ICMP echo requests, with a fixed count, rate and
timeout. It changes no state. The two pods come from the Kubernetes API, and the address is the IPv4
address of the target pod. Thus an agent cannot send packets to an address that it selects.

pod_dns sends one DNS query from a pod: `pod_netns(pod).dns(...)` of ktest-api. dig of the node waits 2 s for
a reply and sends the query at most two times. The agent can select the DNS server (an IP address), the name
and the record type (A, AAAA, SRV, PTR). It cannot select a port or a count.

The tools call only `pod_netns(pod).probe(...).run()` of ktest-api. The probe of ktest-api sends 3 echo
requests 0.2 s apart and waits 2 s for each reply. pod_path also runs tcpdump in the target pod: it
captures only the headers of the echo requests to the target, at most 3 packets on each interface, for
about 4 s. tests/tool_enforcement/test_no_run.py checks that each run() in this module is the run() of a probe, and
tests/tool_enforcement/test_no_probe.py checks that the read tools send no probe."""

from typing import Any, ClassVar, Literal

from ktest_api import Pod, net
from mcp.server.mcpserver.exceptions import ToolError

from ..rows import probe_row
from ..utils import ask, find_pod, get_pod, plain
from . import ToolContext


class ProbeTools:
    """The tools that send test packets from one pod to another pod. Each public method is a tool."""

    category: ClassVar[str] = "probe"
    # The MTU values that pod_probe tests: the smallest IPv4 MTU, and a jumbo frame. They are limits of an
    # argument, not sizes of an answer: thus they are not in Bounds.
    MTU_MIN: ClassVar[int] = 68
    MTU_MAX: ClassVar[int] = 9216
    read_only: ClassVar[bool] = True  # a probe sends test packets and changes no state

    def __init__(self, ctx: ToolContext) -> None:
        """Keep the Platform. Raises nothing."""
        self.api = ctx.api

    def _pod(self, namespace: str, name: str) -> tuple[Pod, str]:
        """Returns the pod and its first IPv4 address: find_pod(). Raises ToolError as find_pod()."""
        return find_pod(self.api, namespace, name)

    def pod_probe(
        self, from_namespace: str, from_pod: str, to_namespace: str, to_pod: str, mtu: int | None = None
    ) -> dict[str, Any]:
        """Send 3 ICMP echo requests from one pod to the IPv4 address of another pod, and measure the
        replies: sent, received, loss_percent, the round trip (rtt_avg and rtt_max in ms), the interface out
        and the source address (ip route get in the source pod), and the last lines of ping. errors tells why
        a part saw nothing. mtu: also send one packet of mtu bytes and one of mtu + 1 bytes, with Don't
        Fragment set (68 to 9216); mtu.ok is true if only the first comes back. The tool changes nothing.

        Returns:
            The measurement. A probe with no replies is a result, not an error.

        Raises:
            ToolError: mtu is not 68 to 9216; a pod does not exist, has no IPv4 address or is not on a node
                of the site; a name has a wrong form. A failure of ktest-api (SSH, a command, the API, the
                time) also gives a ToolError with its message."""
        if mtu is not None and not self.MTU_MIN <= mtu <= self.MTU_MAX:
            raise ToolError(f"mtu must be {self.MTU_MIN} to {self.MTU_MAX}")
        source, _ = self._pod(from_namespace, from_pod)
        target, address = self._pod(to_namespace, to_pod)
        netns = ask(self.api.pod_netns, source)
        result = ask(netns.probe(address).run)
        row = probe_row(source, target, address, result)
        if mtu is not None:
            row["mtu"] = plain(ask(result.expect_mtu, mtu))
        return row

    def pod_path(self, from_namespace: str, from_pod: str, to_namespace: str, to_pod: str) -> dict[str, Any]:
        """Send 3 ICMP echo requests from one pod to the IPv4 address of another pod, and find the path:
        the interface out and the source address in the source pod (ip route get), and in arrivals the
        interface of the target pod where each echo request arrives (tcpdump in the target pod, headers
        only). Also the counts and the round trip, as pod_probe. errors tells why a part saw nothing (for
        example: tcpdump is not installed on the node). The tool changes nothing.

        Returns:
            The measurement. A probe with no replies is a result, not an error.

        Raises:
            ToolError: a pod does not exist, has no IPv4 address or is not on a node of the site; a name has
                a wrong form. A failure of ktest-api (SSH, a command, the API, the time) also gives a
                ToolError with its message."""
        source, _ = self._pod(from_namespace, from_pod)
        target, address = self._pod(to_namespace, to_pod)
        netns = ask(self.api.pod_netns, source)
        far = ask(self.api.pod_netns, target)
        result = ask(netns.probe(net.Target(far, address)).run)
        return probe_row(source, target, address, result)

    def pod_dns(
        self,
        namespace: str,
        pod: str,
        name: str,
        type: Literal["A", "AAAA", "SRV", "PTR"] = "A",
        server: str | None = None,
    ) -> dict[str, Any]:
        """Send one DNS query from a pod, with dig of its node: does DNS work from this pod? server: the IP
        address of a DNS server; null asks the first DNS server of the pod (from kubelet). dig waits 2 s for a
        reply and sends the query at most two times. rcode is the status of the reply (NOERROR, NXDOMAIN,
        SERVFAIL, ...), or "timeout" if no server replies. answers has the data of each record of the type
        (no CNAME records). For PTR, give the name in in-addr.arpa. The tool changes nothing.

        Returns:
            pod, node, name, type, server, rcode, answers and time_ms (null if no server replies). NXDOMAIN
            and a timeout are results, not errors.

        Raises:
            ToolError: the pod does not exist or is not on a node of the site; a name or the server has a
                wrong form; dig is not installed on the node (the package bind9-dnsutils). A failure of
                ktest-api (SSH, a command, the API, the time) also gives a ToolError with its message."""
        found = get_pod(self.api, namespace, pod)
        netns = ask(self.api.pod_netns, found)
        answer = ask(netns.dns, name, type, server)
        return {"pod": found.label, "node": found.node, **plain(answer)}
