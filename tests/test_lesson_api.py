import http.client
import json
import tempfile
import threading
import unittest

from hapa_language.api import create_server
from hapa_language.domain import LESSON_STAGE_IDS


class LessonApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.server = create_server(port=0, state_root=self.temporary.name)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.origin = "http://" + self.host

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, key=None, *, bearer=True, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=3
        )
        request_headers = {"Host": self.host}
        if bearer:
            request_headers["Authorization"] = "Bearer " + self.server.api_token
        request_headers.update(headers or {})
        encoded = None
        if body is not None:
            encoded = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if key is not None:
            request_headers["Idempotency-Key"] = key
        connection.request(method, path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        payload = json.loads(response.read())
        result = response.status, dict(response.getheaders()), payload
        connection.close()
        return result

    def test_resume_route_and_mutations_are_protected_and_csrf_guarded(self):
        routes = self.request("GET", "/v1/routes")[2]["routes"]
        self.assertIn(
            ("GET", "/v1/lessons/{lesson}"),
            {(row["method"], row["path"]) for row in routes},
        )
        self.assertEqual(
            self.request("GET", "/v1/lessons/lesson:missing", bearer=False)[0],
            401,
        )
        self.assertEqual(
            self.request(
                "POST", "/v1/lessons/start", {"card_id": "C01"}, bearer=False
            )[0],
            403,
        )
        missing_key = self.request(
            "POST", "/v1/lessons/start", {"card_id": "C01"}
        )
        self.assertEqual(missing_key[0], 400)
        self.assertEqual(missing_key[2]["error"]["code"], "idempotency_key_required")

        exchanged = self.request(
            "POST",
            "/session/bootstrap",
            bearer=False,
            headers={
                "Origin": self.origin,
                "Sec-Fetch-Site": "same-origin",
                "X-Hapa-Bootstrap": "first-party-ui-v1",
            },
        )
        self.assertEqual(exchanged[0], 200)
        self.assertEqual(exchanged[2]["session_state"], "created")
        cookie = exchanged[1]["Set-Cookie"].split(";", 1)[0]
        csrf = exchanged[2]["csrf_token"]
        browser_headers = {
            "Origin": self.origin,
            "Cookie": cookie,
            "Idempotency-Key": "lesson.browser.start",
        }
        self.assertEqual(
            self.request(
                "POST",
                "/v1/lessons/start",
                {"card_id": "C01"},
                bearer=False,
                headers=browser_headers,
            )[0],
            403,
        )
        browser_headers["X-Hapa-CSRF"] = csrf
        self.assertEqual(
            self.request(
                "POST",
                "/v1/lessons/start",
                {"card_id": "C01"},
                bearer=False,
                headers=browser_headers,
            )[0],
            200,
        )

    def test_api_runs_the_canonical_flow_resumes_and_never_echoes_raw_content(self):
        started = self.request(
            "POST",
            "/v1/lessons/start",
            {
                "card_id": "C01",
                "learner_id": "learner:local",
                "lesson_id": "lesson:api-flow",
            },
            "lesson.api.start",
        )
        self.assertEqual(started[0], 200)
        lesson = started[2]["lesson"]
        self.assertEqual(tuple(lesson["sequence"]), LESSON_STAGE_IDS)
        self.assertFalse(lesson["english_required"])
        shown = self.request("GET", "/v1/lessons/lesson:api-flow")
        self.assertEqual(shown[0], 200)
        self.assertEqual(shown[2]["lesson"], lesson)
        self.assertEqual(shown[2]["resume"]["next_stage_id"], "scene_elicitation")

        early = self.request(
            "POST",
            "/v1/lessons/complete",
            {"lesson_id": lesson["lesson_id"], "expected_version": 1},
            "lesson.api.complete.early",
        )
        self.assertEqual(early[0], 409)
        self.assertEqual(early[2]["error"]["code"], "lesson_incomplete")
        wrong = self.request(
            "POST",
            "/v1/lessons/step",
            {"lesson_id": lesson["lesson_id"], "step": "forms"},
            "lesson.api.wrong-stage",
        )
        self.assertEqual(wrong[0], 409)
        self.assertEqual(wrong[2]["error"]["code"], "lesson_step_mismatch")

        canary = "PRIVATE API LESSON CANARY"
        invalid = self.request(
            "POST",
            "/v1/lessons/step",
            {
                "lesson_id": lesson["lesson_id"],
                "observation": {"raw_transcript": canary},
            },
            "lesson.api.raw",
        )
        self.assertEqual(invalid[0], 400)
        self.assertEqual(invalid[2]["error"]["code"], "invalid_lesson_observation")
        self.assertNotIn(canary, json.dumps(invalid[2]))
        self.assertEqual(len(self.server.service.storage.events("private")), 1)

        for index, stage_id in enumerate(LESSON_STAGE_IDS):
            observation = {"outcome": "observed"}
            if stage_id == "scene_elicitation":
                observation.update(
                    {
                        "dimensions": {
                            "recognition": {"value": 0.5, "evidence_strength": 0.4, "source": "learner_action"},
                            "interpretation": {"value": 0.4, "evidence_strength": 0.3, "source": "learner_action"},
                            "confidence": {"value": 0.3, "evidence_strength": 0.2, "source": "self_report"},
                        },
                        "response_language": "und",
                    }
                )
            elif stage_id == "production":
                observation["dimensions"] = {
                    "production": {"value": 0.5, "evidence_strength": 0.5, "source": "learner_action"}
                }
            elif stage_id == "contribution_invitation":
                observation["contribution_intent"] = "considering"
            stepped = self.request(
                "POST",
                "/v1/lessons/step",
                {
                    "lesson_id": lesson["lesson_id"],
                    "step": stage_id,
                    "expected_version": lesson["version"],
                    "observation": observation,
                },
                "lesson.api.step.%d" % index,
            )
            self.assertEqual(stepped[0], 200)
            lesson = stepped[2]["lesson"]

        ready = self.request("GET", "/v1/lessons/lesson:api-flow")[2]
        self.assertTrue(ready["resume"]["can_complete"])
        completed = self.request(
            "POST",
            "/v1/lessons/complete",
            {"lesson_id": lesson["lesson_id"], "expected_version": lesson["version"]},
            "lesson.api.complete",
        )
        self.assertEqual(completed[0], 200)
        self.assertEqual(completed[2]["lesson"]["completion_quality"], "completed_with_evidence")
        self.assertFalse(completed[2]["lesson"]["completion_summary"]["mastery_claimed"])
        self.assertEqual(self.request("GET", "/v1/reviews")[2]["count"], 1)
        self.assertEqual(self.server.service.storage.events("public"), [])
        rendered_export = json.dumps(
            self.request("GET", "/v1/interchange/export")[2], ensure_ascii=False
        )
        self.assertNotIn("learner:local", rendered_export)
        self.assertNotIn(canary, rendered_export)


if __name__ == "__main__":
    unittest.main()
