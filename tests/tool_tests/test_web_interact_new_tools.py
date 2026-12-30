"""Phase 1-3 web_interact tools: interaction, multi-tab, console/network capture.

No real Chrome in CI - every tool runs against fake Page/Context stubs injected
through the shared_instance anchor. The capture handlers are exercised directly
through the shared_instance module loaded from disk, so a double-registration bug
or a cap/filter regression fails here, not in the browser.

Run: python -m pytest tests/tool_tests/test_web_interact_new_tools.py -v
"""

import asyncio
import json
import os

import pytest

from _client_imports import load_module

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WI_DIR = os.path.join(_REPO_ROOT, "CLIENT", "tools", "builtin", "web_interact")
WI_FILES = [
    "click", "fill", "select_option", "type_text", "press_key", "hover",
    "wait_for", "evaluate_script",
    "list_pages", "new_page", "switch_page", "close_page",
    "list_console_messages", "list_network_requests", "get_network_request",
    "clear_captures",
]


def _load(name):
    return load_module(f"CLIENT/tools/builtin/web_interact/{name}.py", f"wi_test_{name}")


class FakeKeyboard:
    def __init__(self):
        self.typed = []
        self.pressed = []

    async def type(self, text, delay=0):
        self.typed.append((text, delay))

    async def press(self, key, delay=None):
        self.pressed.append((key, delay))


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    async def fill(self, value, timeout=None):
        self.page.fills.append((self.selector, value, timeout))

    async def hover(self, timeout=None):
        self.page.hovers.append((self.selector, timeout))

    async def select_option(self, **kwargs):
        self.page.selects.append((self.selector, kwargs))

    async def wait_for(self, state=None, timeout=None):
        self.page.waited.append((self.selector, state, timeout))


class FakePage:
    def __init__(self, url="https://www.coolems.com/", title="COOLEMS"):
        self.url = url
        self._title = title
        self.keyboard = FakeKeyboard()
        self.fills = []
        self.hovers = []
        self.selects = []
        self.waited = []
        self.clicks = []
        self.closed = False
        self._context = None
        self.listeners = {}

    async def title(self):
        return self._title

    async def click(self, selector, button="left", timeout=None):
        self.clicks.append((selector, button, timeout))

    def locator(self, selector):
        loc = FakeLocator(self, selector)
        loc.first = loc
        return loc

    def get_by_text(self, text):
        loc = FakeLocator(self, f"text={text}")
        loc.first = loc
        return loc

    async def wait_for_selector(self, selector, state=None, timeout=None):
        self.waited.append((selector, state, timeout))

    async def wait_for_load_state(self, state, timeout=None):
        self.waited.append((f"<load:{state}>", None, timeout))

    async def evaluate(self, script, timeout=None):
        if script == "BIG":
            return "x" * 9000
        return {"script": script}

    async def close(self):
        self.closed = True
        try:
            context = self.__dict__.get("_context")
            if context is not None:
                context.pages.remove(self)
        except ValueError:
            pass

    def on(self, event, handler):
        self.listeners.setdefault(event, []).append(handler)


class FakeContext:
    def __init__(self, pages):
        self.pages = list(pages)
        self.listeners = {}

    def on(self, event, handler):
        self.listeners.setdefault(event, []).append(handler)

    async def new_page(self):
        page = FakePage(url="about:blank", title="New Tab")
        page._context = self
        self.pages.append(page)
        for handler in self.listeners.get("page", []):
            handler(page)
        return page


class FakeWI:
    def __init__(self):
        self.page = FakePage()
        self.context = FakeContext([self.page])
        self._connected = True
        self.browser = object()
        self.playwright = object()


class FakeConsoleMsg:
    def __init__(self, type, text):
        self.type = type
        self.text = text


class FakeTiming:
    def __init__(self, timing):
        self._timing = timing

    def timing(self):
        return self._timing


class FakeRequest:
    def __init__(self, method="GET", url="https://www.coolems.com/api", rtype="xhr"):
        self.method = method
        self.url = url
        self.resource_type = rtype
        # Real Playwright Request.timing() includes unfilled -1 sentinels - the
        # capture handler must drop them (they are not measurements).
        self._timing = FakeTiming({"requestTime": 1.5, "responseEnd": 2.0, "bad": "x", "connectStart": -1})

    def timing(self):
        return self._timing.timing()


