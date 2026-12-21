"""The pages of a large answer: the Pager, the tool result_page, and the one text block of each reply."""

import asyncio
import dataclasses
import inspect
import json
import unittest
from typing import Any

from _fake import SiteTestCase
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from ktest_mcp.pages import HEADER, NARROW, NEWEST_FIRST, PAGE_TOOL, Pager, encode, size
from ktest_mcp.profiles import PROFILES
from ktest_mcp.server import CURSOR_CHARS, build
from ktest_mcp.tools.read import ReadTools

READ = PROFILES["read"]
SMALL = dataclasses.replace(READ.bounds, page_bytes=600, object_bytes=1000, cache_bytes=100_000)


def pager(**bounds: int) -> Pager:
    return Pager(dataclasses.replace(SMALL, **bounds))


def page(p: Pager, cursor: str, number: int) -> dict[str, Any]:
    return json.loads(asyncio.run(p.result_page(cursor, number)))


def called(server: Any, name: str, args: dict[str, Any]) -> CallToolResult:
    """The result of a call through the server: one CallToolResult."""
    result = asyncio.run(server.call_tool(name, args))
    assert isinstance(result, CallToolResult)
    return result


def text_of(result: CallToolResult) -> str:
    """The text of the first content block."""
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


def all_pages(p: Pager, cursor: str, pages: int) -> list[dict[str, Any]]:
    return [page(p, cursor, i) for i in range(1, pages + 1)]


class SmallTest(unittest.TestCase):
    def test_a_small_answer_goes_as_it_is(self) -> None:
        for value in (None, {"items": [1, 2]}, {"a": "é"}):
            reply = pager().reply("nodes", value)
            self.assertEqual((reply.text, reply.page, reply.cursor), (encode(value), 0, ""))
        self.assertEqual(pager().reply("node_file", {"text": "é"}).text, '{"text":"é"}')  # not \\u00e9

    def test_a_small_object_over_page_bytes_goes_whole(self) -> None:
        value = {"spec": "x" * 800}
        self.assertEqual(pager().reply("k8s_get", value).text, encode(value))


class ItemsTest(unittest.TestCase):
    def test_items_are_cut_into_pages(self) -> None:
        p = pager()
        items = [{"name": f"item {i}"} for i in range(60)]
        reply = p.reply("node_processes", {"node_hint": "w1", "items": items})
        self.assertEqual(reply.page, 1)
        pages = all_pages(p, reply.cursor, reply.pages)
        self.assertGreater(len(pages), 2)
        self.assertEqual([i for x in pages for i in x["items"]], items)  # nothing lost, nothing twice
        for i, x in enumerate(pages, 1):
            self.assertEqual(list(x)[: len(HEADER)], list(HEADER))
            self.assertEqual((x["count"], x["page"], x["pages"], x["cursor"]), (60, i, len(pages), reply.cursor))
            self.assertEqual(x["node_hint"], "w1")  # a context field is on each page
            self.assertLessEqual(size(encode(x)), SMALL.page_bytes)
        self.assertEqual(json.loads(reply.text), pages[0])

    def test_a_page_holds_at_least_one_item(self) -> None:
        p = pager()
        items = ["a" * 700, "b", "c" * 700]
        reply = p.reply("node_iptables", {"table": "filter", "chain": "X", "items": items})
        pages = all_pages(p, reply.cursor, reply.pages)
        self.assertEqual([x["items"] for x in pages], [["a" * 700], ["b"], ["c" * 700]])

    def test_an_item_over_object_bytes_names_the_narrowing_arguments(self) -> None:
        with self.assertRaisesRegex(
            ToolError, "k8s_list: an item is larger than the bound object_bytes .* narrow with"
        ):
            pager().reply("k8s_list", {"items": ["x" * 1100]})
        with self.assertRaisesRegex(ToolError, "node_units: .*the tool has no arguments that narrow it"):
            pager().reply("node_units", {"items": ["x" * 1100]})

    def test_an_object_over_object_bytes(self) -> None:
        with self.assertRaisesRegex(ToolError, "k8s_get: the object is larger than the bound object_bytes"):
            pager().reply("k8s_get", {"spec": "x" * 1100})

    def test_an_answer_over_cache_bytes_names_the_narrowing_arguments(self) -> None:
        with self.assertRaisesRegex(
            ToolError, "k8s_pods: the answer is larger than the bound cache_bytes.*label_selector"
        ):
            pager(cache_bytes=3000).reply("k8s_pods", {"items": ["x" * 100] * 60})


