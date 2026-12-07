"""`bin/gb-mcp` — the MCP surface, and above all the proof that the write tools are gone.

THE CENTRAL TEST IS `WriteToolsAreAbsent`. CONTRACT §12 ships eight read tools and refuses to
register a job-posting or job-cancelling tool, because an agent posting a job through MCP *is*
a session posting a job — exactly what OPEN-QUESTIONS #4 gates. The interesting failure mode is
not "a write tool shipped"; it is "a write tool shipped disabled", one deleted `#` away from
live. So this file does not merely check the registry: it parses `bin/gb-mcp`, walks its
functions, and reads every one of its comments, asserting there is nothing in the file to
revive. A registry entry either exists or it does not; that is the difference between a
boundary and a comment.

The transport is exercised as a **real subprocess** over stdin/stdout, and through a symlink in
a `mkdtemp`, because an in-process call proves neither the newline framing nor the
`realpath` bootstrap that `bin/gb` had to have fixed once already.

`SentinelSweep` plants distinct fake credential values in every file on this machine that could
hold one — the bearer token, `runner.env`, the agent's OAuth record, the peer private key — and
asserts none of them appears in any tool result. It also asserts the *inverse* for a job log:
a value a job printed **does** come back through `fabric_job_log`, because CONTRACT §16.20 rules
that boundary to be the bearer token and the tailnet rather than the file mode, and rejects
redaction outright. A test that pretended otherwise would be documenting a control that does
not exist.

Every test sets `FABRIC_STATE`, `FABRIC_BUS`, `FABRIC_AGENT_CREDENTIALS` and `FABRIC_TMUX` into
a fresh `tempfile.mkdtemp()` (CONTRACT §0.2). `FABRIC_TMUX` points at a path that is not
executable, so the sessions module degrades to "tmux unavailable" and no tmux process is ever
started — a test must not be able to see, let alone touch, a session of the operator's. Nothing here
connects to a remote host.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unittest
from importlib.machinery import SourceFileLoader

from galaxybrain import api, claim, proc
from galaxybrain.ids import now

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MCP_PATH = os.path.join(REPO_ROOT, "bin", "gb-mcp")
DOC_PATH = os.path.join(REPO_ROOT, "docs", "MCP.md")

#: CONTRACT §12, verbatim and in order. Exactly these, nothing added, nothing missing.
EXPECTED_TOOLS = [
    "fabric_health",
    "fabric_preflight",
    "fabric_list_runners",
    "fabric_list_jobs",
    "fabric_get_job",
    "fabric_job_log",
    "fabric_list_sessions",
    "fabric_session_output",
]

#: Any tool whose name contains one of these is a mutation, whatever its body does. Asserted
#: against the registry rather than against a review.
WRITE_VERBS = ("post", "cancel", "create", "write", "kill", "delete")

#: The two tools CONTRACT §12 refuses to register. Their names are spelled HERE, in the test,
#: and deliberately nowhere in `bin/gb-mcp` — so a grep of the server for either name
#: finding nothing is itself the assertion.
ABSENT_TOOLS = ("fabric_post_job", "fabric_cancel_job")

JOB_A = "20260817-120000-aaaaaa"
JOB_B = "20260817-121500-bbbbbb"


def load_server():
    """Import `bin/gb-mcp` as a module. No `.py` suffix, so load it explicitly.

    `dont_write_bytecode` is forced: `exec_module` would otherwise leave a `.pyc` in
    `bin/__pycache__`, which is a test writing outside its `mkdtemp` (CONTRACT §0.2) and an
    untracked file in the operator's checkout.
    """
    loader = SourceFileLoader("gb_mcp_under_test", MCP_PATH)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


def server_source():
    with open(MCP_PATH, "r", encoding="utf-8") as handle:
        return handle.read()


class McpTestCase(unittest.TestCase):
    """A tmpdir-backed fabric and one loaded copy of the server."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-mcp-test-")
        self.saved_env = {}
        self.keys = ("FABRIC_STATE", "FABRIC_BUS", "FABRIC_AGENT_CREDENTIALS",
                     "FABRIC_TMUX", "FABRIC_TMUX_SOCKET", "GB_TMUX", "GB_TMUX_SOCKET", "FABRIC_RUNNER_NAME",
                     "CLAUDE_CONFIG_DIR", "CC_COCKPIT_STATE", "FABRIC_CONDUCTOR")
        for key in self.keys:
            self.saved_env[key] = os.environ.get(key)
            os.environ.pop(key, None)
        os.environ["GB_STATE"] = self.tmp
        os.environ["FABRIC_STATE"] = self.tmp
        os.environ["GB_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_BUS"] = os.path.join(self.tmp, "events.jsonl")
        os.environ["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "credentials.json")
        # Not an executable, so `sessions.tmux_path()` is "" and no tmux is ever spawned.
        os.environ["GB_TMUX"] = os.path.join(self.tmp, "no-such-tmux")
        os.environ["FABRIC_TMUX"] = os.path.join(self.tmp, "no-such-tmux")
        os.environ["FABRIC_RUNNER_NAME"] = "testrunner"
        self.mcp = load_server()

    def tearDown(self):
        for key in self.keys:
            if self.saved_env[key] is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = self.saved_env[key]
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ----- driving the server ----------------------------------------------

    def request(self, method, params=None, request_id=1):
        """One JSON-RPC request through the same entry point the stdio loop uses."""
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        return self.mcp.handle(message)

    def call(self, name, arguments=None):
        """`tools/call` -> the tool result. Fails the test on a JSON-RPC error."""
        response = self.request("tools/call",
                                {"name": name, "arguments": arguments or {}})
        self.assertNotIn("error", response,
                         "%s returned a JSON-RPC error: %s" % (name, response.get("error")))
        return response["result"]

    def call_error(self, name, arguments=None):
        """`tools/call` -> the JSON-RPC error object. Fails the test if the call succeeded."""
        params = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        response = self.request("tools/call", params)
        self.assertIn("error", response, "%s unexpectedly succeeded" % name)
        return response["error"]

    def structured(self, name, arguments=None):
        return self.call(name, arguments)["structuredContent"]

    def text(self, result):
        return "".join(block["text"] for block in result["content"])

    # ----- fixtures ---------------------------------------------------------

    def make_job(self, job_id, done=None, spec=None, log=""):
        claim.claim(job_id, {"job_id": job_id, "pid": 4242, "pid_start": "9999",
                             "started_at": now(), "worktree": claim.worktree_path(job_id),
                             "assignee": {"name": "testrunner"}, "spec_sha256": "0" * 64})
        claim.record_child(job_id, 4242, "9999")
        if spec is not None:
            from galaxybrain import runner as runner_mod
            runner_mod.write_json_private(api.spec_path(job_id), spec)
        if log:
            with open(claim.log_path(job_id), "wb") as handle:
                handle.write(log.encode("utf-8"))
        if done is not None:
            claim.write_done(job_id, done)

    def make_session(self, name="orchard", output="pane output\n"):
        """A session record and buffer by hand — no tmux involved, which is the point.

        `sessions.read_stream` needs only these two files, so the byte-offset contract between
        the modules is exercised for real on a machine with no tmux at all (the jobs-only
        shape, OQ9).
        """
        sessions = api.sessions_module()
        self.assertIsNotNone(sessions, "galaxybrain.sessions must be installed for this test")
        sessions._write_record({"name": name, "runner": "testrunner", "kind": "pinned",
                                "created": now(), "tmux_created": "1",
                                "spec_sha256": "1" * 64})
        with open(sessions.stream_path(name), "wb") as handle:
            handle.write(output.encode("utf-8"))
        return sessions

    def write_state_file(self, name, text, mode=0o600):
        path = os.path.join(self.tmp, name)
        parent = os.path.dirname(path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, mode=0o700)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, mode)
        if os.name == "nt" and mode == 0o600:
            self.assertTrue(proc.restrict_windows_acl(path))
        return path