class FakeResponse:
    def __init__(self, request, status=200, headers=None):
        self.request = request
        self.status = status
        self.headers = headers if headers is not None else {"content-type": "application/json"}


@pytest.fixture
def wi_env(monkeypatch):
    """Fresh anchor capture state + fake instance, patched into a fresh shared_instance."""
    si = _load("shared_instance")
    anchor = si._ensure_anchor()
    anchor.console_messages = []
    anchor.network_requests = []
    anchor._captured_pages = set()
    anchor._captured_contexts = set()
    anchor._pending_requests = {}
    fake = FakeWI()
    monkeypatch.setattr(si, "get_web_interact", lambda: fake)
    monkeypatch.setattr(si, "_instance", fake)
    anchor.instance = fake
    return si, fake


@pytest.fixture
def tool(wi_env):
    """Load a tool the way the CLIENT loader does: transform_tool_source() neutralizes
    the in-function relative imports, then exec with the shared-instance names injected
    as globals (stubs pointing at the fake). This proves the real compile path, not
    just the file contents."""
    from tools.remote_tools.loader.source_transform import transform_tool_source

    si, fake = wi_env

    def _make(name):
        with open(os.path.join(WI_DIR, f"{name}.py"), encoding="utf-8") as fh:
            source = fh.read()
        namespace = {
            "__name__": f"wi_test_{name}",
            "__package__": "tools",
            "__file__": f"<remote_tool_{name}>",
            "__builtins__": __builtins__,
            "ensure_connected": lambda: asyncio.sleep(0, result=True),
            "ensure_page": lambda: asyncio.sleep(0, result=fake.page),
            "get_web_interact": lambda: fake,
            "get_console_messages": si.get_console_messages,
            "get_network_requests": si.get_network_requests,
            "clear_capture_buffers": si.clear_capture_buffers,
            "attach_capture_for_current": si.attach_capture_for_current,
        }
        exec(compile(transform_tool_source(source, name), f"<{name}>", "exec"), namespace)
        return namespace

    return _make


# ---------------------------------------------------------------------------
# Structure: every new file follows the tool pattern
# ---------------------------------------------------------------------------

def test_every_new_file_has_description_and_function():
    for name in WI_FILES:
        mod = _load(name)
        assert mod.__tool_description__["function"]["name"] == name, name
        assert callable(getattr(mod, name)), name


def test_new_files_pass_ast_guard_and_transform():
    from tools.remote_tools.loader.ast_guard import validate_source_code
    from tools.remote_tools.loader.source_transform import transform_tool_source

    for name in WI_FILES + ["shared_instance", "connect"]:
        with open(os.path.join(WI_DIR, f"{name}.py"), encoding="utf-8") as fh:
            source = fh.read()
        assert validate_source_code(source, name) == [], name
        compile(transform_tool_source(source, name), f"<{name}>", "exec")


def test_registrations_cover_all_new_tools():
    from logic.tool_lock import SCREEN_BROWSER_TOOLS

    for name in WI_FILES:
        assert name in SCREEN_BROWSER_TOOLS, name
    for path in ("config/profiles.json", "config/profiles.example.json"):
        data = json.load(open(os.path.join(_REPO_ROOT, path), encoding="utf-8"))
        for name in WI_FILES:
            assert name in data["admin"]["allowed_tools"], (path, name)
        assert "evaluate_script" not in data["user"]["allowed_tools"]


# ---------------------------------------------------------------------------
# Phase 1 - interaction core
# ---------------------------------------------------------------------------

def test_click_calls_page_click(tool, wi_env):
    si, fake = wi_env
    result = asyncio.run(tool("click")["click"]("button.submit", button="left", timeout=1234))
    assert result.startswith("✅")
    assert fake.page.clicks == [("button.submit", "left", 1234)]


def test_fill_and_select_and_hover(tool, wi_env):
    si, fake = wi_env
    assert asyncio.run(tool("fill")["fill"]("#name", "Ada")).startswith("✅")
    assert fake.page.fills == [("#name", "Ada", 5000)]
    assert asyncio.run(tool("hover")["hover"](".menu")).startswith("✅")
    assert fake.page.hovers == [(".menu", 5000)]
    assert asyncio.run(tool("select_option")["select_option"]("#service", value="scraping")).startswith("✅")
    assert fake.page.selects == [("#service", {"timeout": 5000, "value": "scraping"})]
    assert asyncio.run(tool("select_option")["select_option"]("#service")).startswith("❌")