class TextTest(unittest.TestCase):
    def test_text_pages_end_at_a_line_end(self) -> None:
        p = pager()
        text = "".join(f"line {i}\n" for i in range(100))
        reply = p.reply("node_file", {"truncated": False, "text": text})
        pages = all_pages(p, reply.cursor, reply.pages)
        self.assertEqual("".join(x["text"] for x in pages), text)
        self.assertTrue(all(x["text"].endswith("\n") for x in pages))
        self.assertTrue(all(x["count"] == 100 for x in pages))  # count: the lines
        self.assertTrue(all(size(encode(x)) <= SMALL.page_bytes for x in pages))

    def test_a_long_line_is_cut_at_a_character(self) -> None:
        p = pager()
        text = 'é€😀"\\' * 200
        reply = p.reply("node_file", {"truncated": True, "text": text})
        pages = all_pages(p, reply.cursor, reply.pages)
        self.assertEqual("".join(x["text"] for x in pages), text)
        self.assertTrue(all(size(encode(x)) <= SMALL.page_bytes for x in pages))
        self.assertEqual(pages[0]["count"], 1)


class NewestFirstTest(unittest.TestCase):
    def test_the_newest_tools_start_on_the_last_page(self) -> None:
        self.assertEqual(
            set(NEWEST_FIRST),
            {"k8s_logs", "node_container_logs", "node_journal", "node_kernel_problems", "k8s_events", "ci_build_log"},
        )
        p = pager()
        items = [{"message": f"entry {i}"} for i in range(50)]
        reply = p.reply("node_journal", {"tail": 50, "items": items})
        self.assertEqual(reply.page, reply.pages)
        pages = all_pages(p, reply.cursor, reply.pages)
        self.assertEqual(json.loads(reply.text), pages[-1])
        self.assertEqual(pages[-1]["items"][-1], items[-1])
        self.assertLessEqual(len(pages[0]["items"]), len(pages[-1]["items"]))  # the first page is the partial one
        older = "the newest 50 entries; older data can exist: use until= (a larger tail stops at the bound)"
        self.assertIn(older, reply.text)

    def test_the_other_tools_start_on_page_one(self) -> None:
        reply = pager().reply("node_units", {"items": [{"id": f"u{i}"} for i in range(50)]})
        self.assertEqual(reply.page, 1)


class HintTest(unittest.TestCase):
    def hint(self, tool: str, value: dict[str, Any]) -> Any:
        return json.loads(pager().reply(tool, value).text)["hint"]

    def test_the_hints(self) -> None:
        many = [{"n": i} for i in range(200)]
        self.assertTrue(self.hint("k8s_pods", {"items": many}).startswith("Narrow with namespace, label_selector"))
        self.assertIn("result_page(cursor, page)", self.hint("k8s_pods", {"items": many}))
        events = self.hint("k8s_events", {"truncated": False, "items": many})
        wanted = "Narrow with namespace, object_name or warnings_only first; or call result_page(cursor, page)"
        self.assertEqual(events, wanted)
        cut = self.hint("k8s_list", {"truncated": True, "items": many})
        self.assertIn("truncated: the source has more; give narrowing arguments", cut)
        text = "x\n" * 300
        logs = self.hint("k8s_logs", {"tail": 300, "truncated": True, "text": text})
        self.assertIn("the newest lines are missing: give a smaller tail", logs)
        self.assertIn("the newest 300 lines; older data can exist", logs)
        ci = self.hint("ci_build_log", {"tail": 5, "truncated": True, "text": text})
        self.assertIn("the log is longer than the bound; these lines are not the end of the build", ci)

    def test_each_narrowing_argument_is_a_parameter_named_in_the_docstring(self) -> None:
        for tool, names in NARROW.items():
            fn = getattr(ReadTools, tool)
            self.assertLessEqual(set(names), set(inspect.signature(fn).parameters), tool)
            self.assertIn(f"Narrow with: {', '.join(names)}.", fn.__doc__ or "", tool)


