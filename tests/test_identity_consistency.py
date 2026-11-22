from __future__ import annotations

import unittest
from pathlib import Path

import glossa_desktop
import glossa_launcher
import identity
import main


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {".py", ".md", ".txt", ".json", ".vbs", ".bat", ".cmd"}
FORBIDDEN_IDENTITY_TERMS = (
    "k" + "uro",
    "hu" + "tao",
    "\u9ed1\u732b",
    "\u732b\u8111",
    "\u732b\u722a",
    "\u7d2b\u706b",
)
RETIRED_TECHNICAL_FRAGMENTS = (
    "c" + "at_",
    "_c" + "at",
    "k" + "uro",
    "hu" + "tao",
)


class IdentityConsistencyTests(unittest.TestCase):
    def test_single_source_of_truth_uses_glossa_identity(self):
        self.assertEqual(identity.DISPLAY_NAME, "Glossa")
        self.assertEqual(identity.PRODUCT_NAME, "Glossa 桌面伙伴")
        self.assertEqual(identity.WINDOW_TITLE, "Glossa")
        self.assertEqual(identity.AWAKE_STATE, {"name": "Glossa", "state": "awake"})
        self.assertEqual(glossa_launcher.DESKTOP_WINDOW_TITLE, identity.WINDOW_TITLE)
        self.assertEqual(glossa_desktop.WINDOW_TITLE, identity.WINDOW_TITLE)

    def test_persona_locks_name_appearance_and_pronoun(self):
        persona = main.PERSONA_PATH.read_text(encoding="utf-8")
        prompt = main.PROMPT_PATH.read_text(encoding="utf-8")

        for required in ("你叫 Glossa", "灰棕色长发", "黑色帽子", "记录板", "红枫", "金色翅果"):
            self.assertIn(required, persona)
        self.assertIn("第三人称使用“她”", persona)
        for forbidden in FORBIDDEN_IDENTITY_TERMS:
            self.assertNotIn(forbidden.casefold(), persona.casefold())
            self.assertNotIn(forbidden.casefold(), prompt.casefold())

    def test_production_files_and_text_have_no_retired_identity(self):
        text_violations: list[str] = []
        name_violations: list[str] = []
        for path in PROJECT_ROOT.rglob("*"):
            relative = path.relative_to(PROJECT_ROOT)
            if any(part in {".venv", "data", "__pycache__", "tests"} for part in relative.parts):
                continue
            lowered_name = path.name.casefold()
            if any(term.casefold() in lowered_name for term in RETIRED_TECHNICAL_FRAGMENTS):
                name_violations.append(str(relative))
            if not path.is_file() or path.suffix.casefold() not in TEXT_SUFFIXES:
                continue
            text = path.read_text(encoding="utf-8-sig").casefold()
            for forbidden in FORBIDDEN_IDENTITY_TERMS:
                if forbidden.casefold() in text:
                    text_violations.append(f"{relative}: {forbidden}")
            for fragment in RETIRED_TECHNICAL_FRAGMENTS:
                if fragment.casefold() in text:
                    text_violations.append(f"{relative}: {fragment}")

        self.assertEqual(name_violations, [])
        self.assertEqual(text_violations, [])

    def test_live_identity_and_window_name_match(self):
        self.assertEqual(
            main.live(),
            {"status": "ok", "identity": {"name": "Glossa", "state": "awake"}},
        )
        self.assertEqual(glossa_desktop.DISPLAY_NAME, "Glossa")
        self.assertEqual(glossa_desktop.UiState.SILENT.value, "silent")
        self.assertFalse(hasattr(glossa_desktop, "STARTUP_GREETINGS"))


if __name__ == "__main__":
    unittest.main()
