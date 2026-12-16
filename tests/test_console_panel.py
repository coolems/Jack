"""Console panel backend: workspace-scoped console history store + windowless spawn patch.

Pins:
  * console_log rows are stored/listed/cleared PER workspace (conversation_id);
  * a prompt command runs in the console directory it is given and its output/status is stored;
  * the console directory is a shell directory: a `cd` is remembered (cwd_after) and the
    next command runs there - the workspace folder is only the initial default;
  * the console holds ONLY user commands (source='command'): tool-call rows are not
    listed and leftover python_exec rows are purged when the store is ensured;
  * a timed-out command keeps the RAW output (no text is appended to it);
  * console commands have no default timeout and a running one can be stopped (Ctrl+C);
  * app.console_windows.suppress_child_console_windows adds CREATE_NO_WINDOW on Windows
    while preserving an explicit CREATE_NEW_CONSOLE / DETACHED_PROCESS request;
  * the console router picks the explicit workspace scope over the header.
"""

import importlib.util
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path

from _client_imports import client_import_root

ROOT = Path(__file__).resolve().parents[1]


def _load_direct(name, relative_path):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class ConsoleStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, 'console.db')
        self._scope = client_import_root()
        self._scope.__enter__()
        self.addCleanup(self._scope.__exit__, None, None, None)

        from app import console_store, db_manager
        db_manager._initialized = False
        db_manager._db_path = None
        db_manager.init_db_manager(self.db_path)
        console_store._ensured = False
        self.store = console_store
        self.addCleanup(console_store.clear_entries, 'conv-A')
        self.addCleanup(console_store.clear_entries, 'conv-B')

    def test_rows_are_scoped_to_one_workspace(self):
        e1 = self.store.record_start('conv-A', 'command', 'dir')
        self.store.record_finish(e1, 'a.txt', 'done', exit_code=0)
        self.store.record_entry('conv-B', 'command', 'echo hi', 'hi', 'done')

        a_rows = self.store.list_entries('conv-A')
        b_rows = self.store.list_entries('conv-B')
        self.assertEqual(len(a_rows), 1)
        self.assertEqual(a_rows[0]['command'], 'dir')
        self.assertEqual(a_rows[0]['output'], 'a.txt')
        self.assertEqual(a_rows[0]['status'], 'done')
        self.assertEqual(len(b_rows), 1)
        self.assertEqual(b_rows[0]['command'], 'echo hi')

        self.assertEqual(self.store.clear_entries('conv-A'), 1)
        self.assertEqual(self.store.list_entries('conv-A'), [])
        self.assertEqual(len(self.store.list_entries('conv-B')), 1)

    def test_list_entries_is_oldest_first(self):
        for i in range(3):
            self.store.record_entry('conv-A', 'command', f'c{i}', f'o{i}', 'done')
        cmds = [r['command'] for r in self.store.list_entries('conv-A')]
        self.assertEqual(cmds, ['c0', 'c1', 'c2'])

    def test_tool_call_rows_are_not_listed(self):
        # The console belongs to the user's own commands: a python_exec row (an earlier
        # build mirrored those) must never show up in the history list.
        self.store.record_entry('conv-A', 'command', 'dir', 'out', 'done')
        self.store.record_entry('conv-A', 'python_exec', 'print(1)', '1', 'done')
        rows = self.store.list_entries('conv-A')
        self.assertEqual([r['command'] for r in rows], ['dir'])

    def test_ensure_purges_leftover_tool_call_rows(self):
        self.store.record_entry('conv-A', 'python_exec', 'print(1)', '1', 'done')
        self.store.record_entry('conv-A', 'command', 'dir', 'out', 'done')
        self.store._ensured = False
        conn = sqlite3.connect(self.db_path)
        try:
            self.store.ensure_table(conn)
            rows = conn.execute("SELECT source FROM console_log").fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [('command',)])

    def test_command_runs_in_workspace_and_records_output(self):
        cmd_dir = os.path.join(self._tmp.name, 'ws')
        os.makedirs(cmd_dir)
        entry_id = self.store.start_command('conv-A', cmd_dir, 'echo console-hello', timeout=20)
        self.assertIsNotNone(entry_id)

        row = None
        deadline = time.time() + 20
        while time.time() < deadline:
            rows = [r for r in self.store.list_entries('conv-A') if r['id'] == entry_id]
            if rows and rows[0]['status'] != 'running':
                row = rows[0]
                break
            time.sleep(0.1)
        self.assertIsNotNone(row, 'command did not finish in time')
        self.assertEqual(row['status'], 'done')
        self.assertEqual(row['exit_code'], 0)
        self.assertIn('console-hello', row['output'])
        self.assertEqual(row['working_root'], cmd_dir)

    def test_start_command_with_missing_folder_records_error(self):
        entry_id = self.store.start_command(
            'conv-A', os.path.join(self._tmp.name, 'nope'), 'echo x', timeout=5)
        row = [r for r in self.store.list_entries('conv-A') if r['id'] == entry_id][0]
        self.assertEqual(row['status'], 'error')

    def _wait_entry(self, entry_id, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            rows = [r for r in self.store.list_entries('conv-A') if r['id'] == entry_id]
            if rows and rows[0]['status'] != 'running':
                return rows[0]
            time.sleep(0.1)
        self.fail('command did not finish in time')

    def test_output_streams_while_the_command_is_still_running(self):
        # A long-running console app refreshes the panel live: its output is in the row
        # while the row is still 'running'.
        app = (f'"{sys.executable}" -c "import time; print(\'first-line\', flush=True); '
               'time.sleep(30)"')
        entry_id = self.store.start_command('conv-A', self._tmp.name, app)
        streamed = ''
        deadline = time.time() + 15
        while time.time() < deadline:
            rows = [r for r in self.store.list_entries('conv-A') if r['id'] == entry_id]
            if rows and rows[0]['status'] == 'running' and 'first-line' in (rows[0]['output'] or ''):
                streamed = rows[0]['output']
                break
            time.sleep(0.1)
        self.assertIn('first-line', streamed, 'output did not appear while the app was running')
        self.store.stop_command(entry_id)
        self.assertEqual(self._wait_entry(entry_id, timeout=15)['status'], 'stopped')

    def test_cwd_is_the_default_until_a_command_changes_it(self):
        self.assertEqual(os.path.normcase(self.store.current_cwd('conv-A', self._tmp.name)),
                         os.path.normcase(os.path.abspath(self._tmp.name)))
        self.assertIsNone(self.store.current_cwd('conv-A', os.path.join(self._tmp.name, 'nope')))

    def test_cd_persists_for_the_next_command(self):
        # The console is a shell: typing `cd` moves the NEXT command there, outside the
        # workspace folder too (here: two folders that are not the workspace at all).
        dir_a = os.path.join(self._tmp.name, 'cd-a')
        dir_b = os.path.join(self._tmp.name, 'cd b')   # space on purpose
        os.makedirs(dir_a)
        os.makedirs(dir_b)
        cd_cmd = f'cd /d "{dir_b}"' if os.name == 'nt' else f'cd "{dir_b}"'
        first = self._wait_entry(self.store.start_command('conv-A', dir_a, cd_cmd, timeout=20))
        self.assertEqual(first['status'], 'done')
        self.assertEqual(os.path.normcase(first['working_root']), os.path.normcase(dir_a))
        self.assertEqual(os.path.normcase(first['cwd_after']), os.path.normcase(dir_b))

        cwd = self.store.current_cwd('conv-A', dir_a)
        self.assertEqual(os.path.normcase(cwd), os.path.normcase(dir_b))
        probe = f'"{sys.executable}" -c "import os; print(os.getcwd())"'
        second = self._wait_entry(self.store.start_command('conv-A', cwd, probe, timeout=20))
        self.assertEqual(second['status'], 'done')
        self.assertIn(dir_b, second['output'])

    def test_default_timeout_is_no_timeout(self):
        # A console app runs until it exits (or the user stops it), like in a normal console.
        self.assertEqual(self.store.DEFAULT_COMMAND_TIMEOUT, 0.0)
        row = self._wait_entry(self.store.start_command('conv-A', self._tmp.name, 'echo long-enough'))
        self.assertEqual(row['status'], 'done')

    def test_stop_command_kills_a_running_command(self):
        if os.name != 'nt':
            self.skipTest('taskkill /T process-tree stop is Windows-only')
        sleeper = f'"{sys.executable}" -c "import time; time.sleep(60)"'
        entry_id = self.store.start_command('conv-A', self._tmp.name, sleeper)
        stopped = False
        deadline = time.time() + 10
        while time.time() < deadline:
            rows = [r for r in self.store.list_entries('conv-A') if r['id'] == entry_id]
            if rows and rows[0]['status'] == 'running' and self.store.stop_command(entry_id):
                stopped = True
                break
            time.sleep(0.1)
        self.assertTrue(stopped, 'command never became stoppable')
        row = self._wait_entry(entry_id, timeout=15)
        self.assertEqual(row['status'], 'stopped')
        self.assertIsNone(row['cwd_after'])

    def test_entry_belongs_to_checks_workspace(self):
        entry_id = self.store.record_entry('conv-B', 'command', 'dir', 'x', 'done')
        self.assertTrue(self.store.entry_belongs_to(entry_id, 'conv-B'))
        self.assertFalse(self.store.entry_belongs_to(entry_id, 'conv-A'))

    def test_failed_command_keeps_its_exit_code(self):
        if os.name != 'nt':
            self.skipTest('cmd exit code 1 via cmd /c exit /b')
        row = self._wait_entry(self.store.start_command(
            'conv-A', self._tmp.name, 'exit /b 7', timeout=20))
        self.assertEqual(row['status'], 'error')
        self.assertEqual(row['exit_code'], 7)

    def test_timed_out_command_keeps_raw_output(self):
        cmd_dir = os.path.join(self._tmp.name, 'ws-timeout')
        os.makedirs(cmd_dir)
        command = f'echo before-timeout && "{sys.executable}" -c "import time; time.sleep(15)"'
        entry_id = self.store.start_command('conv-A', cmd_dir, command, timeout=1)
        self.assertIsNotNone(entry_id)

        row = None
        deadline = time.time() + 20
        while time.time() < deadline:
            rows = [r for r in self.store.list_entries('conv-A') if r['id'] == entry_id]
            if rows and rows[0]['status'] != 'running':
                row = rows[0]
                break
            time.sleep(0.1)
        self.assertIsNotNone(row, 'command did not finish in time')
        self.assertEqual(row['status'], 'timeout')
        self.assertIn('before-timeout', row['output'])
        self.assertNotIn('timed out', row['output'],
                         'a timeout must not add text to the raw output')


class ConsoleLegacySchemaTests(unittest.TestCase):
    """A leftover console_log table from the first console build must be migrated.

    That table was (id TEXT, conversation_id, kind, command, output, status, created_at,
    finished_at, duration_s), so CREATE TABLE IF NOT EXISTS kept it and every console_store
    statement failed -> "Console history store is unavailable" + empty log.
    """

    LEGACY_SQL = (
        "CREATE TABLE console_log ("
        "id TEXT PRIMARY KEY, conversation_id TEXT, kind TEXT DEFAULT 'command', "
        "command TEXT, output TEXT, status TEXT DEFAULT 'done', created_at REAL, "
        "finished_at REAL, duration_s REAL)"
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, 'legacy_console.db')
        self._scope = client_import_root()
        self._scope.__enter__()
        self.addCleanup(self._scope.__exit__, None, None, None)
        from app import console_store, db_manager
        db_manager._initialized = False
        db_manager._db_path = None
        db_manager.init_db_manager(self.db_path)
        console_store._ensured = False
        self.store = console_store

    def test_legacy_table_is_rebuilt_and_old_rows_survive(self):
        from app.database import CONSOLE_LOG_COLUMNS
        legacy = sqlite3.connect(self.db_path)
        legacy.execute(self.LEGACY_SQL)
        legacy.execute("CREATE INDEX idx_console_log_conv ON console_log (conversation_id, id)")
        legacy.execute(
            "INSERT INTO console_log (id, conversation_id, command, output, status, created_at) "
            "VALUES ('x1', 'conv-L', 'echo old', 'old out', 'done', 123.0)")
        legacy.commit()
        legacy.close()

        conn = sqlite3.connect(self.db_path)
        try:
            self.store.ensure_table(conn)
            cols = tuple(r[1] for r in conn.execute("PRAGMA table_info(console_log)"))
            leftovers = conn.execute(
                "SELECT name FROM sqlite_master WHERE name = 'console_log_legacy'").fetchall()
        finally:
            conn.close()
        self.assertEqual(cols, CONSOLE_LOG_COLUMNS)
        self.assertEqual(leftovers, [])

        rows = self.store.list_entries('conv-L')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['command'], 'echo old')
        self.assertEqual(rows[0]['output'], 'old out')
        self.assertEqual(rows[0]['source'], 'command')
        self.assertEqual(rows[0]['started_at'], 123.0)

        entry_id = self.store.record_start('conv-L', 'command', 'echo new')
        self.assertIsNotNone(entry_id, 'insert must work on the rebuilt table')
        self.store.record_finish(entry_id, 'new', 'done', exit_code=0)
        self.assertEqual(len(self.store.list_entries('conv-L')), 2)


