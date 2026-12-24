#!/usr/bin/env python3
"""console_check.py: the operator console stays what its slices say it is: a page over documented routes with ONE write.

    python3 tools/console_check.py            exit 1 on any finding
    python3 tools/console_check.py --selftest the check, proven against planted faults

Reads brainstem/web/ui/console.{html,css,js} and console-model.js as text (nothing is run) and fails when:

  * a route the script requests with GET is not a documented GET route in brainstem/docs/API.md;
  * THE ONE WRITE (slice B, the chat button) is anything but this: exactly one `method:` in console.js, its
    value POST, on the path /api/send (a documented POST route), with the X-Stem-Client header and a JSON
    Content-Type, inside the function `send`, which is called from nowhere but the button's click handler;
  * any of the four files can write another way or run foreign code: PUT/PATCH/DELETE, a second POST,
    XMLHttpRequest, sendBeacon, innerHTML/outerHTML/insertAdjacentHTML, document.write, eval, new Function;
  * any file names an external http(s) URL (the page is same-origin only);
  * the HTML points at a /ui/ file that does not exist;
  * the CSS uses a var(--token) it does not define.
  * a source the page pulls (`pull("key", ...)`) has no error branch: no read of `state.errors.key` anywhere, so a
    failed source would show as an empty one (slice A1: every panel tells a real zero from a failure), or the page
    never says "(unavailable)" for a number whose source failed;
  * a read panel (screen, transcript) whose `pullX` has no `.catch` into an `error` view, or whose panel never shows
    `v.error`.

Answers and raw keys are later slices; this is the tripwire that keeps the console from growing a second
write unreviewed.

THE COCKPIT (index.html and every app*.js beside it; Operator Console v2 LAP 0) is read the same way, and fails when:

  * a write is not one of EXACTLY the six that exist: POST /api/send, /api/board/answer, /api/plan/<x>,
    /api/upload, /api/logout, /api/cloud/stop (COCKPIT_POSTS; the last only inside requestStop, below), each also a documented POST route; any other method; a `method:` whose
    value or path this check cannot read; a fetch() anywhere but the one api() helper (which adds X-Stem-Client to
    every non-GET); XMLHttpRequest, sendBeacon, document.write, eval or new Function;
  * innerHTML / outerHTML / insertAdjacentHTML is used at all (COCKPIT_INNERHTML_MAX is 0 since the CSP, condition C2
    of the security review of cockpit asks Part B), and, named separately so that a raised ceiling could never reach
    them, any of the three inside an ask-card, Inbox, thread/transcript or session-view function (ASK_THREAD_FUNCS);
    one of those functions missing is a finding too, so a rename cannot void the rule;
  * a GET it requests (api() with no method, EventSource) is not a documented GET route in brainstem/docs/API.md;
    a path built at run time counts as <x> in its place (`/api/screen/${k}` is /api/screen/<x>), and the query is
    not part of the route;
  * index.html names an external http(s) URL or points at a /ui/ file that does not exist.

THE CONTENT-SECURITY-POLICY (condition C2) is read from bin/stemd's source and the pages, and fails when:

  * COCKPIT_CSP is not exactly EXPECTED_CSP: the review's literal policy plus the one documented extension,
    img-src 'self' https: (an ask's images are https URLs on other hosts; an image cannot run script);
  * Handler does not override end_headers to send Content-Security-Policy: COCKPIT_CSP unconditionally and then end
    the headers (the one place every response, HTML or not, gets it), or the header is sent anywhere else;
  * a text/html response is built outside class Handler (outside a selftest), so it could miss the override;
  * a page the daemon serves (index.html, console.html, UNLOCK_PAGE) carries something the policy refuses: an inline
    <script> (one with no src), a <style> block, a style= attribute, an on*= handler, a javascript: URL, or an
    external stylesheet; or a script sets a style attribute as a string, passes setTimeout/setInterval a string, or
    names javascript:.

THE SIGNING CALL (condition C2, prepared before any key exists): crypto.subtle (WebCrypto) is named only in
SIGN_MODULE (web/ui/askkey.js) and, there, sign is called once, inside SIGN_FN; SIGN_FN is referenced outside the
module only by an import and by exactly ONE call, inside a function whose name starts with `confirm`, and that
function is called from nowhere but one click handler (never a timer, never on load). Until the module exists the
same rule means: no crypto.subtle and no SIGN_FN anywhere.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UI = os.path.join(ROOT, "brainstem", "web", "ui")
FILES = ("console.html", "console.css", "console.js", "console-model.js")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FORBIDDEN = (
    (r"\b(?:PUT|PATCH|DELETE)\b", "a write verb"),
    (r"XMLHttpRequest", "XMLHttpRequest"), (r"sendBeacon", "sendBeacon"),
    (r"\.innerHTML|\.outerHTML|insertAdjacentHTML", "HTML injection (use textContent)"),
    (r"document\.write", "document.write"), (r"\beval\s*\(|new\s+Function\b", "dynamic code"),
    (r"https?://", "an external URL"))


def documented_get_routes():
    import route_drift
    stemd = route_drift.load_stemd()
    with open(route_drift.API, encoding="utf-8") as f:
        return {p for m, p in stemd.documented_routes(f.read()) if m == "GET"}


def requested_routes(js):
    """Path literals the script hands to getJSON/pull/EventSource, and to fetch WITHOUT a method (GETs)."""
    out = []
    for m in re.finditer(r"""(?:getJSON|EventSource|pull)\s*\(\s*(?:["'][\w-]+["']\s*,\s*)?["'](/[^"'?]*)""", js):
        out.append(m.group(1))
    for m in re.finditer(r"""\bfetch\s*\(\s*["'](/[^"'?]*)["']\s*,?\s*(\{[^}]*\})?""", js):
        if not (m.group(2) and "method" in m.group(2)):
            out.append(m.group(1))
    return out


def documented_prefix(path, documented):
    """A request built at run time ("/api/screen/" + a session name) is documented only when a GET route is that
    literal prefix, ending in "/", plus ONE parameter segment (/api/screen/<x>). Nothing else widens."""
    return path.endswith("/") and any(re.fullmatch(re.escape(path) + r"<[\w-]+>", d) for d in documented)


def documented_post_routes():
    import route_drift
    stemd = route_drift.load_stemd()
    with open(route_drift.API, encoding="utf-8") as f:
        return {p for m, p in stemd.documented_routes(f.read()) if m == "POST"}


# ---- the cockpit -------------------------------------------------------------------------------------------------
COCKPIT_POSTS = ("/api/send", "/api/board/answer", "/api/plan/<x>", "/api/upload", "/api/logout",
                 "/api/cloud/stop")     # the sixth, added narrowly: only inside the Cloud block's requestStop (cockpit_cloud_findings)
COCKPIT_INNERHTML_MAX = 0       # 2026-12-01: 22 in code; v2 LAP 5 moved 11 to el() + textContent; the CSP (C2) the last 10
# Ask-card, Inbox, thread/transcript and session-view code: innerHTML is refused inside each by name, whatever the ceiling.
ASK_THREAD_FUNCS = ("el", "clampEl", "renderSessAsks", "turnEl", "threadAskCard", "turnsFrag", "paintChat",
                    "paintChatFromPane", "askCard", "fillAskMedia", "loadAskMedia", "inboxCard", "plainAskRow",
                    "renderAsks", "renderSession", "sgrNodes", "drawRemoteScreen", "renderRemote", "renderSessCtx",
                    "paintSessionTranscript", "paintSession")
COCKPIT_FORBIDDEN = (
    (r"XMLHttpRequest", "XMLHttpRequest"), (r"sendBeacon", "sendBeacon"),
    (r"document\.write", "document.write"), (r"\beval\s*\(|new\s+Function\b", "dynamic code"))
INNERHTML = r"\.innerHTML\b|\.outerHTML\b|insertAdjacentHTML"


def cockpit_names(ui_files):
    """index.html and every app*.js under web/ui."""
    return ["index.html"] + sorted(n for n in ui_files if re.fullmatch(r"app[\w.-]*\.js", n))


def strip_code(name, text):
    """The text with its comments removed: /* */ and <!-- --> everywhere, // lines in a script."""
    code = re.sub(r"/\*.*?\*/|<!--.*?-->", "", text, flags=re.S)
    if name.endswith(".js"):
        code = re.sub(r"(?m)^\s*//.*$", "", code)
        code = re.sub(r"(?<![:\\\"'`])//[^\n\"'`]*$", "", code, flags=re.M)
    return code


def _balanced(code, i):
    """The text of the {...} that opens at code[i] (strings are not special-cased: options objects here hold none
    with a brace in them), or None."""
    depth = 0
    for j in range(i, len(code)):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return code[i:j + 1]
    return None


def first_arg(rest):
    """(literal, joined, end) for a call's first argument: the leading string literal or template, whether a
    `+ expr` follows it, and where the argument ends (at its top-level `,` or `)`). None when it does not start with
    a literal."""
    m = re.match(r"""\s*(["'`])(.*?)\1""", rest, re.S)
    if not m:
        return None
    i, depth, joined = m.end(), 0, False
    while i < len(rest):
        ch = rest[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif ch == "," and depth == 0:
            break
        elif ch == "+" and depth == 0:
            joined = True
        i += 1
    return m.group(2), joined, i


def route_of(arg):
    """The route a first argument names: a literal or template, `${...}` and a trailing `+ expr` each one <x>, the
    query dropped. None when the argument is not a literal this check can read."""
    got = first_arg(arg)
    if not got:
        return None
    path = re.sub(r"\$\{[^}]*\}", "<x>", got[0]).split("?", 1)[0]
    if got[1] and path.endswith("/"):
        path += "<x>"
    return path


def cockpit_calls(code):
    """[(kind, route or None, method or None, raw first argument)] for every api(...), fetch(...) and EventSource."""
    out = []
    for m in re.finditer(r"\b(api|fetch|EventSource)\s*\(", code):
        if m.group(1) == "api" and re.search(r"function\s+$", code[:m.start()]):
            continue                                   # the helper's own definition
        rest = code[m.end():]
        route = route_of(rest)
        method = None
        got = first_arg(rest)
        after = re.match(r",\s*", rest[got[2]:]) if got else None
        if after and rest[got[2] + after.end():got[2] + after.end() + 1] == "{":
            opts = _balanced(rest, got[2] + after.end()) or ""
            mm = re.search(r"\bmethod\s*:\s*([^,}\s]+)", opts)
            method = mm.group(1) if mm else None
        out.append((m.group(1), route, method, rest[:60].strip()))
    return out


def cockpit_findings(files, documented, post_routes, ui_files):
    """[str] for the cockpit. `files` is {name: text} for cockpit_names(); `documented` the documented GET routes."""
    out, inner = [], 0
    for name in cockpit_names(ui_files):
        if name not in files:
            out.append("%s is missing" % name)
    for name, text in sorted(files.items()):
        code = strip_code(name, text)
        inner += len(re.findall(INNERHTML, code))
        for rx, what in COCKPIT_FORBIDDEN + ((r"https?://", "an external URL"),):
            if re.search(rx, code):
                out.append("%s: %s (%r)" % (name, what, re.search(rx, code).group(0)))
        if name == "index.html":
            for ref in re.findall(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", code):
                if ref.startswith("/ui/") and ref[len("/ui/"):] not in ui_files:
                    out.append("index.html points at %s, which does not exist" % ref)
            continue
        methods_seen = 0
        for kind, route, method, raw in cockpit_calls(code):
            if kind == "fetch":
                if not re.match(r"path\s*,\s*opts\s*\)", raw):
                    out.append("%s: fetch(%s...) outside the one api() helper: every request goes through api(), "
                               "which adds X-Stem-Client to a write" % (name, raw[:30]))
                continue
            if route is None:
                out.append("%s: %s(%s...) names its route in a way this check cannot read: use a literal path"
                           % (name, kind, raw[:30]))
                continue
            if method is not None:
                methods_seen += 1
            if method is None:
                if route not in documented:
                    out.append("%s requests %s, which is not a documented GET route in brainstem/docs/API.md" % (name, route))
            elif method != '"POST"':
                out.append("%s: %s %s: the cockpit writes with POST and nothing else" % (name, method, route))
            elif route not in COCKPIT_POSTS:
                out.append("%s POSTs to %s, which is not one of the cockpit's six writes %s" % (name, route, list(COCKPIT_POSTS)))
            elif route not in post_routes:
                out.append("%s POSTs to %s, which is not a documented POST route in brainstem/docs/API.md" % (name, route))
        total = len(re.findall(r"\bmethod\s*:", code))
        if total != methods_seen:
            out.append("%s has %d `method:` but only %d belong to an api() call this check can read: a request is "
                       "being built some other way" % (name, total, methods_seen))
    if inner > COCKPIT_INNERHTML_MAX:
        out.append("the cockpit uses innerHTML/outerHTML/insertAdjacentHTML %d times, over its ceiling of %d: render "
                   "the new text with textContent (the count may only go down)" % (inner, COCKPIT_INNERHTML_MAX))
    return out


def cockpit_cloud_findings(files, documented):
    """The cockpit's Cloud block (the sidebar foot's Runners block): where it sits, that the part that draws a
    file's strings is text only, and that its ONE write is narrow. Fires on:
      * the Cloud block (id=sec-cloud) is not inside <nav id="rail"> after #sessions;
      * /ui/console-model.js is not loaded before the app.js module (the rules live in it, node-tested);
      * in app.js's Cloud code (cEl .. renderQueue): innerHTML / outerHTML / insertAdjacentHTML; a request to
        anything but GET /api/cloud and POST /api/cloud/stop; a /api/cloud that API.md does not document; a block
        that does not draw from ConsoleModel.cloudView;
      * THE ONE WRITE: not exactly one `method:` in the block, POST, to /api/cloud/stop, inside requestStop; a
        second mention of /api/cloud/stop anywhere else in app.js; requestStop called from anywhere but a click
        handler (never on load, never a timer); api() no longer adding X-Stem-Client to a write."""
    out = []
    idx, app = files.get("index.html", ""), files.get("app.js", "")
    rail = idx.find('<nav id="rail"')
    rail_end = idx.find("</nav>", rail) if rail >= 0 else -1
    cloud = idx.find('id="sec-cloud"', rail) if rail >= 0 else -1
    if rail < 0 or not (0 < cloud < rail_end) or cloud < idx.find('id="sessions"', rail):
        out.append("index.html: the Cloud block (id=sec-cloud) is not inside the sidebar (<nav id=rail>) after #sessions")
    model, mod = idx.find("/ui/console-model.js"), idx.find("/ui/app.js")
    if model < 0 or mod < 0 or model > mod:
        out.append("index.html: /ui/console-model.js is not loaded before /ui/app.js (the Cloud rules live in it)")
    a, b = app.find("function cEl("), app.find("function renderQueue(")
    if a < 0 or b < a:
        return out + ["app.js: the Cloud block (cEl .. renderQueue) is missing"]
    block = strip_code("app.js", app[a:b])
    if re.search(INNERHTML, block):
        out.append("app.js: the Cloud block uses HTML injection (a file's strings are text only: textContent)")
    got = set(re.findall(r"""api\(\s*["']([^"']+)["']""", block))
    if got != {"/api/cloud", "/api/cloud/stop"}:
        out.append("app.js: the Cloud block requests %s, not only /api/cloud and /api/cloud/stop" % sorted(got))
    if "/api/cloud" not in documented:
        out.append("app.js: /api/cloud is not a documented GET route in API.md")
    methods = re.findall(r"""\bmethod\s*:\s*["']?([A-Za-z]+)""", block)
    fn = re.search(r"async function requestStop\(.*?\n}\n", block, re.S)
    if methods != ["POST"]:
        out.append("app.js: the Cloud block must have exactly one write, a POST (found %s)" % (methods or "none"))
    if not fn or not re.search(r"""api\(\s*["']/api/cloud/stop["']\s*,\s*\{\s*method\s*:\s*["']POST["']""", fn.group(0)):
        out.append("app.js: the one Cloud write is not POST /api/cloud/stop inside requestStop")
    if len(re.findall(r"/api/cloud/stop", strip_code("app.js", app))) != 1:
        out.append("app.js: /api/cloud/stop is named outside the one requestStop call")
    calls = len(re.findall(r"\brequestStop\(", block)) - 1          # the definition is one match
    clicked = 0
    for m in re.finditer(r"""addEventListener\(\s*["']click["']""", block):
        clicked += len(re.findall(r"\brequestStop\(", block[m.end():block.find("});", m.end()) + 3]))
    if calls != 1 or clicked != 1:
        out.append("app.js: requestStop must be called exactly once, from a click handler (calls %d, from a click %d)" % (calls, clicked))
    if re.search(r"set(?:Interval|Timeout)\([^)]*requestStop|requestAnimationFrame\([^)]*requestStop", block):
        out.append("app.js: requestStop is called from a timer")
    if '"X-Stem-Client"' not in strip_code("app.js", app):
        out.append("app.js: api() no longer adds X-Stem-Client to a write")
    if "ConsoleModel.cloudView(" not in block:
        out.append("app.js: the Cloud block does not draw from ConsoleModel.cloudView (its rules are the tested ones)")
    return out


# ---- condition C2: the ask paths, the Content-Security-Policy, the signing call ------------------------------------
STEMD = os.path.join(ROOT, "brainstem", "bin", "stemd")
EXPECTED_CSP = ("default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                "img-src 'self' https:")
CSP_WEAK = ("'unsafe-inline'", "'unsafe-eval'", "'unsafe-hashes'", "'strict-dynamic'", "'wasm-unsafe-eval'",
            "data:", "blob:", "*")
SIGN_MODULE = "askkey.js"
SIGN_FN = "signAnswer"


def js_function(code, name):
    """The text of top-level `function name(` .. its closing `}` at column 0, or None."""
    m = re.search(r"(?m)^(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", code)
    if not m:
        return None
    end = re.search(r"(?m)^}", code[m.end():])
    return code[m.start():m.end() + (end.end() if end else len(code))]


def ask_path_findings(app):
    """innerHTML inside any ASK_THREAD_FUNCS function of app.js, or one of them missing."""
    out, code = [], strip_code("app.js", app)
    for name in ASK_THREAD_FUNCS:
        body = js_function(code, name)
        if body is None:
            out.append("app.js: %s is missing (an ask-card/thread function the innerHTML rule names; rename it here too)" % name)
        elif re.search(INNERHTML, body):
            out.append("app.js: %s uses HTML injection: ask, thread and session text is untrusted, textContent only" % name)
    return out


def markup_findings(name, html):
    """What the CSP refuses in a page: inline script/style, style= and on*= attributes, javascript:, a foreign sheet."""
    out, code = [], re.sub(r"<!--.*?-->", "", html, flags=re.S)
    for tag in re.findall(r"<script\b[^>]*>", code, re.I):
        if not re.search(r"\bsrc\s*=", tag, re.I):
            out.append("%s: an inline <script> (the CSP's script-src 'self' refuses it: a file under /ui/)" % name)
    checks = ((r"<style\b", "a <style> block"), (r"\sstyle\s*=", "a style= attribute"),
              (r"\son[a-z]+\s*=", "an inline on*= handler"), (r"javascript:", "a javascript: URL"),
              (r"""<link\b[^>]*href\s*=\s*["'](?:https?:)?//""", "a foreign stylesheet"))
    for rx, what in checks:
        if re.search(rx, code, re.I):
            out.append("%s: %s, which the cockpit's CSP refuses" % (name, what))
    return out


def script_csp_findings(name, js):
    out, code = [], strip_code(name, js)
    checks = ((r"""setAttribute\(\s*["']style["']""", "a style attribute set as a string (use el.style.x)"),
              (r"""\.style\s*=\s*["'`]|cssText""", "a style string (use el.style.x)"),
              (r"""set(?:Timeout|Interval)\(\s*["'`]""", "a timer given a string (that is eval)"),
              (r"javascript:", "a javascript: URL"),
              (r"""["'`][^"'`\n]*<[a-z][^>]*\s(?:style|on[a-z]+)\s*=""", "markup carrying style= or on*= in a string"))
    for rx, what in checks:
        if re.search(rx, code):
            out.append("%s: %s, which the cockpit's CSP refuses" % (name, what))
    return out


def _stemd_tree(src):
    import ast
    tree = ast.parse(src)
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child.parent = node
    return tree


def _str_of(node):
    """A string constant, or an implicit/explicit concatenation of them; None otherwise."""
    import ast
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _str_of(node.left), _str_of(node.right)
        return None if a is None or b is None else a + b
    return None


def csp_findings(src):
    """[str] for bin/stemd's source text: the policy string, the end_headers override, where HTML is built, and the
    unlock page's markup."""
    import ast
    out = []
    tree = _stemd_tree(src)
    consts = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            consts[node.targets[0].id] = _str_of(node.value)
    csp = consts.get("COCKPIT_CSP")
    if csp is None:
        out.append("stemd: COCKPIT_CSP is not a module-level string constant")
    else:
        for weak in CSP_WEAK:
            if re.search(r"(?:^|\s)" + re.escape(weak) + r"(?:;|\s|$)", csp):
                out.append("stemd: COCKPIT_CSP allows %s: the review's policy forbids widening script, and nothing "
                           "else is widened without the review" % weak)
        if csp != EXPECTED_CSP:
            out.append("stemd: COCKPIT_CSP is %r, not the reviewed %r (a change goes to the review first, then here and "
                       "in SECURITY.md)" % (csp, EXPECTED_CSP))
    handler = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler"), None)
    if handler is None:
        return out + ["stemd: class Handler is missing"]
    ends = [n for n in handler.body if isinstance(n, ast.FunctionDef) and n.name == "end_headers"]
    ok = False
    if len(ends) == 1:
        body = [b for b in ends[0].body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
        if len(body) == 2 and all(isinstance(b, ast.Expr) and isinstance(b.value, ast.Call) for b in body):
            first, second = ast.unparse(body[0].value), ast.unparse(body[1].value)
            ok = (first == "self.send_header('Content-Security-Policy', COCKPIT_CSP)"
                  and second in ("BaseHTTPRequestHandler.end_headers(self)", "super().end_headers()"))
    if not ok:
        out.append("stemd: Handler.end_headers must be exactly send_header('Content-Security-Policy', COCKPIT_CSP) and "
                   "then the base end_headers, unconditionally (the one place every response gets the CSP)")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "Content-Security-Policy" in node.value and not _inside(node, ends[0] if ends else None) \
                    and not _in_selftest(node):
                out.append("stemd: Content-Security-Policy is named outside Handler.end_headers (line %d): one policy, "
                           "one place" % node.lineno)
            if "text/html" in node.value and not _inside(node, handler) and not _in_selftest(node):
                out.append("stemd: a text/html response is built outside class Handler (line %d), where the CSP "
                           "override does not reach" % node.lineno)
    page = consts.get("UNLOCK_PAGE")
    if page is None:
        out.append("stemd: UNLOCK_PAGE is not a module-level string constant")
    else:
        out += markup_findings("stemd UNLOCK_PAGE", page)
    return out


def _inside(node, outer):
    while node is not None:
        if node is outer:
            return True
        node = getattr(node, "parent", None)
    return False


def _in_selftest(node):
    import ast
    while node is not None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and "selftest" in node.name:
            return True
        node = getattr(node, "parent", None)
    return False


def sign_findings(scripts):
    """[str]. `scripts` is {name: text} for every .js under web/ui (the module included when it exists)."""
    out, confirms = [], []
    for name, text in sorted(scripts.items()):
        code = strip_code(name, text)
        if name == SIGN_MODULE:
            fn = js_function(re.sub(r"(?m)^export\s+", "", code), SIGN_FN)
            signs = re.findall(r"\bsubtle\s*(?:\.\s*sign\b|\[)", code)
            if fn is None:
                out.append("%s: no function %s (the module's one signing function)" % (name, SIGN_FN))
            elif len(signs) != 1 or len(re.findall(r"\bsubtle\s*(?:\.\s*sign\b|\[)", fn)) != 1:
                out.append("%s: crypto.subtle.sign must be called exactly once, inside %s (found %d)"
                           % (name, SIGN_FN, len(signs)))
            continue
        if re.search(r"\bsubtle\b", code):
            out.append("%s: names crypto.subtle; WebCrypto lives only in %s" % (name, SIGN_MODULE))
        refs = [m for m in re.finditer(r"\b" + SIGN_FN + r"\b", code)
                if not re.search(r"\bimport\s*\{[^}]*$", code[:m.start()])]
        for m in refs:
            if not re.match(r"\s*\(", code[m.end():]):
                out.append("%s: %s is referenced without being called (an alias could be called from anywhere)"
                           % (name, SIGN_FN))
                continue
            owner = None
            for f in re.finditer(r"(?m)^(?:async\s+)?function\s+(\w+)\s*\(", code[:m.start()]):
                owner = f.group(1)
            confirms.append((name, owner))
    if len(confirms) > 1 or (confirms and not (confirms[0][1] or "").startswith("confirm")):
        out.append("%s may be called exactly once, from a confirm* function (found %s)" % (SIGN_FN, confirms))
    elif confirms:
        name, owner = confirms[0]
        code = strip_code(name, scripts[name])
        calls = len(re.findall(r"\b" + owner + r"\s*\(", code)) - 1     # the definition is one match
        clicked = 0
        for m in re.finditer(r"""addEventListener\(\s*["']click["']""", code):
            clicked += len(re.findall(r"\b" + owner + r"\b", code[m.end():code.find("});", m.end()) + 3]))
        handlers = len(re.findall(r"\b" + owner + r"\b", code)) - 1
        if calls + (handlers - calls) != 1 or clicked != 1:
            out.append("%s: %s must be reached from exactly one click handler and nowhere else (references %d, from a "
                       "click %d)" % (name, owner, handlers, clicked))
        if re.search(r"(?:set(?:Interval|Timeout)|requestAnimationFrame)\([^)]*\b" + owner, code):
            out.append("%s: %s is called from a timer" % (name, owner))
    elif SIGN_MODULE in scripts:
        pass                                    # a module nobody calls signs nothing
    return out


def read_ui_scripts(ui_files):
    out = {}
    for n in sorted(ui_files):
        if n.endswith(".js"):
            with open(os.path.join(UI, n), encoding="utf-8") as f:
                out[n] = f.read()
    return out


def c2_findings(stemd_src, pages, scripts):
    """Everything condition C2 adds: `pages` {name: html} for index.html and console.html, `scripts` every web/ui .js."""
    out = csp_findings(stemd_src)
    for name, html in sorted(pages.items()):
        out += markup_findings(name, html)
    for name, js in sorted(scripts.items()):
        out += script_csp_findings(name, js)
    out += ask_path_findings(scripts.get("app.js", ""))
    out += sign_findings(scripts)
    return out


def read_c2(ui_files):
    with open(STEMD, encoding="utf-8") as f:
        src = f.read()
    pages = {}
    for n in ("index.html", "console.html"):
        with open(os.path.join(UI, n), encoding="utf-8") as f:
            pages[n] = f.read()
    return src, pages, read_ui_scripts(ui_files)


def c2_selftest(ui):
    src, pages, scripts = read_c2(ui)
    clean = c2_findings(src, pages, scripts)
    assert clean == [], clean

    def b_src(old, new):
        assert old in src, "the check's anchor moved: %r" % old
        return c2_findings(src.replace(old, new, 1), pages, scripts)

    def b_page(name, old, new):
        assert old in pages[name], "the check's anchor moved: %r" % old
        return c2_findings(src, dict(pages, **{name: pages[name].replace(old, new, 1)}), scripts)

    def b_js(name, extra="", old=None, new=None, more=None):
        sc = dict(scripts)
        if old:
            assert old in sc[name], "the check's anchor moved: %r" % old
            sc[name] = sc[name].replace(old, new, 1)
        else:
            sc[name] = sc.get(name, "") + "\n" + extra
        sc.update(more or {})
        return c2_findings(src, pages, sc)
    csp_line = "\"base-uri 'none'; frame-ancestors 'none'; img-src 'self' https:\")"
    send = "self.send_header(\"Content-Security-Policy\", COCKPIT_CSP)\n        BaseHTTPRequestHandler.end_headers(self)"
    mod = ("export async function signAnswer(key, bytes) {\n  return crypto.subtle.sign({ name: \"ECDSA\", hash: "
           "\"SHA-256\" }, key, bytes);\n}\n")
    confirm = ("async function confirmAnswer(ev) {\n  const sig = await signAnswer(k, b);\n}\n"
               "go.addEventListener(\"click\", (ev) => { confirmAnswer(ev); });\n")
    unlock_tail = '<script src="/unlock.js"></script>\n"""'
    planted = {
        "script-src widened": (b_src(csp_line, csp_line.replace("img-src", "script-src 'self' 'unsafe-inline'; img-src")), "allows 'unsafe-inline'"),
        "eval allowed": (b_src("\"default-src 'self'; script-src 'self'; ", "\"default-src 'self'; script-src 'self' 'unsafe-eval'; "), "allows 'unsafe-eval'"),
        "the policy shortened": (b_src(" frame-ancestors 'none';", ""), "not the reviewed"),
        "img-src any scheme": (b_src(csp_line, csp_line.replace("img-src 'self' https:", "img-src *")), "allows *"),
        "the override removed": (b_src("    def end_headers(self):", "    def end_headers_off(self):"), "Handler.end_headers must be"),
        "the header made conditional": (b_src(send, "if self.path.endswith('.html'):\n            " + send.replace("\n        B", "\n        B")), "Handler.end_headers must be"),
        "a different policy value": (b_src(send, send.replace("COCKPIT_CSP", "\"default-src *\"")), "Handler.end_headers must be"),
        "a second CSP header elsewhere": (b_src("    def _unlock_asset(self, path):", "    def _x(self):\n        self.send_header('Content-Security-Policy', \"default-src *\")\n\n    def _unlock_asset(self, path):"), "named outside Handler.end_headers"),
        "HTML built outside Handler": (b_src("class SessionStore:", "def page():\n    return 'text/html'\n\n\nclass SessionStore:"), "outside class Handler"),
        "an inline script in the unlock page": (b_src(unlock_tail, unlock_tail.replace('<script src="/unlock.js"></script>', "<script>go()</script>")), "inline <script>"),
        "a <style> block in the unlock page": (b_src('<link rel="stylesheet" href="/unlock.css">', "<style>b{}</style>"), "a <style> block"),
        "an inline script in index.html": (b_page("index.html", "</body>", "<script>x()</script></body>"), "inline <script>"),
        "an inline handler in index.html": (b_page("index.html", 'id="sess-screen"', 'id="sess-screen" onclick="x()"'), "on*= handler"),
        "a style attribute in console.html": (b_page("console.html", "<body", '<body style="color:red"'), "a style= attribute"),
        "a javascript: link in console.html": (b_page("console.html", "</body>", '<a href="javascript:x()">x</a></body>'), "javascript: URL"),
        "style= in an HTML string": (b_js("app.js", 'const t = "<span style=\\"color:red\\">x</span>";'), "markup carrying"),
        "style set as a string": (b_js("app.js", 'n.setAttribute("style", "color:red");'), "style attribute set as a string"),
        "a timer given a string": (b_js("app.js", 'setTimeout("go()", 10);'), "timer given a string"),
        "innerHTML in an ask card": (b_js("app.js", old="function askCard(ask) {", new="function askCard(ask) {\n  host.innerHTML = ask.text;"), "askCard uses HTML injection"),
        "innerHTML in the thread": (b_js("app.js", old="function turnEl(t, agent) {", new="function turnEl(t, agent) {\n  x.insertAdjacentHTML(\"beforeend\", t.text);"), "turnEl uses HTML injection"),
        "an ask function renamed": (b_js("app.js", old="function inboxCard(row) {", new="function inboxCard2(row) {"), "inboxCard is missing"),
        "WebCrypto outside the module": (b_js("app.js", "crypto.subtle.sign(a, k, b);"), "names crypto.subtle"),
        "a sign call outside the module, module present": (b_js("app.js", "crypto.subtle.sign(a, k, b);", more={SIGN_MODULE: mod}), "names crypto.subtle"),
        "two sign calls in the module": (b_js(SIGN_MODULE, mod + "function other() { return crypto.subtle.sign(a, k, b); }\n"), "exactly once"),
        "the module's sign outside signAnswer": (b_js(SIGN_MODULE, mod.replace("signAnswer", "signIt")), "no function signAnswer"),
        "signAnswer from a non-confirm function": (b_js("app.js", "function render() { signAnswer(k, b); }", more={SIGN_MODULE: mod}), "from a confirm* function"),
        "signAnswer called twice": (b_js("app.js", confirm + "function render() { signAnswer(k, b); }", more={SIGN_MODULE: mod}), "exactly once"),
        "signAnswer aliased": (b_js("app.js", confirm + "window.s = signAnswer;", more={SIGN_MODULE: mod}), "without being called"),
        "the confirm handler on load": (b_js("app.js", confirm + "confirmAnswer();", more={SIGN_MODULE: mod}), "exactly one click handler"),
        "the confirm handler on a timer": (b_js("app.js", confirm + "setTimeout(() => confirmAnswer(), 5);", more={SIGN_MODULE: mod}), "exactly one click handler"),
        "the confirm handler on the wrong event": (b_js("app.js", confirm.replace('"click"', '"change"'), more={SIGN_MODULE: mod}), "exactly one click handler"),
    }
    for what, (got, expect) in planted.items():
        assert any(expect in g for g in got), "planted C2 fault not caught (%s): %s" % (what, got)
    # the prepared rule passes a well-formed module with one confirm call from one click; comments may say anything
    assert b_js("app.js", "import { signAnswer } from \"/ui/askkey.js\";\n" + confirm, more={SIGN_MODULE: mod}) == [], \
        "one confirm handler, one click: clean"
    assert b_js("app.js", "// crypto.subtle.sign and innerHTML in a comment\n/* signAnswer() <script>x</script> */") == [], \
        "comments are not code"
    return len(planted) + 2


# ---- no private panel in the cockpit (UX item 0, 2026-12-09) -----------------------------------------------------
# The author's private panel is not part of the product. The cockpit's files (every text file under web/ui, comments
# included) may not name it, its domain, or the link-out it used to have; and stemd's /api/asks may not grow an origin
# for one. Narrow on purpose: the generic English word "overview" in lower case passes, a capitalised "Overview" (the
# panel's proper name) does not, and there is none in the cockpit today.
#
# The author's domain is not written here (Bosun's nit N-a on 53e2ecb5: a regex-escaped domain is a form f3 does not catch,
# so this file would carry it into a public port). It is read at run time from the ONE place the tree records it,
# tools/f3_gate.py's READABLE pattern "domain" (with its fault-test plant), so this check refuses exactly what f3 calls the
# domain, case-insensitively, and fails loudly if that pattern is ever gone rather than silently checking less.
def _f3_domain():
    """(compiled domain pattern, a planted string it matches), both from tools/f3_gate.py."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_f3_gate_terms", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                                  "f3_gate.py"))
    f3 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(f3)
    rx = dict(f3.READABLE).get("domain")
    plant = f3.PLANTS.get("domain")
    if rx is None or not plant or not rx.search(plant) or not (rx.flags & re.I):
        raise SystemExit("console_check: tools/f3_gate.py no longer records the author's domain as READABLE['domain'] "
                         "(case-insensitive, with a matching plant); the no-private-panel check cannot run without it")
    return rx, plant


DOMAIN_RX, DOMAIN_PLANT = _f3_domain()
PANEL_TERMS = (
    (DOMAIN_RX, "the author's domain"),
    (re.compile(r"\bOverview\b"), "the private panel's name"),
    (re.compile(r"overview_origin|overviewAskUrl", re.I), "the link out to the private panel"),
)


def panel_findings(ui_texts, stemd_src):
    """[str]. `ui_texts` {name: text} for every web/ui file; `stemd_src` stemd's source."""
    out = []
    for name, text in sorted(ui_texts.items()):
        for rx, what in PANEL_TERMS:
            m = rx.search(text)
            if m:
                out.append("%s:%d names %s (%r): the cockpit links to nothing outside the product"
                           % (name, text[:m.start()].count("\n") + 1, what, m.group(0)))
    m = re.search(r'\n    if op == "asks":\n(.*?)\n    if op == ', stemd_src, re.S)
    if not m:
        out.append("stemd: the asks op (`if op == \"asks\":` in handle()) was not found")
    elif re.search(r"origin|dict\(", m.group(1)):
        out.append("stemd: /api/asks adds a field to the asks fold (an origin, or dict(...)); it serves the fold as-is")
    return out


def read_panel(ui_files):
    texts = {}
    for n in sorted(ui_files):
        p = os.path.join(UI, n)
        if os.path.isfile(p) and n.endswith((".js", ".css", ".html")):
            with open(p, encoding="utf-8") as f:
                texts[n] = f.read()
    with open(STEMD, encoding="utf-8") as f:
        return texts, f.read()


def panel_selftest(ui):
    texts, src = read_panel(ui)
    clean = panel_findings(texts, src)
    assert clean == [], clean
    asks = re.search(r'\n    if op == "asks":\n(.*?)\n    if op == ', src, re.S).group(1)
    planted = {
        "a link label": (dict(texts, **{"app.js": texts["app.js"] + '\nel("a", "x", "Answer this on Overview");'}), src,
                         "private panel's name"),
        "a comment": (dict(texts, **{"app.css": texts["app.css"] + "\n/* as Overview draws it */"}), src, "private panel's name"),
        "the domain": (dict(texts, **{"index.html": texts["index.html"] + "\n<!-- %s -->" % DOMAIN_PLANT}), src, "domain"),
        "the domain, case changed": (dict(texts, **{"index.html": texts["index.html"] + "\n<!-- %s -->" % DOMAIN_PLANT.swapcase()}),
                                     src, "domain"),
        "the helper": (dict(texts, **{"console-model.js": texts["console-model.js"] + "\nfunction overviewAskUrl() {}"}), src,
                       "link out"),
        "an origin on /api/asks": (texts, src.replace(asks, asks.replace("return read_fold(", "return dict(origin=o) or read_fold(", 1), 1),
                                   "serves the fold as-is"),
    }
    for what, (t, sv, expect) in planted.items():
        got = panel_findings(t, sv)
        assert any(expect in g for g in got), "planted panel fault not caught (%s): %s" % (what, got)
    assert panel_findings(dict(texts, **{"app.js": texts["app.js"] + "\n// an overview of the rail"}), src) == [], \
        "the generic word passes"
    return len(planted) + 1


def cockpit_innerhtml(files):
    return sum(len(re.findall(INNERHTML, strip_code(n, t))) for n, t in files.items())


def read_cockpit(ui_files):
    files = {}
    for name in cockpit_names(ui_files):
        p = os.path.join(UI, name)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                files[name] = f.read()
    return files


def write_findings(js, post_routes):
    """The one allowed write, and nothing else that writes. `js` has its comments stripped."""
    out = []
    methods = re.findall(r"\bmethod\s*:\s*([^,}\s]+)", js)
    if methods != ['"POST"']:
        out.append("console.js has %d request method(s) %r; exactly one, \"POST\", is allowed" % (len(methods), methods))
        return out
    m = re.search(r"\bfetch\s*\(\s*[\"'](/[^\"'?]*)[\"']\s*,\s*\{(.*?)\}\s*\)", js, re.S)
    if not m:
        return out + ["console.js: the POST is not a fetch(path, {...}) call this check can read"]
    path, opts = m.group(1), m.group(2)
    if path != "/api/send":
        out.append("console.js POSTs to %s; only /api/send is allowed" % path)
    if path not in post_routes:
        out.append("console.js POSTs to %s, which is not a documented POST route in brainstem/docs/API.md" % path)
    if "X-Stem-Client" not in opts:
        out.append("console.js's POST carries no X-Stem-Client header (the daemon's CSRF gate)")
    if not re.search(r"Content-Type[\"']?\s*:\s*[\"']application/json[\"']", opts):
        out.append("console.js's POST is not application/json")
    if len(re.findall(r"\bsend\s*\(", js)) != 1:         # the definition `function send()` and nothing else
        out.append("console.js calls send() from somewhere: it may run only from the button's click handler")
    if not re.search(r"addEventListener\(\s*[\"']click[\"']\s*,\s*send\s*\)", js):
        out.append("console.js's send is not wired to a click handler")
    if re.search(r"(?:setInterval|setTimeout)\s*\(\s*send\b", js):
        out.append("console.js runs send on a timer")
    return out


def error_branch_findings(js_code):
    """Every `pull("key", path)` must have a place that READS `state.errors.key` (not just sets or deletes it)."""
    out = []
    for key in sorted(set(re.findall(r"""\bpull\(\s*["'](\w+)["']""", js_code))):
        reads = [m for m in re.finditer(r"state\.errors\." + key + r"\b(?!\s*=[^=])", js_code)
                 if not js_code[:m.start()].rstrip().endswith("delete")]
        if not reads:
            out.append("console.js pulls %s but never reads state.errors.%s: a failure would show as an empty panel" % (key, key))
    if js_code and "(unavailable)" not in js_code:
        out.append("console.js never says (unavailable): a number whose source failed must not read as a zero")
    return out


def read_panel_findings(js_code):
    """The read panels that are not pull() sources (screen, transcript): each `function pullX()` must catch a failure into
    an `error` view, and the panel that reads that view must show `v.error` (so a failed read is not a blank pane)."""
    out = []
    for m in re.finditer(r"function (pull[A-Z]\w*)\(\)\s*\{(.*?)\n  \}", js_code, re.S):
        name, body = m.group(1), m.group(2)
        keys = re.findall(r"state\.(\w+) = v\b", body)
        if not keys:
            continue
        if ".catch(" not in body or "{ error:" not in body:
            out.append("console.js %s never turns a failed read into an error view (no .catch building { error: ... })" % name)
        for key in sorted(set(keys)):
            seg = re.search(r"var v = state\." + key + r";(.*?)\n  \}", js_code, re.S)
            if not seg or not re.search(r"if \(v\.error\)", seg.group(1)):
                out.append("console.js reads state.%s but its panel never shows v.error: a failed read would be a blank pane" % key)
    return out


def findings(files, documented, ui_files, post_routes=frozenset(('/api/send',))):
    """[str]. `files` is {name: text}; `ui_files` the names present under web/ui."""
    out = []
    for name in FILES:
        if name not in files:
            out.append("%s is missing" % name)
    for name, text in files.items():
        code = text if not name.endswith((".js", ".css", ".html")) else re.sub(
            r"/\*.*?\*/|<!--.*?-->", "", text, flags=re.S)
        if name.endswith(".js"):
            code = re.sub(r"(?m)^\s*//.*$", "", code)
        for rx, what in FORBIDDEN:
            for m in re.finditer(rx, code):
                line = code[:m.start()].count("\n") + 1
                out.append("%s: %s (%r)" % (name, what, m.group(0)))
                break
    js = files.get("console.js", "")
    js_code = re.sub(r"(?m)^\s*//.*$", "", re.sub(r"/\*.*?\*/", "", js, flags=re.S))
    if js:
        out += write_findings(js_code, post_routes)
    for path in requested_routes(js_code):
        if path not in documented and not documented_prefix(path, documented):
            out.append("console.js requests %s, which is not a documented GET route in brainstem/docs/API.md" % path)
    out += error_branch_findings(js_code)
    out += read_panel_findings(js_code)
    html = files.get("console.html", "")
    for ref in re.findall(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", html):
        if ref.startswith("/ui/") and ref[len("/ui/"):] not in ui_files:
            out.append("console.html points at %s, which does not exist" % ref)
    css = files.get("console.css", "")
    defined = set(re.findall(r"(--[\w-]+)\s*:", css))
    for used in sorted(set(re.findall(r"var\(\s*(--[\w-]+)", css)) - defined):
        out.append("console.css uses var(%s), which it does not define" % used)
    if "●" not in files.get("console-model.js", "") or "✓" not in files.get("console-model.js", ""):
        out.append("console-model.js does not carry BRAND.md's status glyphs")
    return out


def read_all():
    files = {}
    for name in FILES:
        p = os.path.join(UI, name)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                files[name] = f.read()
    return files


def selftest():
    docs, posts = documented_get_routes(), documented_post_routes()
    assert "/api/fleet" in docs and "/events" in docs, sorted(docs)[:5]
    assert "/api/send" in posts, sorted(posts)
    files, ui = read_all(), set(os.listdir(UI))
    clean = findings(files, docs, ui, posts)
    assert clean == [], clean

    def broken(name, extra, old=None, new=None):
        f = dict(files)
        f[name] = f[name].replace(old, new, 1) if old else f[name] + "\n" + extra
        return findings(f, docs, ui, posts)

    post_block = ('fetch("/api/send", { method: "POST", credentials: "same-origin", cache: "no-store",\n'
                  '        headers: { "Content-Type": "application/json", "X-Stem-Client": "console" },')
    assert post_block in files["console.js"], "the check's anchor moved"
    got = broken("console.js", 'fetch("/api/press", { method: "POST", headers: {} });')
    assert any("exactly one" in g for g in got), ("a second write", got)
    got = broken("console.js", "", post_block, post_block.replace("/api/send", "/api/enqueue"))
    assert any("only /api/send" in g for g in got), ("the alias route", got)
    got = broken("console.js", "", post_block, post_block.replace("/api/send", "/api/press"))
    assert any("only /api/send" in g for g in got), ("a documented write that is not the one", got)
    got = broken("console.js", "", post_block, post_block.replace("/api/send", "/api/nope"))
    assert any("only /api/send" in g for g in got) and any("not a documented POST" in g for g in got), got
    got = broken("console.js", "", post_block, post_block.replace('"POST"', '"PUT"'))
    assert any("exactly one" in g for g in got) or any("write verb" in g for g in got), ("PUT", got)
    got = broken("console.js", "", post_block, post_block.replace(', "X-Stem-Client": "console"', ""))
    assert any("X-Stem-Client" in g for g in got), ("no CSRF header", got)
    got = broken("console.js", "", post_block, post_block.replace("application/json", "text/plain"))
    assert any("not application/json" in g for g in got), ("content type", got)
    got = broken("console.js", "window.setInterval(send, 1000);")
    assert any("calls send()" in g for g in got) or any("timer" in g for g in got), ("send on a timer", got)
    got = broken("console.js", "send();")
    assert any("calls send()" in g for g in got), ("send called directly", got)
    got = broken("console.js", "", 'addEventListener("click", send)', 'addEventListener("change", send)')
    assert any("click handler" in g for g in got), ("not click", got)
    assert any("not a documented GET route" in g for g in broken("console.js", 'getJSON("/api/send");')), "GET of a POST route"
    assert any("not a documented GET route" in g for g in broken("console.js", 'getJSON("/api/nope");')), "undocumented route"
    # a prefix completed at run time is documented only as <documented prefix>/<one param>
    assert broken("console.js", 'getJSON("/api/screen/" + encodeURIComponent(k));') == [], "the screen read"
    assert any("not a documented GET route" in g for g in broken("console.js", 'getJSON("/api/nope/" + k);')), \
        "an undocumented dynamic prefix"
    assert any("not a documented GET route" in g for g in broken("console.js", 'getJSON("/api/fleet/" + k);')), \
        "a documented route with no parameter form is not a prefix"
    assert any("not a documented GET route" in g for g in broken("console.js", 'new EventSource("/api/nope");')), "stream route"
    assert any("HTML injection" in g for g in broken("console.js", "x.innerHTML = y;")), "innerHTML"
    assert any("external URL" in g for g in broken("console.js", 'var u = "https://example.com/a";')), "external"
    assert any("external URL" in g for g in broken("console.html", '<script src="http://cdn.test/x.js"></script>')), "html external"
    assert any("does not exist" in g for g in broken("console.html", '<script src="/ui/missing.js"></script>')), "missing file"
    assert any("does not define" in g for g in broken("console.css", "a { color: var(--nope); }")), "css token"
    assert any("dynamic code" in g for g in broken("console-model.js", "eval('1');")), "eval"
    assert any("write verb" in g for g in broken("console-model.js", "var m = 'DELETE';")), "a write verb in the model"
    # A1: a pulled source with no error branch, and a page that never says (unavailable)
    got = broken("console.js", 'pull("jobs2", "/api/fleet");')
    assert any("pulls jobs2 but never reads state.errors.jobs2" in g for g in got), ("a source with no error branch", got)
    got = broken("console.js", "", 'if (state.errors.queue) { q.appendChild(el("p", "err", state.errors.queue)); return; }', "")
    assert any("pulls queue but never reads" in g for g in got), ("the queue panel lost its error branch", got)
    got = broken("console.js", "", "(unavailable)", "(n/a)")
    assert any("never says (unavailable)" in g for g in got), ("no unavailable marker", got)
    assert broken("console.js", 'pull("fleet2", "/api/fleet"); if (state.errors.fleet2) { note(b, "err", "x"); }') == [], "a read counts"
    # A1, the two read panels that are not pull() sources
    got = broken("console.js", "", ".catch(function (e) {\n      var v = e && e.body && e.body.error ? M.screenText(e.body)", ".then(function (e) {\n      var v = e && e.body && e.body.error ? M.screenText(e.body)")
    assert any("pullScreen never turns a failed read" in g for g in got), ("screen without a catch", got)
    got = broken("console.js", "", "    if (v.error) { s.pre.textContent = \"\"; s.status.textContent = v.error; return; }\n    s.pre.textContent = v.text; s.status.textContent = v.meta;\n  }\n  function pullTranscript",
                 "    s.pre.textContent = v.text; s.status.textContent = v.meta;\n  }\n  function pullTranscript")
    assert any("state.transcript" in g and "v.error" in g for g in got), ("the transcript panel hides its error", got)
    # a comment may SAY these things; only code is checked
    assert broken("console.js", "// a PUT would be wrong here\n/* innerHTML is banned; method: PUT */") == [], "comments are not code"
    f = dict(files)
    del f["console.html"]
    assert any("console.html is missing" in g for g in findings(f, docs, ui, posts)), "missing file reported"
    n = cockpit_selftest(docs, posts, ui)
    c2 = c2_selftest(ui)
    pn = panel_selftest(ui)
    print("console_check selftest: ok (the console's one write is pinned; 29 planted faults caught; the cockpit's six "
          "writes and innerHTML ceiling are pinned; %d planted cockpit faults caught; the CSP, the ask paths and the "
          "signing call (C2): %d planted faults caught; no private panel in the cockpit: %d planted faults caught; the "
          "clean tree is clean)" % (n, c2, pn))
    return 0


def cockpit_selftest(docs, posts, ui):
    files = read_cockpit(ui)
    clean = cockpit_findings(files, docs, posts, ui)
    assert clean == [], clean
    assert cockpit_innerhtml(files) == COCKPIT_INNERHTML_MAX, ("the ceiling is the count", cockpit_innerhtml(files))
    send = 'api("/api/send", { method: "POST", headers: { "Content-Type": "application/json" },'
    assert send in files["app.js"], "the check's anchor moved"

    def broken(extra="", old=None, new=None, name="app.js", post_routes=posts):
        f = dict(files)
        f[name] = f[name].replace(old, new, 1) if old else f[name] + "\n" + extra
        return cockpit_findings(f, docs, post_routes, ui)

    planted = {
        "a seventh write, to a documented POST": (broken('api("/api/press", { method: "POST", body: "{}" });'), "not one of the cockpit's six"),
        "a write to an undocumented route": (broken('api("/api/nope", { method: "POST", body: "{}" });'), "not one of the cockpit's six"),
        "one of the six undocumented": (broken(post_routes=posts - {"/api/logout"}), "not a documented POST"),
        "the stop write undocumented": (broken(post_routes=posts - {"/api/cloud/stop"}), "not a documented POST"),
        "a PUT": (broken(old=send, new=send.replace('"POST"', '"PUT"')), "POST and nothing else"),
        "a method this check cannot read": (broken(old=send, new=send.replace('"POST"', "verb")), "POST and nothing else"),
        "options built elsewhere": (broken('const o = { method: "POST" }; api("/api/send", o);'), "built some other way"),
        "a fetch outside api()": (broken('fetch("/api/send", { method: "POST" });'), "outside the one api() helper"),
        "a route this check cannot read": (broken("api(where);"), "cannot read"),
        "one more innerHTML": (broken("x.innerHTML = y;"), "over its ceiling"),
        "one more insertAdjacentHTML": (broken('x.insertAdjacentHTML("beforeend", y);'), "over its ceiling"),
        "an undocumented GET": (broken('api("/api/nope");'), "not a documented GET"),
        "an undocumented GET built at run time": (broken("api(`/api/nope/${k}`);"), "not a documented GET"),
        "a GET of a POST-only route": (broken('api("/api/upload");'), "not a documented GET"),
        "an undocumented stream": (broken('new EventSource("/api/nope");'), "not a documented GET"),
        "XMLHttpRequest": (broken("new XMLHttpRequest();"), "XMLHttpRequest"),
        "sendBeacon": (broken('navigator.sendBeacon("/api/send", b);'), "sendBeacon"),
        "eval": (broken("eval(s);"), "dynamic code"),
        "an external URL in the page": (broken('<script src="https://cdn.test/x.js"></script>', name="index.html"), "external URL"),
        "a /ui/ file that does not exist": (broken('<script src="/ui/missing.js"></script>', name="index.html"), "does not exist"),
    }
    for what, (got, expect) in planted.items():
        assert any(expect in g for g in got), "planted cockpit fault not caught (%s): %s" % (what, got)
    # the count may go DOWN; comments may SAY these things; a documented GET built at run time is fine
    assert cockpit_innerhtml(files) == 0, "the ceiling is 0: there is no innerHTML left to lower"
    assert broken("// x.innerHTML = y; method: PUT; fetch('https://x.test')\n/* api(\"/api/nope\") */") == [], "comments are not code"
    assert broken("api(`/api/screen/${k}?lines=9`);") == [], "a documented GET built at run time"
    f = dict(files)
    del f["index.html"]
    assert any("index.html is missing" in g for g in cockpit_findings(f, docs, posts, ui)), "missing page reported"
    cl = cockpit_cloud_findings(files, docs)
    assert cl == [], cl

    def cloud(name="app.js", old=None, new=None, d=docs):
        f = dict(files)
        assert old in f[name], "the check's anchor moved: %r" % old
        f[name] = f[name].replace(old, new, 1)
        return cockpit_cloud_findings(f, d)
    moved = files["index.html"].replace('<div id="sec-cloud"', '<div id="sec-cloud-x"', 1)
    planted_cloud = {
        "the block moved out of the sidebar": (cockpit_cloud_findings(dict(files, **{"index.html": files["index.html"].replace('<nav id="rail"', '<nav id="rail-x"', 1)}), docs), "not inside the sidebar"),
        "the block removed from the page": (cockpit_cloud_findings(dict(files, **{"index.html": moved}), docs), "not inside the sidebar"),
        "the model script missing": (cloud("index.html", '<script src="/ui/console-model.js"></script>', ""), "not loaded before"),
        "innerHTML of the file's text": (cloud(old="host.textContent = v.text;", new="host.innerHTML = v.text;"), "HTML injection"),
        "a second request": (cloud(old='api("/api/cloud");', new='api("/api/cloud"); api("/api/press");'), "not only /api/cloud"),
        "a second write": (cloud(old='api("/api/cloud");', new='api("/api/cloud", { method: "POST" });'), "exactly one write"),
        "a PUT": (cloud(old='{ method: "POST", headers', new='{ method: "PUT", headers'), "exactly one write"),
        "the write moved to another path": (cloud(old='api("/api/cloud/stop", { method: "POST"', new='api("/api/cloud/start", { method: "POST"'), "not only /api/cloud"),
        "the stop route named elsewhere": (cockpit_cloud_findings(dict(files, **{"app.js": files["app.js"] + "\nconst x = '/api/cloud/stop';"}), docs), "named outside"),
        "requestStop on load": (cloud(old="function renderCloud(force) {", new="requestStop('i-0abc12345', 'x');\nfunction renderCloud(force) {"), "exactly once, from a click"),
        "requestStop on a timer": (cloud(old="function renderCloud(force) {", new="setInterval(() => requestStop('i-0abc12345', 'x'), 1000);\nfunction renderCloud(force) {"), "exactly once, from a click"),
        "wired to the wrong event": (cloud(old='go.addEventListener("click", ', new='go.addEventListener("change", '), "exactly once, from a click"),
        "no CSRF header": (cloud(old='"X-Stem-Client"', new='"X-Other"'), "no longer adds X-Stem-Client"),
        "an undocumented GET": (cloud(d=docs - {"/api/cloud"}, old="ConsoleModel.cloudView(", new="ConsoleModel.cloudView("), "not a documented GET"),
        "rules re-derived outside the model": (cloud(old="ConsoleModel.cloudView(", new="cloudViewLocal("), "does not draw from"),
    }
    for what, (got, expect) in planted_cloud.items():
        assert any(expect in g for g in got), "planted Cloud fault not caught (%s): %s" % (what, got)
    assert cloud(old="function renderCloud(force) {", new="// innerHTML and method: POST in a comment\nfunction renderCloud(force) {") == [], "comments are not code"
    return len(planted) + len(planted_cloud) + 2


def main(argv):
    if argv == ["--selftest"]:
        return selftest()
    if argv:
        sys.stderr.write(__doc__)
        return 2
    ui = set(os.listdir(UI))
    docs, posts = documented_get_routes(), documented_post_routes()
    bad = findings(read_all(), docs, ui, posts)
    cockpit = read_cockpit(ui)
    bad += cockpit_findings(cockpit, docs, posts, ui)
    bad += cockpit_cloud_findings(cockpit, docs)
    bad += c2_findings(*read_c2(ui))
    bad += panel_findings(*read_panel(ui))
    for b in bad:
        print("console_check: " + b)
    print("console_check: %s" % ("FAIL (%d)" % len(bad) if bad else
                                 "ok (one write, POST /api/send from a click; documented routes only; same-origin; the cockpit: "
                                 "POSTs only to its six, innerHTML %d of a ceiling of %d, documented routes only; C2: the "
                                 "CSP on every stemd response, no innerHTML on an ask/thread path, crypto.subtle only in "
                                 "the signing module; no private panel named in web/ui or added to /api/asks)"
                                 % (cockpit_innerhtml(cockpit), COCKPIT_INNERHTML_MAX)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
