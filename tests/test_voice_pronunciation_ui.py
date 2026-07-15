import json
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
CSS_PATH = ROOT / "web" / "styles.css"
JS_PATH = ROOT / "web" / "app.js"
ROW_FIELDS = {
    "value",
    "evidence_strength",
    "evidence_source",
    "uncertainty",
    "source_stage",
    "observed",
    "mastery_claimed",
}


class CspParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.csp = ""

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("http-equiv") == "Content-Security-Policy":
            self.csp = values.get("content", "")


class VoicePronunciationUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")
        parser = CspParser()
        parser.feed(cls.html)
        cls.csp = parser.csp

    def _section(self, start, end):
        return self.js.split(start, 1)[1].split(end, 1)[0]

    def _run_harness(self):
        boot = self.js.rfind("  bindNavigation();")
        self.assertGreater(boot, 0)
        suffix = r'''
  let metaContent = %s;
  globalThis.document = {
    getElementById: () => null,
    querySelector: (selector) => selector.includes("Content-Security-Policy") ? {content: metaContent} : null,
    querySelectorAll: () => []
  };
  Object.defineProperty(globalThis, "navigator", {configurable: true, value: {onLine: true, mediaDevices: {}}});
  globalThis.window = globalThis;
  const currentPolicy = staticMediaPolicyAllowsBlob();
  metaContent = "default-src 'self'; media-src 'self' blob:";
  const integratedPolicy = staticMediaPolicyAllowsBlob();

  const server = {lesson_id: "lesson:voice-runtime", dimensions: {}, stage_trace: []};
  state.lesson = {server, answers: blankLessonAnswers()};
  voiceRuntime = blankVoiceRuntime(server.lesson_id);
  state.lesson.answers.pronunciationMode = "session_audio";
  state.lesson.answers.ratings.pronunciation = "with_support";
  state.lesson.answers.ratings.pronunciationConfidence = "independent";
  state.lesson.answers.pronunciationStrength = .5;
  voiceRuntime.captureCompleted = true;
  voiceRuntime.consent = true;
  voiceRuntime.blob = {size: 9};
  const derived = currentPronunciationMastery();
  sealPronunciationObservation();
  disposeVoiceMedia("phase_exit", true);
  const afterPhaseExit = {
    captureCompleted: voiceRuntime.captureCompleted,
    consent: voiceRuntime.consent,
    blob: voiceRuntime.blob,
    objectUrl: voiceRuntime.objectUrl,
    mode: state.lesson.answers.pronunciationMode,
    observation: state.lesson.answers.ratings.pronunciation,
    confidence: state.lesson.answers.ratings.pronunciationConfidence,
    strength: state.lesson.answers.pronunciationStrength,
    sealed: state.lesson.answers.pronunciationReceipt,
    coded: codedPronunciationMastery(),
    mastery: practiceMastery(),
    privateEvidence: privatePracticeEvidence()
  };

  state.lesson.answers.pronunciationMode = "session_audio";
  state.lesson.answers.ratings.pronunciation = "independent";
  state.lesson.answers.ratings.pronunciationConfidence = "with_support";
  state.lesson.answers.pronunciationStrength = .25;
  state.lesson.answers.pronunciationReceipt = {...derived};
  voiceRuntime.captureCompleted = true;
  voiceRuntime.consent = true;
  voiceRuntime.blob = {size: 4};
  disposeVoiceMedia("explicit_delete", true);
  const afterDelete = {
    captureCompleted: voiceRuntime.captureCompleted,
    consent: voiceRuntime.consent,
    blob: voiceRuntime.blob,
    mode: state.lesson.answers.pronunciationMode,
    observation: state.lesson.answers.ratings.pronunciation,
    confidence: state.lesson.answers.ratings.pronunciationConfidence,
    strength: state.lesson.answers.pronunciationStrength,
    sealed: state.lesson.answers.pronunciationReceipt,
    coded: codedPronunciationMastery()
  };

  document.permissionsPolicy = {allowsFeature: (feature) => feature === "microphone"};
  globalThis.isSecureContext = true;
  globalThis.MediaRecorder = function MediaRecorder() {};
  navigator.mediaDevices.getUserMedia = () => {
    const error = new Error("Deterministic test denial");
    error.name = "NotAllowedError";
    return Promise.reject(error);
  };
  state.authorized = true;
  state.voiceCapability = {
    available: true,
    status: "available_browser_ui_only",
    surface: "browser_ui_only",
    host: {microphone_policy: "available_same_origin", session_blob_playback: "available"},
    browser_runtime: {media_recorder: "unknown_until_runtime", microphone_permission: "unknown_until_runtime"},
    consent: "explicit_per_attempt",
    raw_audio: {custody: "browser_page_memory_only", upload: "unavailable", storage: "unavailable"},
    processing: {cloud: "none", transcription: "none", speech_scoring: "none"},
    capture_api_route: "none",
    coded_receipt_route: "/v1/practice"
  };
  const denyServer = {lesson_id: "lesson:voice-denied", dimensions: {}, stage_trace: []};
  state.lesson = {server: denyServer, answers: blankLessonAnswers()};
  voiceRuntime = blankVoiceRuntime(denyServer.lesson_id);
  voiceRuntime.consent = true;
  startVoiceRecording().then(() => {
    const denied = {
      state: voiceRuntime.state,
      code: voiceRuntime.code,
      consent: voiceRuntime.consent,
      captureCompleted: voiceRuntime.captureCompleted,
      blob: voiceRuntime.blob,
      objectUrl: voiceRuntime.objectUrl,
      stream: voiceRuntime.stream,
      chunks: voiceRuntime.chunks
    };
    process.stdout.write(JSON.stringify({currentPolicy, integratedPolicy, derived, afterPhaseExit, afterDelete, denied}));
  });
}());
''' % json.dumps(self.csp)
        result = subprocess.run(
            ["node"],
            input=self.js[:boot] + suffix,
            text=True,
            capture_output=True,
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_voice_lab_has_explicit_attempt_consent_and_complete_alternatives(self):
        combined = self.html + "\n" + self.js
        for copy in (
            "Voice Pronunciation Lab",
            "Consent to this one microphone attempt",
            "Unchecked by default",
            "Spoken without transcript",
            "Text, sign, or visual path",
            "Not today",
            "Code-switch naturally",
            "no pivot language or language label is required",
        ):
            self.assertIn(copy.lower(), combined.lower())
        builder = self._section("function voicePronunciationLab", "function lessonFormPanel")
        self.assertIn('consent.type = "checkbox"', builder)
        self.assertIn('consent.checked = voiceRuntime.consent', builder)
        self.assertIn('consent.dataset.voiceconsent = "attempt"', builder.lower())
        self.assertIn('audio.controls = true', builder)
        self.assertIn('aria-live', builder)

    def test_media_is_page_memory_only_with_playback_delete_timer_and_teardown(self):
        voice = self._section("function blankVoiceRuntime", "function lessonFormPanel")
        for token in (
            "navigator.mediaDevices.getUserMedia",
            "new window.MediaRecorder",
            'recorder.addEventListener("dataavailable"',
            "new Blob",
            "URL.createObjectURL",
            "URL.revokeObjectURL",
            "VOICE_MAX_MS",
            "formatVoiceTimer",
            "stopVoiceTracks",
            "disposeVoiceMedia",
            'remove.dataset.voiceAction = "delete"',
        ):
            self.assertIn(token, voice)
        self.assertIn('window.addEventListener("pagehide"', self.js)
        self.assertIn('runtime.discardOnStop || runtime.state !== "requesting"', voice)
        self.assertIn('disposeVoiceMedia("phase_exit", true)', self.js)
        self.assertIn('disposeVoiceMedia("recovery", true)', self.js)
        self.assertIn('disposeVoiceMedia("completion", true)', self.js)
        self.assertIn('disposeVoiceMedia("unauthorized", true)', self.js)
        for forbidden in (
            "SpeechRecognition", "webkitSpeechRecognition", "FormData", "requestJson(",
            "mutateJson(", "localStorage", "sessionStorage", "indexedDB"
        ):
            self.assertNotIn(forbidden, voice)

    def test_browser_host_playback_and_service_capabilities_are_not_collapsed(self):
        voice = self._section("function voiceEnvironment()", "function voiceEnvironmentMessage")
        for signal in (
            "window.isSecureContext",
            "navigator.mediaDevices",
            "window.MediaRecorder",
            "hostVoiceCapabilityState()",
            "microphonePolicyState()",
            "staticMediaPolicyAllowsBlob()",
            "state.capabilityPaths.has(ROUTES.practice)",
        ):
            self.assertIn(signal, voice)
        self.assertIn("state.voiceCapability", self.js)
        for label in (
            "Browser capture", "Host voice capability", "Browser permission policy",
            "Session playback policy", "Coded receipt service"
        ):
            self.assertIn(label, self.js)
        self.assertIn("media-src 'self' blob:", self.csp)
        result = self._run_harness()
        self.assertTrue(result["currentPolicy"])
        self.assertTrue(result["integratedPolicy"])

    def test_denied_no_device_unsupported_offline_and_policy_paths_are_explicit(self):
        combined = self.js.lower()
        for code in (
            "offline", "insecure_context", "unsupported", "host_capability_unavailable",
            "permission_policy_blocked",
            "playback_policy_blocked", "permission_denied", "no_device",
            "device_unavailable", "capture_error"
        ):
            self.assertIn(code, combined)
        for copy in (
            "microphone permission was denied",
            "no microphone device is available",
            "browser does not expose both getusermedia and mediarecorder",
            "offline: microphone capture is paused",
            "service does not advertise the complete ui-only voice boundary",
            "browser feature policy currently blocks microphone access",
            "static media policy does not permit session blob playback",
        ):
            self.assertIn(copy, combined)
        denied = self._run_harness()["denied"]
        self.assertEqual(denied["state"], "error")
        self.assertEqual(denied["code"], "permission_denied")
        self.assertFalse(denied["consent"])
        self.assertFalse(denied["captureCompleted"])
        self.assertIsNone(denied["blob"])
        self.assertIsNone(denied["objectUrl"])
        self.assertIsNone(denied["stream"])
        self.assertEqual(denied["chunks"], [])

    def test_phase_exit_seals_only_coded_row_and_destroys_session_audio_claim(self):
        result = self._run_harness()
        expected = result["derived"]
        self.assertEqual(set(expected), ROW_FIELDS)
        self.assertEqual(expected["evidence_source"], "self_report")
        self.assertFalse(expected["mastery_claimed"])

        after = result["afterPhaseExit"]
        self.assertFalse(after["captureCompleted"])
        self.assertFalse(after["consent"])
        self.assertIsNone(after["blob"])
        self.assertIsNone(after["objectUrl"])
        self.assertIsNone(after["mode"])
        self.assertIsNone(after["observation"])
        self.assertIsNone(after["confidence"])
        self.assertIsNone(after["strength"])
        self.assertEqual(after["sealed"], expected)
        self.assertEqual(after["coded"], expected)
        self.assertEqual(after["mastery"]["pronunciation"], expected)
        self.assertEqual(set(after["mastery"]["pronunciation"]), ROW_FIELDS)
        self.assertNotIn("pronunciation", after["privateEvidence"])
        self.assertNotIn("audio", json.dumps(after["privateEvidence"]).lower())

    def test_explicit_delete_clears_media_mode_observation_and_sealed_row(self):
        after = self._run_harness()["afterDelete"]
        self.assertFalse(after["captureCompleted"])
        self.assertFalse(after["consent"])
        self.assertIsNone(after["blob"])
        self.assertIsNone(after["mode"])
        self.assertIsNone(after["observation"])
        self.assertIsNone(after["confidence"])
        self.assertIsNone(after["strength"])
        self.assertIsNone(after["sealed"])
        self.assertIsNone(after["coded"])

    def test_final_practice_payload_has_exact_optional_row_and_no_media_state(self):
        mastery = self._section("function practiceMastery()", "function privatePracticeEvidence()")
        completion = self._section("async function completeLesson()", "async function advanceLesson()")
        practice_request = completion.split("await mutateJson(ROUTES.practice", 1)[1].split("}, lesson.practiceKey)", 1)[0]
        self.assertIn("codedPronunciationMastery()", mastery)
        self.assertIn("mastery.pronunciation = pronunciation", mastery)
        self.assertIn("mastery: practiceMastery()", completion)
        for forbidden in ("voiceRuntime", "Blob", "objectUrl", "chunks", "transcript"):
            self.assertNotIn(forbidden, mastery)
            self.assertNotIn(forbidden, practice_request)

    def test_controls_are_keyboard_native_responsive_reduced_motion_and_forced_color_safe(self):
        self.assertIn(".voice-recorder-controls", self.css)
        self.assertIn(".voice-capability-grid", self.css)
        self.assertIn(".voice-consent:has(input:checked)", self.css)
        self.assertIn("min-height: max-content", self.css)
        self.assertIn("@media (max-width: 620px)", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("forced-colors: active", self.css)
        self.assertIn(".voice-lab", self.css.split("@media (forced-colors: active)", 1)[1])
        self.assertIn('start.type = "button"', self.js)
        self.assertIn('stop.type = "button"', self.js)
        self.assertIn('remove.type = "button"', self.js)


if __name__ == "__main__":
    unittest.main()