# ----- the registry ---------------------------------------------------------


class Registry(McpTestCase):

    def test_exactly_the_eight_contract_tools_in_order(self):
        self.assertEqual(EXPECTED_TOOLS, self.mcp.tool_names())
        self.assertEqual(8, len(self.mcp.TOOLS))

    def test_tools_list_returns_exactly_eight_well_formed_tools(self):
        result = self.request("tools/list")["result"]
        self.assertEqual(EXPECTED_TOOLS, [tool["name"] for tool in result["tools"]])
        for tool in result["tools"]:
            schema = tool["inputSchema"]
            self.assertEqual("object", schema["type"])
            self.assertFalse(schema["additionalProperties"],
                             "%s accepts unknown arguments, so a caller reaching for a "
                             "parameter this surface does not have would be ignored silently"
                             % tool["name"])
            for key in schema["required"]:
                self.assertIn(key, schema["properties"])
            self.assertTrue(tool["description"].strip())
            self.assertTrue(tool["title"].strip())

    def test_every_description_states_what_it_costs(self):
        """A model chooses a tool from its description; a name alone does not price the call."""
        for tool in self.mcp.TOOLS:
            self.assertIn("Cost:", tool.description,
                          "%s does not say what it costs" % tool.name)

    def test_the_two_credential_bearing_tools_say_so_in_their_descriptions(self):
        """CONTRACT §16.20: the exposure is stated, never redacted and never implied."""
        for name in ("fabric_job_log", "fabric_session_output"):
            description = self.mcp.TOOLS_BY_NAME[name].description
            self.assertIn("CREDENTIAL", description.upper())
            self.assertIn("16.20", description + self.mcp.CREDENTIAL_NOTE)

    def test_no_tool_declares_a_per_tool_switch(self):
        """A tool that can be turned on is a tool that shipped."""
        for tool in self.mcp.TOOLS:
            for field in ("enable", "disabl", "toggle"):
                self.assertNotIn(field, json.dumps(tool.to_dict()).lower(),
                                 "%s carries a switch-shaped field" % tool.name)


# ----- the omission, which is the point -------------------------------------