class ConsoleScopeTests(unittest.TestCase):
    def setUp(self):
        self._scope = client_import_root()
        self._scope.__enter__()
        self.addCleanup(self._scope.__exit__, None, None, None)
        from app.routers import console as console_router
        self.router_mod = console_router

    def test_explicit_scope_wins_over_header(self):
        req = type('Req', (), {'headers': {'x-conversation-id': 'header-ws'}})()
        self.assertEqual(self.router_mod._scope(req, 'body-ws'), 'body-ws')

    def test_header_used_when_no_explicit_scope(self):
        req = type('Req', (), {'headers': {'x-conversation-id': 'header-ws'}})()
        self.assertEqual(self.router_mod._scope(req, ''), 'header-ws')

    def test_missing_scope_raises_400(self):
        from fastapi import HTTPException
        req = type('Req', (), {'headers': {}})()
        with self.assertRaises(HTTPException) as ctx:
            self.router_mod._scope(req, None)
        self.assertEqual(ctx.exception.status_code, 400)


class ConsoleWindowFlagTests(unittest.TestCase):
    def test_no_window_flag_added_and_explicit_flags_preserved(self):
        if os.name != 'nt':
            self.skipTest('Windows-only flag logic')
        mod = _load_direct('console_windows_under_test', 'CLIENT/app/console_windows.py')
        calls = []

        class FakePopen:
            def __init__(self, *args, **kwargs):
                calls.append((args, kwargs))

        real_popen = subprocess.Popen
        subprocess.Popen = FakePopen
        self.addCleanup(setattr, subprocess, 'Popen', real_popen)

        self.assertTrue(mod.suppress_child_console_windows())
        # idempotent: second call does not stack another wrapper
        self.assertTrue(mod.suppress_child_console_windows())

        FakePopen(['echo', 'x'])
        FakePopen(['x'], creationflags=0x00000010)  # CREATE_NEW_CONSOLE kept
        FakePopen(['x'], creationflags=0x08000000)  # already set - unchanged
        # creationflags passed positionally (index 13 after self)
        FakePopen('x', 0, None, None, None, None, None, None, True,
                  None, None, None, None, 0x00000010)

        self.assertTrue(calls[0][1]['creationflags'] & 0x08000000,
                        'CREATE_NO_WINDOW must be ORed in so no console window pops up')
        self.assertEqual(calls[1][1]['creationflags'], 0x00000010,
                         'an explicit CREATE_NEW_CONSOLE request is preserved')
        self.assertEqual(calls[2][1]['creationflags'], 0x08000000)
        self.assertEqual(calls[3][0][13], 0x00000010,
                         'positional CREATE_NEW_CONSOLE is preserved')


