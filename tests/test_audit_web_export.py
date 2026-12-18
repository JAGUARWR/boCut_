"""Cross-platform offline contracts. See also tests/web_matrix.cjs for layout tests."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import audit_public_export, verify_web_dist

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "studio/web/src"


class WebExportAudit(unittest.TestCase):
    def test_lazy_asset_and_stale_html_block_packaging(self):
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            (dist / ".vite").mkdir()
            (dist / "index.html").write_text("app.js")
            (dist / "app.js").write_text("import('modal.js')")
            manifest = {
                "index.html": {"file": "app.js", "isEntry": True, "dynamicImports": ["modal"]},
                "modal": {"file": "modal.js"},
            }
            (dist / ".vite/manifest.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                verify_web_dist.verify_dist(dist)
            (dist / "modal.js").write_text("loaded")
            verify_web_dist.verify_dist(dist)
            (dist / "index.html").write_text("old.js")
            with self.assertRaises(ValueError):
                verify_web_dist.verify_dist(dist)
        for installer in ("installer.iss", "installer-update.iss"):
            script = (ROOT / "packaging" / installer).read_text(encoding="utf-8")
            self.assertIn(r".vite\manifest.json", script)
            self.assertIn("recursesubdirs", script)

    def test_git_names_keep_unicode_and_spaces(self):
        with patch.object(audit_public_export.subprocess, "run") as run:
            run.return_value.stdout = "пример/ ключ.txt\0".encode()
            self.assertEqual(audit_public_export.export_files(), [
                ROOT / "пример" / " ключ.txt"
            ])
            self.assertIn("-z", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["cwd"], str(ROOT))
            self.assertTrue(run.call_args.kwargs["check"])

    def test_export_files_ignores_hostile_git_env_and_foreign_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "GIT_DIR": str(Path(tmp) / "fake.git"),
                "GIT_WORK_TREE": tmp,
                "GIT_INDEX_FILE": str(Path(tmp) / "fake.index"),
            }
            with patch.dict(os.environ, env):
                files = audit_public_export.export_files()
        self.assertTrue(any(p.name == "audit_public_export.py" for p in files))
        self.assertTrue(all(p.is_relative_to(ROOT) for p in files))

    def test_export_rejects_private_files_and_read_errors_without_printing_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (".env.local", "studio.db", "AGENT_REPORT.txt", "locked.txt", "build.spec"):
                (root / name).write_text("sk-" + "Z" * 24)
            out = io.StringIO()
            original = Path.read_text

            def read(path, **kwargs):
                if path.name == "locked.txt":
                    raise PermissionError
                return original(path, **kwargs)

            with patch.object(Path, "read_text", read), redirect_stdout(out):
                self.assertEqual(audit_public_export.main(["--dir", tmp]), 1)
            for file in root.iterdir():
                self.assertIn(file.name, out.getvalue())
            self.assertNotIn("ZZZZ", out.getvalue())

    def test_scaled_dialog_and_keyboard_contract(self):
        for path in (SRC / "components").glob("*Modal.tsx"):
            with self.subTest(path=path):
                source = path.read_text(encoding="utf-8")
                self.assertIn('role="dialog"', source)
                self.assertIn("useDialog(", source)
                self.assertNotRegex(source, r"\d+vh\b")
        dialog = (SRC / "hooks/useDialog.ts").read_text(encoding="utf-8")
        self.assertIn("stack[stack.length - 1] !== panel", dialog)
        self.assertIn("previous.focus", dialog)

    def test_poll_refresh_and_rerender_do_not_reset_drafts(self):
        app = (SRC / "App.tsx").read_text(encoding="utf-8")
        self.assertIn("document.hidden || inFlight", app)
        self.assertIn("if (stale) return", app)
        self.assertIn("webcamDraft.current.apply(region)", app)
        self.assertIn('wizardMode === "rerender"', app)
        self.assertIn('import("./components/ClipEditorModal")', app)
        batch = (SRC / "components/BatchReelsModal.tsx").read_text(encoding="utf-8")
        self.assertIn("[open, selectionKey]", batch)
        self.assertIn("timer !== pollRef.current", batch)
        self.assertNotIn("[open, clips]", batch)
        for screen, count in (("ClipsGrid", 2), ("ProjectsView", 1)):
            source = (SRC / f"components/{screen}.tsx").read_text(encoding="utf-8")
            self.assertGreaterEqual(source.count("window.confirm("), count)