class WriteToolsAreAbsent(McpTestCase):
    """CONTRACT §12 and OPEN-QUESTIONS #4/#5, enforced rather than reviewed.

    Five independent assertions, because each one alone has a way to be satisfied by a file
    that still ships the capability: the registry could be right while a handler waits in the
    module namespace; the handlers could be gone while a commented registration waits to be
    uncommented; and a behavioural probe could pass against a server that would accept the tool
    under a different name.
    """

    def test_no_registered_tool_name_contains_a_write_verb(self):
        for name in self.mcp.tool_names():
            for verb in WRITE_VERBS:
                self.assertNotIn(verb, name.lower(),
                                 "%s reads as a mutation (%r)" % (name, verb))

    def test_the_two_gated_tools_are_not_registered_under_any_spelling(self):
        for name in ABSENT_TOOLS:
            self.assertNotIn(name, self.mcp.TOOLS_BY_NAME)
            error = self.call_error(name, {})
            self.assertEqual(-32602, error["code"])
            self.assertIn("unknown tool", error["message"])
            self.assertEqual(EXPECTED_TOOLS, error["data"]["available"])
            self.assertIn("docs/MCP.md", error["data"]["note"])

    def test_the_source_does_not_name_either_tool_anywhere(self):
        """Not even in a docstring: a name a person can grep for is a name they can revive.

        This is the assertion that makes the other four hard to defeat. There is no
        `fabric_post_*`/`fabric_cancel_*` token in the file, so there is no line to uncomment,
        no handler to re-reference, and no partially-written registration to finish. The full
        names live in `docs/MCP.md`, where the decision and its gate are on the record.
        """
        source = server_source()
        for name in ABSENT_TOOLS:
            self.assertNotIn(name, source)
        hits = re.findall(r"fabric_(?:%s)\w*" % "|".join(WRITE_VERBS), source)
        self.assertEqual([], hits,
                         "write-shaped tool identifiers in bin/gb-mcp: %s" % hits)

    def test_no_function_in_the_module_is_write_shaped(self):
        """The registry is not the only place a handler can hide — the namespace is one too."""
        tree = ast.parse(server_source(), MCP_PATH)
        defined = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.append(node.name)
        for name in defined:
            for verb in WRITE_VERBS:
                self.assertNotIn(verb, name.lower(),
                                 "%s is a write-shaped definition in bin/gb-mcp" % name)
        for attribute in dir(self.mcp):
            if not callable(getattr(self.mcp, attribute, None)):
                continue
            if attribute.startswith("fabric_") or attribute.startswith("tool_"):
                for verb in WRITE_VERBS:
                    self.assertNotIn(verb, attribute.lower())

    def test_no_comment_holds_a_disabled_registration(self):
        """Reads every comment token in the file, which is where a "for later" entry lives.

        Docstrings are not comments and are read by the previous test's grep instead, so the two
        together cover both ways of parking code in a file.
        """
        suspicious = []
        with open(MCP_PATH, "rb") as handle:
            for token in tokenize.tokenize(handle.readline):
                if token.type != tokenize.COMMENT:
                    continue
                body = token.string.lower()
                if "tool(" in body or "fabric_" in body or "register" in body:
                    suspicious.append((token.start[0], token.string))
        self.assertEqual([], suspicious,
                         "comment(s) that look like a parked registration: %s" % suspicious)

    def test_no_flag_anywhere_gates_a_tool_on_or_off(self):
        source = server_source()
        for needle in ("enabled", "disabled", "ENABLE_WRITE", "allow_write"):
            self.assertNotIn(needle, source,
                             "%r in bin/gb-mcp: an absence someone can flip in one line "
                             "is not a gate (CONTRACT §12)" % needle)

    def test_the_instructions_tell_the_model_the_surface_is_read_only(self):
        instructions = self.request("initialize", {})["result"]["instructions"]
        self.assertIn("Read-only", instructions)
        self.assertIn("docs/MCP.md", instructions)
        self.assertIn("OPEN-QUESTIONS #4", instructions)


# ----- handshake and protocol ------------------------------------------------