class ConsolePythonExeTests(unittest.TestCase):
    """pythonw.exe children own no console -> console grandchildren pop up.

    console_python_exe() maps the GUI-subsystem pythonw*.exe to its console sibling
    python*.exe so CREATE_NO_WINDOW gives the child a WINDOWLESS console inherited by the
    whole descendant tree (node / pytest / shell grandchildren stay invisible).
    """

    def _fake_pair(self, name_w, name_c):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        w = os.path.join(tmp.name, name_w)
        c = os.path.join(tmp.name, name_c)
        Path(w).write_text('')
        Path(c).write_text('')
        return w, c

    def test_pythonw_maps_to_console_sibling(self):
        if os.name != 'nt':
            self.skipTest('Windows-only launcher mapping')
        mod = _load_direct('console_windows_exe_under_test', 'CLIENT/app/console_windows.py')
        w, c = self._fake_pair('pythonw.exe', 'python.exe')
        self.assertEqual(mod.console_python_exe(w), c)
        # already the console launcher -> unchanged
        self.assertEqual(mod.console_python_exe(c), c)
        # versioned launcher: pythonw3.12.exe -> python3.12.exe
        wv, cv = self._fake_pair('pythonw3.12.exe', 'python3.12.exe')
        self.assertEqual(mod.console_python_exe(wv), cv)

    def test_missing_console_sibling_keeps_the_given_exe(self):
        if os.name != 'nt':
            self.skipTest('Windows-only launcher mapping')
        mod = _load_direct('console_windows_exe_under_test2', 'CLIENT/app/console_windows.py')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        lone_w = os.path.join(tmp.name, 'pythonw.exe')
        Path(lone_w).write_text('')
        self.assertEqual(mod.console_python_exe(lone_w), lone_w)

    def test_run_tests_helper_maps_sys_executable(self):
        if os.name != 'nt':
            self.skipTest('Windows-only launcher mapping')
        mod = _load_direct('run_tests_exe_under_test', 'CLIENT/tools/builtin/test_tools/run_tests.py')
        w, c = self._fake_pair('pythonw.exe', 'python.exe')
        real_exe = sys.executable
        sys.executable = w
        self.addCleanup(setattr, sys, 'executable', real_exe)
        self.assertEqual(mod._console_python_exe(), c)