def test_type_text_and_press_key(tool, wi_env):
    si, fake = wi_env
    asyncio.run(tool("type_text")["type_text"]("hello", delay=10))
    assert fake.page.keyboard.typed == [("hello", 10)]
    asyncio.run(tool("press_key")["press_key"]("Control+A"))
    assert fake.page.keyboard.pressed == [("Control+A", None)]


def test_wait_for_one_mode_only(tool, wi_env):
    si, fake = wi_env
    assert asyncio.run(tool("wait_for")["wait_for"](selector="#x")).startswith("✅")
    assert asyncio.run(tool("wait_for")["wait_for"](selector="#x", text="y")).startswith("❌")
    assert asyncio.run(tool("wait_for")["wait_for"]()).startswith("❌")


def test_evaluate_script_caps_result(tool, wi_env):
    si, fake = wi_env
    out = asyncio.run(tool("evaluate_script")["evaluate_script"]("document.title"))
    assert out.startswith("✅") and "document.title" in out
    big = asyncio.run(tool("evaluate_script")["evaluate_script"]("BIG"))
    assert "[truncated]" in big and len(big) < 5100


# ---------------------------------------------------------------------------
# Phase 2 - multi-tab
# ---------------------------------------------------------------------------

def test_list_pages_marks_current(tool, wi_env):
    si, fake = wi_env
    other = FakePage(url="https://example.com/", title="Example")
    fake.context.pages.append(other)
    data = json.loads(asyncio.run(tool("list_pages")["list_pages"]()))
    assert data["current_index"] == 0
    assert [p["current"] for p in data["pages"]] == [True, False]
    assert data["pages"][1]["url"] == "https://example.com/"


def test_new_and_switch_and_close(tool, wi_env):
    si, fake = wi_env
    asyncio.run(tool("new_page")["new_page"]())
    second = fake.context.pages[1]  # capture before close mutates the list
    assert len(fake.context.pages) == 2 and fake.page is second
    assert asyncio.run(tool("switch_page")["switch_page"](0)).startswith("✅")
    assert fake.page is fake.context.pages[0]
    assert asyncio.run(tool("switch_page")["switch_page"](99)).startswith("❌")
    assert asyncio.run(tool("close_page")["close_page"](1)).startswith("✅")
    assert second.closed and len(fake.context.pages) == 1
    # Closing the only remaining tab is refused.
    assert asyncio.run(tool("close_page")["close_page"]()).startswith("❌")


def test_new_page_attaches_capture_without_context_hook(tool, wi_env):
    """Regression: new_page() must wire capture listeners on the new tab itself,
    not only rely on context.on('page') (which ensure_connected() alone does not
    install). With no context hook installed, the new page must still be wired."""
    si, fake = wi_env
    assert "page" not in fake.context.listeners  # no context hook installed
    asyncio.run(tool("new_page")["new_page"]())
    second = fake.context.pages[1]
    assert fake.page is second
    assert "console" in second.listeners and "request" in second.listeners
    assert "pageerror" in second.listeners and "response" in second.listeners
    assert si.attach_capture_listeners(second) is False  # deduped: wired exactly once


# ---------------------------------------------------------------------------
# Phase 3 - capture
# ---------------------------------------------------------------------------

def test_attach_once_per_page_and_console_buffer(wi_env):
    si, fake = wi_env
    assert si.attach_capture_listeners(fake.page) is True
    assert si.attach_capture_listeners(fake.page) is False  # dedupe: no double entries
    fake.page.listeners["console"][0](FakeConsoleMsg("error", "boom"))
    fake.page.listeners["pageerror"][0](Exception("crash"))
    msgs = si.get_console_messages()
    assert [m["type"] for m in msgs] == ["error", "pageerror"]
    assert msgs[0]["text"] == "boom" and msgs[1]["text"] == "crash"


def test_network_capture_pairs_request_and_response(wi_env):
    si, fake = wi_env
    si.attach_capture_listeners(fake.page)
    req = FakeRequest()
    fake.page.listeners["request"][0](req)
    fake.page.listeners["response"][0](FakeResponse(req, status=404))
    entries = si.get_network_requests()
    assert len(entries) == 1
    assert entries[0]["status"] == 404 and entries[0]["method"] == "GET"
    assert entries[0]["headers"] == {"content-type": "application/json"}
    assert entries[0]["timing"] == {"requestTime": 1.5, "responseEnd": 2.0}