class Handshake(McpTestCase):

    def test_initialize_declares_tools_and_a_version(self):
        result = self.request("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual("2025-06-18", result["protocolVersion"])
        self.assertIn("tools", result["capabilities"])
        self.assertEqual("agent-fabric", result["serverInfo"]["name"])
        self.assertTrue(result["serverInfo"]["version"])

    def test_an_unknown_protocol_version_gets_the_one_this_server_speaks(self):
        """The spec's rule: the server states what it supports; the client decides."""
        result = self.request("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(self.mcp.PROTOCOL_VERSION, result["protocolVersion"])

    def test_initialize_without_params_still_answers(self):
        result = self.request("initialize")["result"]
        self.assertEqual(self.mcp.PROTOCOL_VERSION, result["protocolVersion"])

    def test_ping_is_an_empty_result(self):
        self.assertEqual({}, self.request("ping")["result"])

    def test_a_notification_is_never_answered(self):
        for message in ({"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "method": "notifications/whatever"},
                        {"jsonrpc": "2.0", "method": ""}):
            self.assertIsNone(self.mcp.handle(message),
                              "answered a notification: %s" % message)


class JsonRpcErrors(McpTestCase):

    def test_unknown_method_is_32601_and_names_what_exists(self):
        error = self.request("tools/enumerate")["error"]
        self.assertEqual(-32601, error["code"])
        self.assertIn("tools/call", error["data"]["supported"])

    def test_unknown_tool_is_32602(self):
        error = self.call_error("fabric_nonesuch", {})
        self.assertEqual(-32602, error["code"])

    def test_malformed_params_are_32602(self):
        # params not an object at all
        error = self.request("tools/call", "fabric_health")["error"]
        self.assertEqual(-32602, error["code"])
        # no tool name
        self.assertEqual(-32602, self.request("tools/call", {})["error"]["code"])
        # name of the wrong type
        self.assertEqual(-32602, self.request("tools/call", {"name": 7})["error"]["code"])
        # arguments of the wrong type
        error = self.call_error("fabric_health", "job_id=x")
        self.assertEqual(-32602, error["code"])
        self.assertIn("must be an object", error["message"])

    def test_a_missing_required_argument_is_32602_and_names_the_schema(self):
        error = self.call_error("fabric_get_job", {})
        self.assertEqual(-32602, error["code"])
        self.assertIn("missing required argument 'job_id'", error["message"])
        self.assertIn("job_id", error["data"]["inputSchema"]["required"])

    def test_an_unknown_argument_is_refused_rather_than_ignored(self):
        error = self.call_error("fabric_job_log", {"job_id": JOB_A, "spec": "{}"})
        self.assertEqual(-32602, error["code"])
        self.assertIn("unknown argument 'spec'", error["message"])
        self.assertIn("read-only", error["message"])

    def test_argument_types_are_enforced_including_bool_for_int(self):
        self.assertIn("must be integer",
                      self.call_error("fabric_job_log",
                                      {"job_id": JOB_A, "from": True})["message"])
        self.assertIn("must be string",
                      self.call_error("fabric_get_job", {"job_id": 5})["message"])
        self.assertIn(">= 0",
                      self.call_error("fabric_job_log",
                                      {"job_id": JOB_A, "from": -3})["message"])

    def test_invalid_json_is_32700_with_a_null_id(self):
        response = self.mcp.response_for("{not json")
        self.assertEqual(-32700, response["error"]["code"])
        self.assertIsNone(response["id"])

    def test_a_batch_is_refused_plainly(self):
        response = self.mcp.response_for('[{"jsonrpc":"2.0","id":1,"method":"ping"}]')
        self.assertEqual(-32600, response["error"]["code"])
        self.assertIn("batched", response["error"]["message"])

    def test_a_wrong_jsonrpc_version_is_32600(self):
        response = self.mcp.handle({"jsonrpc": "1.0", "id": 1, "method": "ping"})
        self.assertEqual(-32600, response["error"]["code"])

    def test_a_handler_that_explodes_becomes_32603_naming_only_the_type(self):
        """An arbitrary exception's text is not something this file can promise about."""
        def boom(arguments):
            raise RuntimeError("secret-looking detail nobody should paste")
        tool = self.mcp.TOOLS_BY_NAME["fabric_health"]
        saved = tool.handler
        tool.handler = boom
        try:
            error = self.call_error("fabric_health", {})
        finally:
            tool.handler = saved
        self.assertEqual(-32603, error["code"])
        self.assertIn("RuntimeError", error["message"])
        self.assertNotIn("secret-looking", json.dumps(error))


# ----- the eight tools against real state ------------------------------------


class HealthTool(McpTestCase):

    def test_health_is_the_same_payload_the_http_route_serves(self):
        """CONTRACT §16.24: one payload builder, so the MCP result cannot drift from the route."""
        payload = self.structured("fabric_health")
        expected = api.health_payload(self.mcp.local_context())
        self.assertEqual(sorted(expected), sorted(payload))
        self.assertEqual("testrunner", payload["runner"])
        self.assertTrue(payload["ok"])
        self.assertIn("total", payload["jobs"])
        self.assertIn("expires_at", payload["agent_auth"])
        self.assertEqual(["GET"], payload["methods"])

    def test_health_reports_no_bind_because_this_process_serves_no_socket(self):
        payload = self.structured("fabric_health")
        self.assertEqual({"addr": "", "port": 0}, payload["bind"])

    def test_health_counts_jobs_on_this_machine(self):
        self.make_job(JOB_A, done={"outcome": "done", "exit_code": 0})
        self.make_job(JOB_B)
        payload = self.structured("fabric_health")
        self.assertEqual(2, payload["jobs"]["total"])
        self.assertEqual(1, payload["jobs"]["done"])
        self.assertEqual(1, payload["jobs"]["claimed_not_done"])

    def test_health_never_mints_an_identity(self):
        """A read tool that generated a keypair would be a write with a friendly name."""
        from galaxybrain import transport
        self.structured("fabric_health")
        self.assertFalse(os.path.exists(transport.key_path()))
        self.assertFalse(os.path.exists(transport.token_path()))


class PreflightTool(McpTestCase):

    def test_preflight_returns_structured_checks_and_a_rendered_report(self):
        result = self.call("fabric_preflight")
        payload = result["structuredContent"]
        self.assertIn("checks", payload)
        self.assertIn("ok", payload)
        names = [check["name"] for check in payload["checks"]]
        for expected in ("python", "git", "bind", "token"):
            self.assertIn(expected, names)
        # The session substrate (check_tmux): psmux on Windows when present, and
        # the jobs-only `tmux` NOTE when absent, which is what a CI runner has.
        # This asserted a "sessions" check that ced8288 replaced; galaxy-brain's
        # CI never ran Windows, so the first monorepo run is what caught it.
        substrate = {"psmux", "tmux"} if os.name == "nt" else {"tmux"}
        self.assertTrue(substrate & set(names), names)
        for check in payload["checks"]:
            self.assertIn(check["status"], ("pass", "fail", "note"))
        self.assertIn("gb preflight", self.text(result))

    def test_preflight_reads_no_credential_value(self):
        self.write_state_file("token", "sentinel-token-value\n")
        self.write_state_file("runner.env", "SOME_NAME=sentinel-env-value\n")
        blob = json.dumps(self.call("fabric_preflight"), default=str)
        self.assertNotIn("sentinel-token-value", blob)
        self.assertNotIn("sentinel-env-value", blob)
        self.assertIn("value not read", blob)


class RunnersTool(McpTestCase):

    def test_the_inventory_is_returned_with_labels_parsed(self):
        self.write_state_file("runners",
                              "# comment\nSHA256:abc host-a os=linux,gpu=true\n"
                              "SHA256:def laptop os=darwin\n", mode=0o644)
        payload = self.structured("fabric_list_runners")
        self.assertEqual(2, payload["count"])
        self.assertEqual("host-a", payload["runners"]["SHA256:abc"]["name"])
        self.assertEqual({"os": "linux", "gpu": "true"},
                         payload["runners"]["SHA256:abc"]["labels"])
        self.assertTrue(payload["path"].startswith(self.tmp))

    def test_an_empty_inventory_is_an_answer_not_an_error(self):
        payload = self.structured("fabric_list_runners")
        self.assertEqual(0, payload["count"])
        self.assertEqual({}, payload["runners"])


class JobsTools(McpTestCase):

    def test_jobs_are_listed_newest_first_with_the_route_rows(self):
        self.make_job(JOB_A, done={"outcome": "done", "exit_code": 0})
        self.make_job(JOB_B)
        payload = self.structured("fabric_list_jobs")
        self.assertEqual(2, payload["count"])
        self.assertEqual([JOB_B, JOB_A], [row["job_id"] for row in payload["jobs"]])
        self.assertEqual("running", payload["jobs"][0]["state"])
        self.assertEqual("done", payload["jobs"][1]["state"])
        self.assertEqual("testrunner", payload["runner"])

    def test_limit_trims_the_rows_and_says_so_while_count_stays_true(self):
        self.make_job(JOB_A)
        self.make_job(JOB_B)
        payload = self.structured("fabric_list_jobs", {"limit": 1})
        self.assertEqual(2, payload["count"])
        self.assertEqual(1, payload["returned"])
        self.assertTrue(payload["truncated"])
        self.assertEqual([JOB_B], [row["job_id"] for row in payload["jobs"]])

    def test_a_refused_job_with_no_claim_is_still_listed(self):
        claim.write_done(JOB_A, {"outcome": "refused", "reason": "missing credential",
                                 "credential": "ORCHARD_API_KEY"})
        payload = self.structured("fabric_list_jobs")
        self.assertEqual([JOB_A], [row["job_id"] for row in payload["jobs"]])
        self.assertEqual("refused", payload["jobs"][0]["state"])

    def test_one_job_carries_spec_claim_child_result_and_log_size(self):
        self.make_job(JOB_A, spec={"version": 1, "job_id": JOB_A}, log="hello\n",
                      done={"outcome": "done", "exit_code": 0})
        payload = self.structured("fabric_get_job", {"job_id": JOB_A})
        self.assertEqual(JOB_A, payload["job_id"])
        self.assertEqual({"version": 1, "job_id": JOB_A}, payload["spec"])
        self.assertEqual(4242, payload["claim"]["pid"])
        self.assertEqual("9999", payload["child"]["pid_start"])
        self.assertEqual(0, payload["result"]["exit_code"])
        self.assertEqual(len("hello\n"), payload["log"]["bytes"])
        self.assertNotIn("hello", json.dumps(payload),
                         "the detail route must not carry log CONTENT")

    def test_an_unknown_job_is_a_tool_error_not_a_protocol_error(self):
        result = self.call("fabric_get_job", {"job_id": JOB_A})
        self.assertTrue(result["isError"])
        self.assertIn("no such job", self.text(result))

    def test_a_path_escaping_job_id_is_refused_with_a_reason(self):
        result = self.call("fabric_get_job", {"job_id": "../../etc/passwd"})
        self.assertTrue(result["isError"])
        self.assertIn("not a job id", self.text(result))


class JobLogTool(McpTestCase):

    def test_the_log_is_returned_as_text_with_byte_offsets(self):
        self.make_job(JOB_A, log="line one\nline two\n")
        result = self.call("fabric_job_log", {"job_id": JOB_A})
        self.assertEqual("line one\nline two\n", self.text(result))
        payload = result["structuredContent"]
        self.assertEqual(0, payload["offset"])
        self.assertEqual(len("line one\nline two\n"), payload["next_offset"])
        self.assertEqual(len("line one\nline two\n"), payload["size"])

    def test_reading_from_an_offset_resumes_exactly(self):
        self.make_job(JOB_A, log="line one\nline two\n")
        result = self.call("fabric_job_log", {"job_id": JOB_A, "from": len("line one\n")})
        self.assertEqual("line two\n", self.text(result))
        self.assertEqual(len("line one\n"), result["structuredContent"]["offset"])

    def test_the_result_restates_the_credential_boundary_beside_the_bytes(self):
        """The caveat travels with the content, not only with the tool description."""
        self.make_job(JOB_A, log="anything\n")
        payload = self.call("fabric_job_log", {"job_id": JOB_A})["structuredContent"]
        self.assertIn("16.20", payload["note"])
        self.assertIn("No redaction", payload["note"])

    def test_a_job_with_no_log_is_a_stated_tool_error(self):
        claim.write_done(JOB_A, {"outcome": "refused", "reason": "missing credential"})
        result = self.call("fabric_job_log", {"job_id": JOB_A})
        self.assertTrue(result["isError"])
        self.assertIn("no log for this job", self.text(result))

    def test_an_unsafe_job_id_cannot_read_another_file(self):
        outside = os.path.join(self.tmp, "outside.txt")
        with open(outside, "w", encoding="utf-8") as handle:
            handle.write("not a job log\n")
        result = self.call("fabric_job_log", {"job_id": "../outside"})
        self.assertTrue(result["isError"])
        self.assertNotIn("not a job log", self.text(result))


class SessionTools(McpTestCase):

    def test_sessions_are_listed_from_the_records_this_runner_wrote(self):
        self.make_session()
        payload = self.structured("fabric_list_sessions")
        self.assertEqual(1, payload["count"])
        row = payload["sessions"][0]
        self.assertEqual("orchard", row["name"])
        self.assertEqual("pinned", row["kind"])
        self.assertIsNone(row["live"],
                          "with tmux unavailable, liveness is unknown — not False")
        self.assertEqual("testrunner", payload["runner"])

    def test_session_output_is_read_once_with_offsets(self):
        self.make_session(output="pane output\n")
        result = self.call("fabric_session_output", {"name": "orchard"})
        self.assertEqual("pane output\n", self.text(result))
        payload = result["structuredContent"]
        self.assertEqual(0, payload["offset"])
        self.assertEqual(len("pane output\n"), payload["next_offset"])
        self.assertEqual(0, payload["stream_base"])
        self.assertEqual(len("pane output\n"), payload["stream_end"])
        self.assertIn("16.20", payload["note"])

    def test_session_output_resumes_from_an_offset(self):
        self.make_session(output="first\nsecond\n")
        result = self.call("fabric_session_output",
                          {"name": "orchard", "from": len("first\n")})
        self.assertEqual("second\n", self.text(result))

    def test_an_unknown_session_is_a_stated_tool_error(self):
        result = self.call("fabric_session_output", {"name": "nosuch"})
        self.assertTrue(result["isError"])
        self.assertIn("no such gb session", self.text(result))

    def test_reading_a_session_appends_nothing_to_the_bus(self):
        """CONTRACT §16.17: `api.py` is the one attach/detach emitter, and a one-shot read has
        no observer lifecycle to describe. A read-only server must also not write the bus."""
        self.make_session()
        self.call("fabric_session_output", {"name": "orchard"})
        self.call("fabric_list_sessions")
        self.assertFalse(os.path.exists(os.environ["FABRIC_BUS"]),
                         "the MCP server appended to the bus")

    def test_a_jobs_only_runner_says_sessions_are_unavailable(self):
        saved = api.sessions_module
        api.sessions_module = lambda: None
        self.addCleanup(setattr, api, "sessions_module", saved)
        for name, arguments in (("fabric_list_sessions", {}),
                                ("fabric_session_output", {"name": "orchard"})):
            result = self.call(name, arguments)
            self.assertTrue(result["isError"])
            self.assertIn("sessions are not available", self.text(result))


# ----- the sentinel sweep ----------------------------------------------------


class SentinelSweep(McpTestCase):
    """Plant fake credential values everywhere one can live; sweep every tool result.

    The inverse case is asserted too: a value a job PRINTED does come back through
    `fabric_job_log`. CONTRACT §16.20 rules that surface's boundary to be the bearer token and
    the tailnet rather than the file mode, and rejects redaction as false confidence — so the
    honest test is the one that proves the documented exposure exists, rather than a test that
    would quietly start failing the day somebody added a redactor nobody asked for.
    """

    SECRET = "SENTINEL-at-rest-3f8a1c-must-never-be-served"
    PRINTED = "SENTINEL-printed-by-the-job-9b2e4d"

    def plant(self):
        self.write_state_file("token", self.SECRET + "\n")
        self.write_state_file("runner.env", "ORCHARD_API_KEY=%s\n" % self.SECRET)
        self.write_state_file(os.path.join("peer", "key"),
                              "-----BEGIN PRIVATE KEY-----\n%s\n" % self.SECRET)
        self.write_state_file("credentials.json", json.dumps({"claudeAiOauth": {
            "accessToken": self.SECRET, "refreshToken": self.SECRET,
            "expiresAt": (now() + 86400) * 1000,
            "refreshTokenExpiresAt": (now() + 86400 * 30) * 1000,
            "subscriptionType": "max"}}))
        self.write_state_file("runners", "SHA256:abc host-a os=linux\n", mode=0o644)
        self.write_state_file("admitted-peers", "SHA256:abc host-a\n", mode=0o644)
        self.make_job(JOB_A, spec={"version": 1, "needs": ["ORCHARD_API_KEY"]},
                      log="starting\nexport KEY=%s\ndone\n" % self.PRINTED,
                      done={"outcome": "done", "exit_code": 0})
        self.make_session(output="pane says %s\n" % self.PRINTED)

    def every_result(self):
        self.plant()
        calls = (("fabric_health", {}),
                 ("fabric_preflight", {}),
                 ("fabric_list_runners", {}),
                 ("fabric_list_jobs", {}),
                 ("fabric_get_job", {"job_id": JOB_A}),
                 ("fabric_job_log", {"job_id": JOB_A}),
                 ("fabric_list_sessions", {}),
                 ("fabric_session_output", {"name": "orchard"}))
        self.assertEqual(sorted(EXPECTED_TOOLS), sorted(name for name, _ in calls),
                         "the sweep must cover every registered tool")
        return dict((name, self.call(name, arguments)) for name, arguments in calls)

    def test_no_secret_at_rest_appears_in_any_tool_result(self):
        results = self.every_result()
        for name, result in results.items():
            self.assertNotIn(self.SECRET, json.dumps(result, default=str),
                             "%s served a credential value that was never printed" % name)

    def test_the_agent_auth_field_carries_timestamps_and_nothing_else(self):
        self.plant()
        auth = self.structured("fabric_health")["agent_auth"]
        self.assertTrue(auth["present"])
        self.assertEqual("max", auth["subscription"])
        self.assertNotIn(self.SECRET, json.dumps(auth))
        for key in auth:
            self.assertIn(key, ("present", "expires_at", "refresh_expires_at",
                                "subscription", "source", "state", "path", "detail", "note"),
                          "unexpected agent_auth key %r — check it is not a token" % key)

    def test_the_job_log_does_serve_what_the_job_printed(self):
        """CONTRACT §16.20, stated as a test rather than as a hope."""
        self.plant()
        result = self.call("fabric_job_log", {"job_id": JOB_A})
        self.assertIn(self.PRINTED, self.text(result))

    def test_the_job_detail_and_list_never_carry_log_content(self):
        self.plant()
        for name, arguments in (("fabric_list_jobs", {}),
                                ("fabric_get_job", {"job_id": JOB_A})):
            self.assertNotIn(self.PRINTED, json.dumps(self.call(name, arguments), default=str),
                             "%s leaked log content" % name)

    def test_a_needs_name_is_reported_while_its_value_is_not(self):
        """`needs:` carries NAMES (CONTRACT §0.5) — the name is safe, the value never is."""
        self.plant()
        payload = self.structured("fabric_get_job", {"job_id": JOB_A})
        self.assertEqual(["ORCHARD_API_KEY"], payload["spec"]["needs"])
        self.assertNotIn(self.SECRET, json.dumps(payload))


# ----- the real transport ----------------------------------------------------


class RealSubprocess(unittest.TestCase):
    """The server as a child process over stdin/stdout, and through a symlink.

    An in-process `handle()` call exercises neither the newline framing nor the `realpath`
    bootstrap. The symlink is the installed shape (`~/.local/bin/gb-mcp` -> the checkout),
    and `abspath` in place of `realpath` breaks exactly there and nowhere else — the bug W2-E
    found in `bin/gb`, reproduced here so it cannot come back in this file. The symlink is
    created inside a `mkdtemp`, never in `~/.local/bin` (CONTRACT §0.2).
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fabric-mcp-proc-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self):
        env = dict(os.environ)
        env["GB_STATE"] = os.path.join(self.tmp, "state")
        env["FABRIC_STATE"] = os.path.join(self.tmp, "state")
        env["GB_BUS"] = os.path.join(self.tmp, "state", "events.jsonl")
        env["FABRIC_BUS"] = os.path.join(self.tmp, "state", "events.jsonl")
        env["FABRIC_AGENT_CREDENTIALS"] = os.path.join(self.tmp, "state", "credentials.json")
        env["GB_TMUX"] = os.path.join(self.tmp, "no-such-tmux")
        env["FABRIC_TMUX"] = os.path.join(self.tmp, "no-such-tmux")
        env["FABRIC_RUNNER_NAME"] = "testrunner"
        env.pop("PYTHONPATH", None)          # no wrapper may be doing the import for us
        return env

    def drive(self, executable, messages):
        """Send newline-delimited JSON-RPC to a real child and parse the frames it writes."""
        payload = "".join(json.dumps(message) + "\n" for message in messages)
        proc = subprocess.Popen([sys.executable, executable], cwd=self.tmp, env=self.env(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        stdout, stderr = proc.communicate(payload.encode("utf-8"), timeout=120)
        self.assertEqual(0, proc.returncode,
                         "gb-mcp exited %s: %s"
                         % (proc.returncode, stderr.decode("utf-8", "replace")))
        frames = [json.loads(line) for line in stdout.decode("utf-8").splitlines() if line.strip()]
        return frames, stderr.decode("utf-8", "replace")

    def test_the_handshake_and_eight_tools_over_a_real_pipe(self):
        frames, stderr = self.drive(MCP_PATH, [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18",
                        "clientInfo": {"name": "test", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "fabric_list_jobs", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "fabric_health", "arguments": {}}},
        ])
        # Four responses, not five: the notification is answered with silence.
        self.assertEqual([1, 2, 3, 4], [frame["id"] for frame in frames])
        self.assertEqual(EXPECTED_TOOLS,
                         [tool["name"] for tool in frames[1]["result"]["tools"]])
        jobs = frames[2]["result"]["structuredContent"]
        self.assertEqual(0, jobs["count"])
        self.assertTrue(frames[3]["result"]["structuredContent"]["ok"])
        self.assertEqual("", stderr.strip(),
                         "the server wrote to stderr: %r" % stderr)

    def test_a_write_tool_call_is_refused_by_the_running_process(self):
        frames, _stderr = self.drive(MCP_PATH, [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": ABSENT_TOOLS[0], "arguments": {"repo": "x"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": ABSENT_TOOLS[1], "arguments": {"job_id": JOB_A}}},
        ])
        for frame in frames[1:]:
            self.assertEqual(-32602, frame["error"]["code"])
            self.assertIn("unknown tool", frame["error"]["message"])

    def test_errors_and_survival_across_a_bad_line(self):
        """One malformed line must not end the session: a client's next request still works."""
        payload = ("not json\n"
                   + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "nope"}) + "\n"
                   + "\n"
                   + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}) + "\n")
        proc = subprocess.Popen([sys.executable, MCP_PATH], cwd=self.tmp, env=self.env(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        stdout, _stderr = proc.communicate(payload.encode("utf-8"), timeout=120)
        frames = [json.loads(line) for line in stdout.decode("utf-8").splitlines() if line.strip()]
        self.assertEqual(3, len(frames))
        self.assertEqual(-32700, frames[0]["error"]["code"])
        self.assertEqual(-32601, frames[1]["error"]["code"])
        self.assertEqual({}, frames[2]["result"])

    def test_the_server_runs_through_a_symlink_in_another_directory(self):
        link_dir = os.path.join(self.tmp, "bin")
        os.makedirs(link_dir)
        link = os.path.join(link_dir, "gb-mcp")
        try:
            os.symlink(MCP_PATH, link)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows Developer Mode/symlink privilege is unavailable")
            raise
        frames, _stderr = self.drive(link, [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
        self.assertEqual(EXPECTED_TOOLS,
                         [tool["name"] for tool in frames[0]["result"]["tools"]])

    def test_list_tools_prints_the_read_only_registry_for_a_human(self):
        proc = subprocess.Popen([sys.executable, MCP_PATH, "--list-tools"],
                                cwd=self.tmp, env=self.env(),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = proc.communicate(timeout=120)
        self.assertEqual(0, proc.returncode, stderr.decode("utf-8", "replace"))
        payload = json.loads(stdout.decode("utf-8"))
        self.assertTrue(payload["readOnly"])
        self.assertEqual(8, payload["count"])
        self.assertEqual(EXPECTED_TOOLS, [tool["name"] for tool in payload["tools"]])

    def test_the_entry_point_is_executable_with_the_right_shebang(self):
        self.assertTrue(os.access(MCP_PATH, os.X_OK), "bin/gb-mcp must be executable")
        with open(MCP_PATH, "r", encoding="utf-8") as handle:
            self.assertEqual("#!/usr/bin/env python3", handle.readline().strip())

    def test_the_bootstrap_uses_realpath_and_not_abspath(self):
        """The symlink test proves the behaviour; this names the cause for the next reader."""
        source = server_source()
        self.assertIn("os.path.realpath(__file__)", source)
        self.assertNotIn("os.path.abspath(__file__)", source)


# ----- documentation ---------------------------------------------------------


class Documentation(unittest.TestCase):
    """`docs/MCP.md` is held to CONTRACT §14, and §12 makes one section mandatory."""

    def setUp(self):
        self.assertTrue(os.path.exists(DOC_PATH), "docs/MCP.md is missing")
        with open(DOC_PATH, "r", encoding="utf-8") as handle:
            self.doc = handle.read()

    def test_every_shipped_tool_is_documented(self):
        for name in EXPECTED_TOOLS:
            self.assertIn(name, self.doc, "%s is not in docs/MCP.md" % name)

    def test_the_absent_write_tools_are_named_with_their_gate(self):
        """§12: say why they are absent rather than leaving a mystery."""
        for name in ABSENT_TOOLS:
            self.assertIn(name, self.doc)
        self.assertIn("OPEN-QUESTIONS", self.doc)
        self.assertIn("#4", self.doc)
        self.assertIn("#5", self.doc)
        self.assertIn("Not built", self.doc)

    def test_the_credential_boundary_is_stated(self):
        self.assertIn("16.20", self.doc)
        for name in ("fabric_job_log", "fabric_session_output"):
            self.assertIn(name, self.doc)

    def test_registration_with_claude_code_is_documented(self):
        self.assertIn("claude mcp add", self.doc)

    def test_errors_and_result_shapes_are_documented(self):
        for needle in ("-32601", "-32602", "-32700", "-32603", "structuredContent",
                       "isError", "tools/call", "tools/list", "initialize"):
            self.assertIn(needle, self.doc, "docs/MCP.md does not document %s" % needle)


if __name__ == "__main__":
    unittest.main()