class _IdTree(HTMLParser):
    """Collects each element id's parent id and class attribute from a flat HTML snippet."""

    VOID = {'input', 'br', 'img', 'meta', 'link', 'hr'}

    def __init__(self):
        super().__init__()
        self.parents = {}
        self.classes = {}
        self._tags = []
        self._ids = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        parent = next((i for i in reversed(self._ids) if i), '')
        if d.get('id'):
            self.parents[d['id']] = parent
            self.classes[d['id']] = d.get('class', '')
        if tag in self.VOID:
            return
        self._tags.append(tag)
        self._ids.append(d.get('id'))

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if self._tags and self._tags[-1] == tag:
            self._tags.pop()
            self._ids.pop()


class ConsoleDockMarkupTests(unittest.TestCase):
    """Default-view dock (2026-12-17): the console frame encloses the icons, the console part
    is a SIBLING of #headerActions (other rails relocate the actions and must leave the
    console behind / hide it with the slot). The rail panel relocates the shared icon row
    into its own top tools slot (icons stay up on every rail) and its prompt line is the
    same plain console line as the dock's (no box, no Run button, blinking block cursor)."""

    PAGE = ROOT / 'CLIENT' / 'static' / 'main_page'
    UI = ROOT / 'CLIENT' / 'static' / 'ui'

    def _sidebar_tree(self):
        html = (self.PAGE / '03-sidebar-input-bar.html').read_text(encoding='utf-8')
        tree = _IdTree()
        tree.feed(html)
        return tree

    def test_console_dock_is_a_sibling_of_header_actions(self):
        tree = self._sidebar_tree()
        self.assertEqual(tree.parents['headerActions'], 'inputSideBar')
        self.assertEqual(tree.parents['consoleMini'], 'inputSideBar')
        self.assertEqual(tree.parents['consoleMiniBody'], 'consoleMini')
        self.assertEqual(tree.parents['consoleMiniInput'], 'consoleMini')
        self.assertIn('console-docked', tree.classes['inputSideBar'])

    def test_console_icon_is_active_by_default(self):
        tree = self._sidebar_tree()
        self.assertIn('active', tree.classes['consoleToggleBtn'])

    def test_dock_prompt_has_no_run_button(self):
        # Dock prompt: click, type, Enter runs - no Run button there.
        html = (self.PAGE / '03-sidebar-input-bar.html').read_text(encoding='utf-8')
        self.assertNotIn('consoleMiniRun', html)
        self.assertIn("ConsolePanel.runCommand('consoleMiniInput')", html)

    def test_working_root_is_printed_inside_the_scrollback(self):
        log_js = (self.UI / 'console' / 'console-log.js').read_text(encoding='utf-8')
        self.assertIn('con-root', log_js)
        self.assertIn('Working root : ', log_js)

    def test_dock_prompt_line_is_a_console_line_with_blinking_cursor(self):
        html = (self.PAGE / '03-sidebar-input-bar.html').read_text(encoding='utf-8')
        self.assertIn('con-caret console-prompt-caret', html)
        css = (self.UI / 'css' / '16-console-panel.css').read_text(encoding='utf-8')
        self.assertIn('.console-mini .console-prompt-caret', css)
        self.assertIn('field-sizing: content', css)

    def test_directories_show_last_7_chars_and_full_path_on_hover(self):
        log_js = (self.UI / 'console' / 'console-log.js').read_text(encoding='utf-8')
        self.assertIn('function shortPath', log_js)
        self.assertIn('slice(-n)', log_js)
        self.assertIn('shortPath(e.working_root', log_js)
        self.assertIn('class="con-cwd" title="', log_js)
        panel_js = (self.UI / 'console-panel.js').read_text(encoding='utf-8')
        self.assertIn('ConsoleLog.shortPath(state.cwd', panel_js)

    def test_console_rail_relocates_the_icon_row_to_its_top(self):
        # While the console rail is open the shared icon row lives in the panel's tools
        # slot at the very top - same as the Files/Training/Downloads/Settings rails.
        html = (self.PAGE / '16-console-panel.html').read_text(encoding='utf-8')
        tree = _IdTree()
        tree.feed(html)
        self.assertEqual(tree.parents.get('consolePanelTools'), 'consolePanel')
        css = (self.UI / 'css' / '16-console-panel.css').read_text(encoding='utf-8')
        self.assertIn('.console-panel-tools', css)
        self.assertIn('.header-actions.in-console-panel', css)
        panel_js = (self.UI / 'console-panel.js').read_text(encoding='utf-8')
        self.assertIn("classList.add('in-console-panel')", panel_js)
        self.assertIn("classList.remove('in-console-panel')", panel_js)

    def test_rail_prompt_is_the_same_console_line_as_the_dock(self):
        html = (self.PAGE / '16-console-panel.html').read_text(encoding='utf-8')
        self.assertNotIn('consoleRunBtn', html)
        self.assertNotIn('console-prompt-run', html)
        self.assertIn('con-caret console-prompt-caret', html)
        css = (self.UI / 'css' / '16-console-panel.css').read_text(encoding='utf-8')
        self.assertNotIn('.console-prompt-run', css)

    def test_click_on_the_console_opens_the_panel_and_focuses_the_prompt(self):
        panel_js = (self.UI / 'console-panel.js').read_text(encoding='utf-8')
        # The dock prompt itself stays for typing; a click anywhere else on the dock
        # console opens the rail panel.
        self.assertIn("closest('.console-prompt')", panel_js)
        # In the open panel a click on the scrollback puts the caret in the prompt.
        self.assertIn("document.getElementById('consoleBody')", panel_js)
        self.assertIn("document.getElementById('consoleCommandInput')", panel_js)

    def test_console_log_helper_loads_before_the_panel_script(self):
        html = (self.PAGE / '13-script-includes.html').read_text(encoding='utf-8')
        helper = html.index('/static/ui/console/console-log.js')
        panel = html.index('/static/ui/console-panel.js')
        self.assertLess(helper, panel)

    def test_dock_shows_the_working_root_on_the_icons_line(self):
        # (2026-12-18) the dock no longer hides the working-root chip: it sits after the
        # Console button on the icons' line (never wraps) and shrinks to fit; the dock
        # scrollback stops repeating the banner so the space goes to the output.
        html = (self.PAGE / '03-sidebar-input-bar.html').read_text(encoding='utf-8')
        self.assertLess(html.index('id="consoleToggleBtn"'), html.index('id="workingRootChip"'))
        css = (self.UI / 'css' / '16-console-panel.css').read_text(encoding='utf-8')
        dock_chip = css[css.index('.input-side-bar.console-docked:not(.is-empty) .working-root-chip {'):]
        dock_chip = dock_chip[:dock_chip.index('}')]
        self.assertIn('display: flex;', dock_chip)
        self.assertIn('flex: 1 1 0;', dock_chip)
        self.assertIn('min-width: 0;', dock_chip)
        self.assertNotIn('display: none', css[:css.index('/* The console part of the dock')])
        self.assertIn('flex-wrap: nowrap;   /* icons + working root always share ONE line */', css)
        self.assertIn('.console-mini .con-root { display: none; }', css)

    def test_prompt_input_has_only_the_block_cursor(self):
        # One cursor per console line: the blinking block after the text is the cursor,
        # the input's own text caret is hidden (no second caret blinking beside it).
        css = (self.UI / 'css' / '16-console-panel.css').read_text(encoding='utf-8')
        shared = css[css.rindex('.console-prompt-input {'):]
        shared = shared[:shared.index('}')]
        self.assertIn('caret-color: transparent;', shared)
        self.assertIn('field-sizing: content;', shared)


if __name__ == '__main__':
    unittest.main()
