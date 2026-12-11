import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import computer_permissions as permissions
import designated_workspace as work
import main
from model_router import ModelOutput
from project_check import run_check


def answer_next(choice, captured):
    for _ in range(200):
        if request := permissions.pending_request():
            captured.append(request)
            permissions.answer_request(request["id"], choice)
            return
        time.sleep(0.05)


class ComputerPermissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        directory = Path(self.temp.name)
        self.primary, self.extra = directory / "one", directory / "two"
        self.primary.mkdir()
        self.extra.mkdir()
        self.env = patch.dict(os.environ, {"GLOSSA_DATA_DIR": str(directory / "private-data")})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_multi_folder_routing_and_live_revocation(self):
        work.set_designated_workspace(str(self.primary))
        work.change_extra_folder(str(self.extra))
        with work.designated_workspace_scope():
            self.assertTrue(work.execute_designated_tool("workspace_write",
                            {"path": str(self.extra / "x"), "content": "selected"})["ok"])
            self.assertTrue(work.execute_designated_tool("workspace_write", {"path": "x", "content": "primary"})["ok"])
            self.assertEqual((self.primary / "x").read_text(), "primary")
            self.assertEqual((self.extra / "x").read_text(), "selected")
            self.assertFalse(work.execute_designated_tool("workspace_delete", {"path": str(self.extra / "x")})["ok"])
            self.assertFalse(work.paths_confined_to_designated({"path": str(self.extra) + "-other/x"}))
            work.change_extra_folder(str(self.extra), remove=True)
            self.assertFalse(work.execute_designated_tool("workspace_read", {"path": str(self.extra / "x")})["ok"])

    def test_decline_expires_and_cannot_be_replayed(self):
        args = {"capability": "folder", "target": "project", "reason": "write a test"}
        captured = []
        with work.designated_workspace_scope():
            worker = threading.Thread(target=answer_next, args=(None, captured))
            worker.start()
            self.assertFalse(permissions.request_permission(args, timeout=3)["ok"])
            worker.join()
            self.assertFalse(permissions.answer_request(captured[0]["id"], str(self.extra)))
            self.assertFalse(permissions.request_permission(args, timeout=1)["ok"])
        with work.designated_workspace_scope():
            self.assertFalse(permissions.request_permission(args, timeout=0.03)["ok"])
            self.assertFalse(permissions.turn_folders())
        self.assertIsNone(permissions.pending_request())

    def test_project_can_request_first_folder_and_finish_in_same_turn(self):
        goal = "创建一个加法工具项目并测试。"
        captured = []
        worker = threading.Thread(target=answer_next, args=(str(self.extra), captured))
        worker.start()
        def tool(name, **kwargs):
            return ModelOutput(text="", tool_name=name, tool_args=kwargs)
        calls = [tool("request_permission", capability="folder", target="加法项目", reason="创建模块并验收"),
                 tool("workspace_write", path="add.cjs", content="module.exports = (a,b) => a+b"),
                 tool("workspace_test", files=["add.cjs"], script="// glossa:javascript\nassert.equal(require('./add.cjs')(2,3),5)"),
                 ModelOutput(text="加法工具通过了 2 + 3 的验收。")]
        with patch("main.generate_model_response_with_progress", side_effect=calls), patch("main.remember_turn"), \
                patch("windows_project_runner.run", side_effect=run_reviewed_js):
            body = json.loads(main.process_chat(main.ChatRequest(message=goal)).body)
        worker.join()
        self.assertTrue(body["ok"], body)
        self.assertEqual(captured[0]["task"], goal)
        self.assertEqual([r["tool"] for r in body["tool_steps"]], ["request_permission", "workspace_write", "workspace_test"])
        self.assertTrue((self.extra / "add.cjs").is_file())
        self.assertFalse(work.designated_workspace_status()["available"])

    def test_desktop_approval_dialog_grants_only_the_folder_picked_by_user(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget
        from glossa_desktop import GlossaWindow
        app = QApplication.instance() or QApplication([])
        owner = QWidget()
        owner.shutting_down = False
        owner.permission_timer = QTimer(owner)
        succeeded = []
        def backend():
            with work.designated_workspace_scope():
                permissions.describe_turn("校对样例")
                result = permissions.request_permission({"capability": "folder", "target": str(self.primary),
                                                         "reason": "在目标中创建样例"}, timeout=5)
                succeeded.append((result["ok"], permissions.turn_folders()))
        thread = threading.Thread(target=backend)
        thread.start()
        deadline = time.monotonic() + 3
        while not permissions.pending_request() and time.monotonic() < deadline:
            time.sleep(0.01)
        visible = []
        def approve():
            box = app.activeModalWidget()
            if isinstance(box, QMessageBox):
                visible.append((box.text(), box.defaultButton().text()))
                next(b for b in box.buttons() if "选择文件夹" in b.text()).click()
        QTimer.singleShot(75, approve)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.extra)):
            GlossaWindow.check_permission_requests(owner)
        owner.permission_timer.stop()
        thread.join()
        self.assertTrue(visible)
        self.assertIn("校对样例", visible[0][0])
        self.assertIn("创建样例", visible[0][0])
        self.assertEqual(visible[0][1], "拒绝")
        self.assertEqual(succeeded, [(True, (str(self.extra),))])
        self.assertFalse(work.designated_workspace_status()["available"])

    def test_js_failure_no_assertion_and_success(self):
        (self.primary / "ui.cjs").write_text("exports.rows = response => response.dirs.map(x => x.name);")
        args = {"files": ["ui.cjs"]}
        with patch("windows_project_runner.run", side_effect=run_reviewed_js):
            for script, success in [("require('./ui.cjs').rows([])", False),
                                    ("require('./ui.cjs')", False),
                                    ("assert.deepEqual(require('./ui.cjs').rows({dirs:[{name:'docs'}]}), ['docs'])", True)]:
                result = run_check(work.DesignatedWorkspace(self.primary),
                                   {**args, "script": "// glossa:javascript\n" + script})
                self.assertEqual(result["ok"], success, result)
                self.assertEqual(result["language"], "JavaScript")

    def test_status_question_leaves_tool_choice_to_model_but_respects_denials(self):
        work.set_designated_workspace(str(self.primary))
        names = {x["function"]["name"] for x in main.contextual_tools("这算是写完了？")}
        self.assertIn("workspace_test", names)
        self.assertIn("workspace_write", names)
        names = {x["function"]["name"] for x in main.contextual_tools("只读模式，别改文件，不要测试")}
        self.assertNotIn("workspace_write", names)
        self.assertNotIn("workspace_test", names)

    def test_retries_original_file_write_after_desktop_approval(self):
        work.set_designated_workspace(str(self.primary))
        target = self.extra / "verification.txt"
        worker = threading.Thread(target=answer_next, args=(str(self.extra), []))
        worker.start()
        write = ModelOutput(text="", tool_name="workspace_write",
                            tool_args={"path": str(target), "content": "checked"})
        ask = ModelOutput(text="", tool_name="request_permission",
                          tool_args={"capability": "folder", "target": str(self.extra), "reason": "保存结果"})
        with patch("main.generate_model_response_with_progress",
                   side_effect=[write, ask, write, ModelOutput(text="已保存结果。")]), patch("main.remember_turn"):
            body = json.loads(main.process_chat(main.ChatRequest(message=f"把验收结果写入 {target}")).body)
        worker.join()
        self.assertTrue(body["ok"], body)
        self.assertEqual(target.read_text(), "checked")
        self.assertFalse(work.paths_confined_to_designated({"path": str(target)}))

    @unittest.skipUnless(os.environ.get("GLOSSA_TEST_NATIVE_WINDOW") == "1", "interactive Windows fixture")
    def test_real_selected_window_click_and_type(self):
        import window_control as wc
        # A separate fixture process owns every window touched by this test.
        source = """
import os,win32con as c,win32gui as g
root=g.CreateWindow('Static','Glossa native control fixture',c.WS_OVERLAPPEDWINDOW|c.WS_VISIBLE,
                    150,150,340,180,0,0,0,None)
edit=g.CreateWindow('Edit','',c.WS_VISIBLE|c.WS_CHILD,10,10,180,25,root,100,0,None)
check=g.CreateWindow('Button','check',c.WS_VISIBLE|c.WS_CHILD|c.BS_AUTOCHECKBOX,10,50,100,26,root,101,0,None)
g.UpdateWindow(root)
print(root,os.getpid(),edit,check,flush=True)
g.PumpMessages()
"""
        with subprocess.Popen([sys.executable, "-c", source], stdout=subprocess.PIPE, text=True) as child:
            try:
                root, pid, edit, check = map(int, child.stdout.readline().split())
                choice = wc.select_window(root, pid)
                state = json.loads(wc.operate("window_inspect", {}, choice))
                wid = state["window_id"]
                self.assertTrue(any(c["id"] == str(edit) for c in state["controls"]))
                wc.operate("window_type", {"window_id": wid, "control": str(edit), "text": "desktop test"}, choice)
                import win32gui as gui, win32con as con
                self.assertEqual(gui.SendMessage(edit, con.WM_GETTEXTLENGTH), 12)
                x, y = next(c["center"] for c in state["controls"] if c["id"] == str(check))
                wc.operate("window_click", {"window_id": wid, "x": x, "y": y}, choice)
                self.assertEqual(gui.SendMessage(check, con.BM_GETCHECK), con.BST_CHECKED)
                with self.assertRaises(ValueError):
                    wc.operate("window_type", {"window_id": wid, "control": str(gui.GetDesktopWindow()), "text": "bad"}, choice)
                with self.assertRaises(ValueError):
                    wc.operate("window_type", {"window_id": "old", "control": str(edit), "text": "bad"}, choice)
            finally:
                child.terminate()
        with self.assertRaises((ValueError, OSError)):
            wc.verified_window(choice)


def run_reviewed_js(runtime, project, driver):
    # Fixed test fixtures only. Production always uses the Windows job and AppContainer.
    (runtime.parent / "scratch").mkdir()
    proc = subprocess.run([runtime / "node.exe", driver], cwd=project, capture_output=True, timeout=10)
    return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")
