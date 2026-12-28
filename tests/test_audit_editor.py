"""Offline executable checks for editor timing and preview geometry."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from core import transcriber

WEB = Path(__file__).resolve().parents[1] / "studio" / "web"
COMPONENTS = WEB / "src" / "components"


def read_component(name):
    return (COMPONENTS / f"{name}.tsx").read_text(encoding="utf-8")


class EditorTests(unittest.TestCase):
    def test_only_upload_on_confirmed_save(self):
        editor = read_component("ClipEditorModal")
        self.assertIn("URL.createObjectURL(pendingOverlay)", editor)
        self.assertIn("URL.revokeObjectURL(url)", editor)
        self.assertNotIn("api.uploadClipOverlay", editor.split("const prepareOverrides")[0])
        self.assertEqual(editor.count("api.uploadClipOverlay"), 1)
        self.assertEqual(editor.count("await prepareOverrides()"), 1)
        self.assertNotIn("onApplyToAll(await prepareOverrides()", editor)
        self.assertIn('"hook_text","hf_overlay_events"', editor)
        self.assertIn("pendingOverlay, true", editor)
        self.assertIn('"?draft=true"', (WEB / "src/api.ts").read_text(encoding="utf-8"))
        self.assertEqual(editor.count("disabled={saving || loading || !projectId"), 3)
        self.assertIn("overlay_image_path: null", editor)
        self.assertIn("setPendingOverlay(null)", editor.split("overlay_image_path: null")[-1])

    def test_editor_playback_contract(self):
        editor = read_component("ClipEditorModal")
        live = read_component("ClipLivePreview")
        mockup = read_component("WysiwygPreview")
        self.assertNotIn("endSec - 2.0", editor)
        self.assertNotIn("startSec + 2.0", editor)
        self.assertIn("Math.round(Math.max(0, seconds) * 10) / 10", editor)
        self.assertIn("onVideoLoaded?.()", live)
        self.assertIn("previewTimeSec < safeNum(config.hook_duration_sec", live)
        self.assertIn("config.subtitle_y_pct == null ? \"translateY(-100%)\"", live)
        self.assertIn("setShowLayers(!videoSrc)", mockup)
        for screen in (live, mockup):
            self.assertIn("safeHookYPct(", screen)
            self.assertIn("safeSubtitleMarginV(", screen)
            self.assertIn("retVideoUrl", screen)

    def test_project_webcam_and_dialog(self):
        editor = read_component("ClipEditorModal")
        picker = read_component("WebcamPickerModal")
        self.assertIn("initialTime={webcamTime}", editor)
        self.assertIn("webcam_region: region, webcam_locked: true", editor)
        self.assertIn("source={projectSource}", editor)
        self.assertIn("projectId={projectId}", editor)
        self.assertNotIn("58vh", picker)
        self.assertIn("var(--ui-vh)", picker)
        self.assertIn("min-h-0 overflow-y-auto", picker)
        self.assertIn('role="dialog"', picker)
        self.assertIn("useDialog(open, onClose)", picker)
        self.assertIn("id !== generation.current", picker)

    @unittest.skipUnless(shutil.which("node") and (WEB / "node_modules/typescript").exists(),
                         "Requires local Studio web development dependencies")
    def test_typescript_preview_matches_renderer(self):
        words = [
            {"start": n / 4, "end": n / 4 + 0.2, "word": word,
             "hidden": n == 3, "censored": n == 7}
            for n, word in enumerate(
                ["В", "26", "-м", "секрет", "-то", "году.", "Была", "здесь", "встреча",
                 "очень", "долгожданная", "и", "громкая", "для", "всех", "нас"]
            )
        ]
        words.extend([{"start": 5.2, "end": 5.5, "word": "После"},
                      {"start": 5.6, "end": 5.8, "word": "паузы!"}])
        js = """
const fs = require("node:fs");
const ts = require("typescript");
const source = fs.readFileSync("src/utils/clipPreview.ts", "utf8");
const {outputText} = ts.transpileModule(source, {compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020
}});
const helpers = {};
new Function("exports", outputText)(helpers);
const words = JSON.parse(fs.readFileSync(0, "utf8"));
console.log(JSON.stringify({
  balanced: helpers.karaokeLayout(["12345678", "1234", "1234", "12345678"], 96),
  oversized: helpers.karaokeLayout(["a".repeat(32)], 96),
  phrases: helpers.subtitleCues(words, 0.1, 6, false),
  karaoke: helpers.subtitleCues(words, 0.1, 6, true),
  small: helpers.overlayBox(108,192,0,1,1),
  tall: helpers.overlayBox(1080,3840,1,0,1),
  webcam: helpers.webcamBox([0.75,0.75,0.25,0.25],16/9,16/9)
}));
"""
        result = subprocess.run(
            ["node", "-e", js], cwd=WEB, input=json.dumps(words), text=True, encoding="utf-8",
            check=True, capture_output=True, timeout=30
        )
        preview = json.loads(result.stdout)
        tokens = [transcriber.Word(w["start"], w["end"], w["word"],
                                   hidden=w.get("hidden", False), censored=w.get("censored", False))
                  for w in words]
        phrases = transcriber.phrases_to_events(transcriber.group_words(tokens))
        self.assertEqual(
            [(cue["start"], cue["end"], " ".join(w["word"] for w in cue["words"]))
             for cue in preview["phrases"]],
            [(max(0.1, start), end, text) for start, end, text in phrases],
        )
        cues = transcriber.build_karaoke_cues(tokens, 0.1, 6)
        self.assertEqual(len(preview["karaoke"]), len(cues))
        for actual, expected in zip(preview["karaoke"], cues):
            self.assertAlmostEqual(actual["start"], expected["start"] + 0.1)
            self.assertAlmostEqual(actual["end"], expected["end"] + 0.1)
            self.assertEqual([w["word"] for w in actual["words"]],
                             [w["word"] for w in expected["words"]])
        self.assertEqual(preview["balanced"], {"split": 2, "size": 96})
        self.assertEqual(preview["oversized"], {"split": 0, "size": 72})
        self.assertEqual(preview["small"], {"width": "10%", "left": "5%", "top": "95%"})
        self.assertEqual(preview["tall"], {"width": "50%", "left": "75%", "top": "50%"})
        self.assertEqual(preview["webcam"]["left"], "-300%")
        self.assertEqual(preview["webcam"]["width"], "400%")