class CacheTest(unittest.TestCase):
    def test_random_access_and_wrong_pages(self) -> None:
        p = pager()
        reply = p.reply("node_units", {"items": [{"id": f"u{i}"} for i in range(50)]})
        self.assertEqual(page(p, reply.cursor, 2)["page"], 2)
        self.assertEqual(page(p, reply.cursor, 1)["page"], 1)
        for number in (0, reply.pages + 1):
            with self.assertRaisesRegex(ToolError, f"page must be 1 to {reply.pages}"):
                page(p, reply.cursor, number)
        with self.assertRaisesRegex(ToolError, "no answer for this cursor: call the tool again"):
            page(p, "nosuch", 1)

    def test_the_oldest_snapshot_goes_first(self) -> None:
        one = pager()
        one.reply("node_units", {"items": ["x" * 90] * 15})
        p = pager(cache_bytes=one.used * 3 // 2)  # room for one snapshot, not for two
        first = p.reply("node_units", {"items": ["x" * 90] * 15})
        second = p.reply("node_units", {"items": ["y" * 90] * 15})
        self.assertEqual((len(p.snapshots), p.used), (1, one.used))
        with self.assertRaisesRegex(ToolError, "call the tool again"):
            page(p, first.cursor, 1)
        self.assertEqual(page(p, second.cursor, 1)["page"], 1)
        self.assertNotEqual(first.cursor, second.cursor)


class ReplyTest(SiteTestCase):
    def test_each_reply_is_one_text_block_without_structured_content(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", READ, self.t)
        for name, args in (
            ("node_interfaces", {"node": "w1"}),
            ("node_file", {"node": "w1", "path": "/var/log/missing"}),
            ("node_link", {"node": "w1", "interface": "nosuch"}),
        ):
            with self.subTest(tool=name), self.assertLogs("ktest_mcp"):
                result = called(server, name, args)
                self.assertEqual(len(result.content), 1)
                self.assertIsNone(result.structured_content)
                json.loads(text_of(result))
        with self.assertLogs("ktest_mcp"):
            result = called(server, "node_file", {"node": "w1", "path": "/var/log/missing"})
        self.assertEqual(text_of(result), "null")
        tools = {t.name: t for t in asyncio.run(server.list_tools())}
        self.assertTrue(all(t.output_schema is None for t in tools.values()))

    def test_a_large_answer_through_the_server(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", READ, self.t)
        with self.assertLogs("ktest_mcp") as logs:
            first = json.loads(text_of(called(server, "node_file", {"node": "w1", "path": "/var/log/big"})))
        cursor = first["cursor"]
        self.assertEqual((first["page"], first["truncated"]), (1, True))
        self.assertIn(f"page=1/{first['pages']} cursor={cursor[:CURSOR_CHARS]} origin=node_file", logs.output[-1])
        with self.assertLogs("ktest_mcp") as logs:
            second = called(server, PAGE_TOOL, {"cursor": cursor, "page": 2})
        self.assertEqual(json.loads(text_of(second))["page"], 2)
        self.assertIn(f'"cursor": "{cursor[:CURSOR_CHARS]}"', logs.output[-1])
        self.assertNotIn(cursor, logs.output[-1])
        self.assertIn(f"page=2/{first['pages']} cursor={cursor[:CURSOR_CHARS]} origin=node_file", logs.output[-1])


if __name__ == "__main__":
    unittest.main()