def test_capture_cap_and_clear(wi_env):
    si, fake = wi_env
    si.attach_capture_listeners(fake.page)
    for i in range(si.CAPTURE_LIMIT + 10):
        fake.page.listeners["console"][0](FakeConsoleMsg("log", f"m{i}"))
    assert len(si.get_console_messages()) == si.CAPTURE_LIMIT
    si.clear_capture_buffers()
    assert si.get_console_messages() == [] and si.get_network_requests() == []


def test_list_console_messages_filters_by_type(tool, wi_env):
    si, fake = wi_env
    si.attach_capture_listeners(fake.page)
    fake.page.listeners["console"][0](FakeConsoleMsg("log", "hi"))
    fake.page.listeners["console"][0](FakeConsoleMsg("error", "bad"))
    data = json.loads(asyncio.run(tool("list_console_messages")["list_console_messages"](type="error")))
    assert data["count"] == 1 and data["messages"][0]["text"] == "bad"


def test_list_and_get_network_requests(tool, wi_env):
    si, fake = wi_env
    si.attach_capture_listeners(fake.page)
    req = FakeRequest(url="https://www.coolems.com/api/data")
    fake.page.listeners["request"][0](req)
    fake.page.listeners["response"][0](FakeResponse(req, status=200))
    listing = json.loads(asyncio.run(
        tool("list_network_requests")["list_network_requests"](url="coolems")))
    assert listing["count"] == 1 and "headers" not in listing["requests"][0]
    detail = json.loads(asyncio.run(tool("get_network_request")["get_network_request"](0)))
    assert detail["request"]["headers"]["content-type"] == "application/json"
    assert asyncio.run(tool("get_network_request")["get_network_request"](7)).startswith("❌")


def test_get_network_request_index_matches_listed_slice(tool, wi_env):
    """Regression: index 0 used to mean 'oldest of the full buffer' while
    list_network_requests shows only entries[-limit:] -- with >limit captures the
    two tools disagreed. get_network_request now indexes the same filtered slice."""
    si, fake = wi_env
    si.attach_capture_listeners(fake.page)
    for i in range(5):
        req = FakeRequest(url=f"https://www.coolems.com/api/{i}")
        fake.page.listeners["request"][0](req)
        fake.page.listeners["response"][0](FakeResponse(req, status=200))
    # Default limit=100 covers all 5, so index 0 == oldest == first listed.
    assert json.loads(asyncio.run(tool("get_network_request")["get_network_request"](0)))["request"]["url"] \
        == "https://www.coolems.com/api/0"
    # With limit=3 the listed slice is /2../4, so index 0 must be /2 -- not /0.
    listing = json.loads(asyncio.run(
        tool("list_network_requests")["list_network_requests"](limit=3)))
    assert [r["url"] for r in listing["requests"]] == [
        "https://www.coolems.com/api/2",
        "https://www.coolems.com/api/3",
        "https://www.coolems.com/api/4",
    ]
    assert json.loads(asyncio.run(
        tool("get_network_request")["get_network_request"](0, limit=3)))["request"]["url"] \
        == "https://www.coolems.com/api/2"
    assert asyncio.run(
        tool("get_network_request")["get_network_request"](3, limit=3)).startswith("❌")
    # Filters apply identically.
    assert json.loads(asyncio.run(
        tool("get_network_request")["get_network_request"](0, url="/api/4")))["request"]["url"] \
        == "https://www.coolems.com/api/4"


def test_clear_captures_tool_empties_buffers(tool, wi_env):
    si, fake = wi_env
    si.attach_capture_listeners(fake.page)
    fake.page.listeners["console"][0](FakeConsoleMsg("log", "hi"))
    assert asyncio.run(tool("clear_captures")["clear_captures"]()).startswith("✅")
    assert si.get_console_messages() == [] and si.get_network_requests() == []


def test_context_listener_wires_new_pages(wi_env):
    si, fake = wi_env
    assert si.attach_context_listener(fake.context) is True
    assert si.attach_context_listener(fake.context) is False
    new = asyncio.run(fake.context.new_page())
    assert "console" in new.listeners and "request" in new.listeners
