import http.client
import io
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from hapa_language.api import MAX_REQUEST_BODY, create_server
from hapa_language.cli import main as cli_main


ROOT = Path(__file__).resolve().parents[1]
AS_OF = "2026-07-15T12:00:00Z"
CANARY = "HAPA_PRIVATE_RECOMMENDATION_CANARY"


def command(**updates):
    value = {
        "schema_version": "hapa.language.recommendation-request.v1",
        "learner_id": "learner:local",
        "as_of": AS_OF,
        "limit": 3,
        "weights": {},
        "dry_run": True,
    }
    value.update(updates)
    return value


def later_timestamp(value):
    source = value[:-1]
    if "." in source:
        whole, fraction = source.rsplit(".", 1)
        source = whole + "." + fraction.ljust(6, "0")
    parsed = datetime.fromisoformat(source + "+00:00") + timedelta(days=1)
    return parsed.isoformat(timespec="microseconds").replace("+00:00", "Z")


def mastery():
    return {
        name: {
            "value": 0.7,
            "evidence_strength": 0.7,
            "evidence_source": "learner_action",
            "uncertainty": 0.3,
            "source_stage": "novel_application",
            "observed": True,
            "mastery_claimed": False,
        }
        for name in (
            "recognition",
            "production",
            "conceptual_interpretation",
            "confidence",
        )
    }


class RecommendationSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_root = Path(self.temporary.name) / "state"
        self.server = create_server(port=0, state_root=self.state_root)
        self.service = self.server.service
        self.service.profile_onboard(
            {
                "learner_id": "learner:local",
                "known_languages": ["English", "Korean"],
                "goals": ["notice_meaning_differences", "conversation"],
                "privacy_acknowledged": True,
            },
            "recommendation.surface.onboard",
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1:%d" % self.server.bind_port
        self.origin = "http://" + self.host
        self.bearer = {"Authorization": "Bearer " + self.server.api_token}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.bind_port, timeout=3
        )
        request_headers = {"Host": self.host}
        request_headers.update(headers or {})
        encoded = body
        if isinstance(body, dict):
            encoded = json.dumps(body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        connection.request(method, path, body=encoded, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        result = response.status, dict(response.getheaders()), raw, json.loads(raw)
        connection.close()
        return result

    def invoke_cli(self, *arguments, stdin=""):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = cli_main(
            ["--state-root", str(self.state_root), *arguments],
            stdin=io.StringIO(stdin),
            stdout=stdout,
            stderr=stderr,
        )
        rendered = stdout.getvalue() or stderr.getvalue()
        return code, rendered.encode("utf-8"), json.loads(rendered)

    def bootstrap_session(self):
        status, headers, _raw, payload = self.request(
            "POST",
            "/session/bootstrap",
            None,
            {
                "Origin": self.origin,
                "Sec-Fetch-Site": "same-origin",
                "X-Hapa-Bootstrap": "first-party-ui-v1",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["session_state"], "created")
        return headers["Set-Cookie"].split(";", 1)[0], payload["csrf_token"]

    def history(self):
        return {
            "private_count": len(self.service.storage.events("private")),
            "public_count": len(self.service.storage.events("public")),
            "private_digest": self.service.storage.projection_digest("private"),
            "public_digest": self.service.storage.projection_digest("public"),
        }

    def test_policy_preview_routes_and_capabilities_are_truthful_nonmutations(self):
        routes = self.service.routes()["routes"]
        by_route = {(row["method"], row["path"]): row for row in routes}
        for key in (
            ("GET", "/v1/recommendations/policy"),
            ("POST", "/v1/recommendations/preview"),
        ):
            self.assertIn(key, by_route)
            self.assertFalse(by_route[key]["mutation"])
        capability = self.service.capabilities()["capabilities"]["recommendations"]
        self.assertEqual(capability["status"], "available_local_private")
        self.assertEqual(capability["factor_count"], 12)
        self.assertEqual(capability["persistence"], "preview_only_never_stored")

    def test_service_api_and_cli_preview_are_canonical_byte_equivalent_and_nonstoring(self):
        before = self.history()
        direct = self.service.recommendation_preview(command())
        status, _headers, api_raw, api_payload = self.request(
            "POST", "/v1/recommendations/preview", command(), self.bearer
        )
        self.assertEqual(status, 200)
        code, cli_raw, cli_payload = self.invoke_cli(
            "recommendation", "preview", "--json", json.dumps(command(), separators=(",", ":"))
        )
        self.assertEqual(code, 0)
        canonical = json.dumps(
            direct,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        self.assertEqual(api_raw, canonical)
        self.assertEqual(cli_raw.rstrip(b"\n"), canonical)
        self.assertEqual(api_payload, direct)
        self.assertEqual(cli_payload, direct)
        self.assertEqual(self.history(), before)
        self.assertTrue(direct["live_history_unchanged"])
        self.assertEqual(direct["status"], "computed_not_stored")

    def test_policy_get_and_cli_are_identical(self):
        direct = self.service.recommendation_policy()
        status, _headers, api_raw, payload = self.request(
            "GET", "/v1/recommendations/policy", headers=self.bearer
        )
        code, cli_raw, cli_payload = self.invoke_cli("recommendation", "policy")
        self.assertEqual(status, 200)
        self.assertEqual(code, 0)
        canonical = json.dumps(direct, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.assertEqual(api_raw, canonical)
        self.assertEqual(cli_raw.rstrip(b"\n"), canonical)
        self.assertEqual(payload, cli_payload)

    def test_preview_requires_auth_origin_csrf_json_and_bounded_body_but_no_idempotency(self):
        self.assertEqual(
            self.request(
                "POST",
                "/v1/recommendations/preview",
                command(),
                {"Origin": self.origin},
            )[0],
            401,
        )
        evil = dict(self.bearer)
        evil["Origin"] = "http://evil.example"
        self.assertEqual(
            self.request("POST", "/v1/recommendations/preview", command(), evil)[0],
            403,
        )
        status = self.request(
            "POST", "/v1/recommendations/preview", command(), self.bearer
        )[0]
        self.assertEqual(status, 200)
        cookie, csrf = self.bootstrap_session()
        browser = {"Cookie": cookie, "Origin": self.origin}
        self.assertEqual(
            self.request("POST", "/v1/recommendations/preview", command(), browser)[0],
            403,
        )
        browser["X-Hapa-CSRF"] = csrf
        self.assertEqual(
            self.request("POST", "/v1/recommendations/preview", command(), browser)[0],
            200,
        )
        self.assertEqual(
            self.request(
                "POST",
                "/v1/recommendations/preview",
                b"{}",
                {**self.bearer, "Content-Type": "text/plain"},
            )[0],
            415,
        )
        self.assertEqual(
            self.request(
                "POST",
                "/v1/recommendations/preview",
                headers={
                    **self.bearer,
                    "Content-Type": "application/json",
                    "Content-Length": str(MAX_REQUEST_BODY + 1),
                },
            )[0],
            413,
        )

    def test_preview_rejects_unknown_fields_nonpreview_and_runtime_time_defaults(self):
        probes = [
            command(extra="forbidden"),
            command(dry_run=False),
            command(as_of=None),
        ]
        for probe in probes:
            status, _headers, _raw, payload = self.request(
                "POST", "/v1/recommendations/preview", probe, self.bearer
            )
            self.assertEqual(status, 400)
            self.assertFalse(payload["ok"])
        code, _raw, payload = self.invoke_cli(
            "recommendation",
            "preview",
            "--learner-id",
            "learner:local",
            "--limit",
            "3",
            "--dry-run",
        )
        self.assertEqual(code, 1)
        self.assertEqual(payload["error"]["code"], "invalid_request")

    def test_private_canary_never_crosses_service_api_or_cli_projection(self):
        self.service.practice(
            {
                "card_id": "C01",
                "learner_id": "learner:local",
                "stage": "novel_application",
                "attempt": {
                    "cue_id": "recommendation.canary",
                    "response_mode": "typed",
                    "response_present": True,
                    "intervention": {"kind": "none", "applied": False},
                    "outcome": "partial",
                },
                "feedback": {
                    "codes": ["feedback.coded"],
                    "form_errors": [],
                    "concept_errors": ["concept.distance_only_rule"],
                },
                "mastery": mastery(),
                "private_evidence": {"raw_transcript": CANARY},
            },
            "recommendation.canary.practice",
        )
        direct = self.service.recommendation_preview(command())
        api = self.request(
            "POST", "/v1/recommendations/preview", command(), self.bearer
        )[3]
        cli = self.invoke_cli(
            "recommendation", "preview", "--json", json.dumps(command())
        )[2]
        for value in (direct, api, cli):
            rendered = json.dumps(value)
            self.assertNotIn(CANARY, rendered)
            for forbidden in (
                "raw_transcript",
                "raw_audio",
                "raw_video",
                "private_evidence",
            ):
                self.assertNotIn(forbidden, rendered)

    def test_service_created_unobserved_mastery_previews_at_a_later_as_of(self):
        recorded = self.service.practice(
            {
                "card_id": "C02",
                "learner_id": "learner:local",
                "stage": "novel_application",
            },
            "recommendation.surface.unobserved-practice",
        )["practice"]
        for name in (
            "recognition",
            "production",
            "conceptual_interpretation",
            "confidence",
        ):
            self.assertEqual(
                recorded["mastery"][name],
                {
                    "value": None,
                    "evidence_strength": 0,
                    "evidence_source": "unobserved",
                    "uncertainty": 1.0,
                    "source_stage": "novel_application",
                    "observed": False,
                    "mastery_claimed": False,
                },
            )
        later = later_timestamp(recorded["observed_at"])
        before_preview = self.history()
        projected = self.service.recommendation_preview(
            command(as_of=later, limit=10)
        )
        self.assertEqual(self.history(), before_preview)
        c02 = next(
            row
            for row in projected["recommendations"]
            if row["candidate_code"] == "C02"
        )
        self.assertEqual(
            c02["obligations"]["required_dimension_gaps"],
            [
                "recognition",
                "production",
                "conceptual_interpretation",
                "confidence",
            ],
        )
        retention = next(
            factor for factor in c02["factors"] if factor["name"] == "retention_gain"
        )
        self.assertEqual(
            (retention["value"], retention["uncertainty"]), (0.5, 1.0)
        )

    def test_service_preview_reduces_a_complete_revised_hypothesis_chain(self):
        evidence = self.service.practice(
            {
                "card_id": "C01",
                "learner_id": "learner:local",
                "stage": "error_or_hesitation",
                "attempt": {
                    "cue_id": "recommendation.lineage",
                    "response_mode": "typed",
                    "response_present": True,
                    "intervention": {"kind": "none", "applied": False},
                    "outcome": "partial",
                },
                "feedback": {
                    "codes": ["feedback.coded"],
                    "form_errors": [],
                    "concept_errors": ["concept.distance_only_rule"],
                },
                "mastery": mastery(),
            },
            "recommendation.surface.lineage-practice",
        )["practice"]
        proposed = self.service.trajectory_hypothesis_propose(
            {
                "card_id": "C01",
                "learner_id": "learner:local",
                "lesson_id": None,
                "concept_domain": "deictic_attention",
                "statement_code": "possible_distance_frame_import",
                "known_language_patterns": [
                    {
                        "language": "English",
                        "pattern_code": "distance_demonstrative_frame",
                        "relation": "possible_interference",
                    }
                ],
                "learner_position": "unreviewed",
                "confidence": 0.95,
                "evidence_ids": [evidence["event_id"]],
                "counterevidence_ids": [],
            },
            "recommendation.surface.lineage-propose",
        )["hypothesis"]
        revised = self.service.trajectory_hypothesis_revise(
            {
                "revision_of": proposed["hypothesis_id"],
                "expected_version": 1,
                "status": "revised",
                "learner_position": "confirmed",
                "confidence": 0.25,
                "known_language_patterns": [
                    {
                        "language": "Korean",
                        "pattern_code": "deictic_attention_frame",
                        "relation": "possible_bridge",
                    }
                ],
            },
            "recommendation.surface.lineage-revise",
        )["hypothesis"]
        later = later_timestamp(revised["recorded_at"])
        projected = self.service.recommendation_preview(
            command(as_of=later, limit=10)
        )
        c01 = next(
            row
            for row in projected["recommendations"]
            if row["candidate_code"] == "C01"
        )
        factors = {factor["name"]: factor for factor in c01["factors"]}
        self.assertEqual(factors["bridge_strength"]["value"], 0.25)
        self.assertFalse(c01["obligations"]["possible_interference_current"])
        self.assertEqual(
            {row["hypothesis_id"] for row in c01["known_language_bridges"]},
            {revised["hypothesis_id"]},
        )


if __name__ == "__main__":
    unittest.main()
