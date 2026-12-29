"""Offline HTTP regression for the R52 text-interface manager.

All credentials and provider responses in this module are test-only. urllib's
opener is replaced before any network-capable route is called.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import copy
import io
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from backend import domains, provider, text_interfaces
from backend.asgi import create_app
from backend.engine import Engine
from backend.provider import NoRedirect
from backend.server import build_engine
from backend.worker import Worker


class FakeResponse:
    def __init__(self, payload=b"", content_type="application/json", lines=None):
        self.payload = payload
        self.headers = {"Content-Type": content_type}
        self.lines = lines

    def read(self, _limit=-1):
        return self.payload

    def __iter__(self):
        if self.lines is not None:
            for line in self.lines:
                yield line
            return
        raise AssertionError("Unexpected streaming read")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeOpener:
    def __init__(self, handler):
        self.handler = handler

    def open(self, request, timeout=None):
        return self.handler(request, timeout)


class TextInterfaceManagerHTTPTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / "tests" / "work"
        work.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="text_interfaces_", dir=work)
        self.engine, self.service = build_engine(Path(self.tmp.name), "managed")
        self.client = TestClient(create_app(self.engine, ROOT / "web", 0, self.service), base_url="http://127.0.0.1:0", follow_redirects=False)
        self._protect = domains._windows_protect
        self._unprotect = domains._windows_unprotect
        domains._windows_protect = lambda value: b"FAKE_PROTECTED:" + value
        domains._windows_unprotect = lambda value: value.removeprefix(b"FAKE_PROTECTED:")
        self.transport_calls = []
        self._network_blocker = FakeOpener(self._forbid_unmocked_transport)
        self._text_opener_patch = patch.object(text_interfaces.urllib.request, "build_opener", return_value=self._network_blocker)
        self._provider_opener_patch = patch.object(provider.urllib.request, "build_opener", return_value=self._network_blocker)
        self._text_opener_patch.start()
        self._provider_opener_patch.start()

    def tearDown(self):
        self.client.close()
        self._provider_opener_patch.stop()
        self._text_opener_patch.stop()
        domains._windows_protect = self._protect
        domains._windows_unprotect = self._unprotect
        self.tmp.cleanup()

    def get(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def post(self, path, body):
        response = self.client.post(path, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def create_interface(self, name="Fake A", endpoint="https://provider-a.invalid/v1", model="fake-model-a"):
        listing = self.get("/api/workbench/text-interfaces")
        saved = self.post("/api/workbench/text-interfaces", {
            "expected_revision": listing["revision"],
            "profile": {
                "name": name,
                "base_url": endpoint,
                "model": model,
                "api_key": "DUMMY-ONLY-KEY-" + name,
                "max_concurrency": 4,
                "capacity": {"context_tokens": 64000, "input_tokens": 48000, "output_tokens": 8000},
            },
        })
        return saved

    def install_opener(self, handler):
        fake = FakeOpener(handler)
        return patch.object(text_interfaces.urllib.request, "build_opener", return_value=fake), patch.object(provider.urllib.request, "build_opener", return_value=fake)

    def _forbid_unmocked_transport(self, request, _timeout):
        self.transport_calls.append((request.get_method(), request.full_url))
        raise AssertionError("Unmocked provider transport is forbidden in offline tests")

    def test_management_is_lazy_masked_and_reports_bounded_storyboard_capacity(self):
        initial = self.get("/api/workbench/text-interfaces")
        self.assertEqual(initial["execution"]["mode"], "real")
        self.assertEqual(initial["execution"]["effective_mode"], "unknown", "managed web without an owner cannot confirm the effective mode")
        self.assertEqual(self.transport_calls, [])

        saved = self.create_interface()
        self.assertEqual(saved["execution"]["mode"], "real", "saving a profile must not switch execution mode")
        self.assertEqual(saved["execution"]["actual_parallelism"], 4)
        self.assertEqual(saved["execution"]["max_concurrency"], 4)
        self.assertNotIn("DUMMY-ONLY-KEY", json.dumps(saved))
        self.assertNotIn("credential_ref", json.dumps(saved))
        self.assertTrue(saved["items"][0]["api_key_configured"])
        self.assertEqual(saved["items"][0]["api_key_masked"], "••••••••")
        self.assertEqual(saved["items"][0]["capacity_source"]["context_tokens"]["source"], "manual")
        self.assertEqual(self.transport_calls, [], "GET/save must not send provider requests")

        mode = self.post("/api/workbench/text-interfaces/execution", {"expected_revision": saved["revision"], "mode": "real"})
        self.assertEqual(mode["execution"]["mode"], "real")
        self.assertEqual(mode["execution"]["effective_mode"], "unknown", "managed web without a live owner must not claim real execution")
        self.assertFalse(mode["execution"]["mode_confirmed"])
        self.assertEqual(mode["execution"]["actual_parallelism"], 4)
        self.assertIn("目录和场次按依赖顺序执行", mode["execution"]["message"])
        self.assertEqual(self.transport_calls, [])

    def test_changing_concurrency_preserves_frozen_provider_identity(self):
        saved=self.create_interface();pid=saved['active_id']
        before=self.service.text_interfaces.active_profile()
        response=self.client.patch('/api/workbench/text-interfaces/'+pid,json={
            'expected_revision':saved['revision'],'profile':{'max_concurrency':2}})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['execution']['max_concurrency'],2)
        self.assertEqual(before,self.service.text_interfaces.active_profile())
        self.assertEqual(self.transport_calls,[])

    def test_legacy_settings_patch_delegates_to_registry_without_switching_or_dispatch(self):
        before = self.get("/api/workbench/settings")
        saved = self.client.patch("/api/workbench/settings", json={
            "expected_revision": before["revision"],
            "profile": {
                "name": "Legacy UI adapter",
                "base_url": "https://legacy-adapter.invalid/v1",
                "model": "legacy-model",
                "api_key": "DUMMY-ONLY-LEGACY-KEY",
            },
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertNotIn("DUMMY-ONLY-LEGACY-KEY", saved.text)
        listing = self.get("/api/workbench/text-interfaces")
        self.assertEqual(listing["execution"]["mode"], "real")
        self.assertEqual(listing["execution"]["active_id"], listing["active_id"])
        item = next(row for row in listing["items"] if row["id"] == listing["active_id"])
        self.assertEqual(item["name"], "Legacy UI adapter")
        self.assertTrue(item["api_key_configured"])
        self.assertNotIn("DUMMY-ONLY-LEGACY-KEY", json.dumps(listing))
        self.assertEqual(self.transport_calls, [])

    def test_models_route_uses_only_upstream_get_and_never_chat(self):
        saved = self.create_interface()
        profile_id = saved["active_id"]
        seen = []

        def handler(request, _timeout):
            seen.append((request.get_method(), request.full_url, request.headers.get("Authorization")))
            body = {"data": [{"id": "fake-model-a", "context_tokens": 64000, "input_tokens": 48000, "output_tokens": 8000}]}
            return FakeResponse(json.dumps(body).encode())

        patches = self.install_opener(handler)
        with patches[0], patches[1]:
            result = self.post(f"/api/workbench/text-interfaces/{profile_id}/models", {"expected_revision": saved["revision"]})

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], "GET")
        self.assertEqual(seen[0][1], "https://provider-a.invalid/v1/models")
        self.assertEqual(seen[0][2], "Bearer DUMMY-ONLY-KEY-Fake A")
        self.assertFalse(any("chat/completions" in row[1] for row in seen))
        self.assertEqual(result["items"][0]["id"], "fake-model-a")
        self.assertEqual(result["capacity"]["context_tokens"], 64000)
        self.assertNotIn("DUMMY-ONLY-KEY", json.dumps(result))

    def test_manual_probe_deduplicates_and_stream_failure_is_unknown_without_retry(self):
        saved = self.create_interface()
        profile_id = saved["active_id"]
        calls = []

        def handler(request, _timeout):
            calls.append((request.get_method(), request.full_url))
            if len(calls) == 1:
                payload = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"total_tokens": 3}}
                return FakeResponse(json.dumps(payload).encode(), "application/json")
            if len(calls) == 3:
                return FakeResponse(content_type="text/event-stream", lines=[
                    b'data: {"error":{"message":"fake upstream error"}}\n',
                ])
            return FakeResponse(content_type="text/event-stream", lines=[
                b'data: {"choices":[{"delta":{"content":"{\\"ok\\":true}"}}]}\n',
                b'data: {"usage":{"total_tokens":7},"choices":[]}\n',
                # EOF without [DONE] or finish_reason=stop models an interrupted upstream stream.
            ])

        patches = self.install_opener(handler)
        with patches[0], patches[1]:
            first = self.post(f"/api/workbench/text-interfaces/{profile_id}/test", {
                "confirm_paid": True, "expected_revision": saved["revision"], "request_id": "offline-probe-1", "test_mode": "basic_text",
            })
            replay = self.post(f"/api/workbench/text-interfaces/{profile_id}/test", {
                "confirm_paid": True, "expected_revision": -1, "request_id": "offline-probe-1", "test_mode": "basic_text",
            })
            failed = self.post(f"/api/workbench/text-interfaces/{profile_id}/test", {
                "confirm_paid": True, "expected_revision": replay["revision"], "request_id": "offline-probe-stream-1", "test_mode": "schema_stream",
            })
            uncertain_replay = self.post(f"/api/workbench/text-interfaces/{profile_id}/test", {
                "confirm_paid": True, "expected_revision": -1, "request_id": "offline-probe-stream-1", "test_mode": "schema_stream",
            })
            conflict = self.client.post(f"/api/workbench/text-interfaces/{profile_id}/test", json={
                "confirm_paid": True, "expected_revision": uncertain_replay["revision"], "request_id": "offline-probe-stream-1", "test_mode": "basic_text",
            })
            errored = self.post(f"/api/workbench/text-interfaces/{profile_id}/test", {
                "confirm_paid": True, "expected_revision": uncertain_replay["revision"], "request_id": "offline-probe-error-1", "test_mode": "schema_stream",
            })

        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["error"]["code"], "REQUEST_ID_CONFLICT")
        self.assertEqual(len(calls), 3, "duplicate request ids must not send a second probe")
        self.assertEqual(first["result"]["status"], "PASSED")
        self.assertFalse(first["result"]["production_acceptance"])
        self.assertEqual(first["result"]["physical_dispatch_count"], 1)
        self.assertEqual(replay["result"], first["result"])
        self.assertEqual(failed["result"]["status"], "UNKNOWN")
        self.assertEqual(failed["result"]["checks"]["streaming"], "UNKNOWN")
        self.assertEqual(uncertain_replay["result"]["status"], "UNKNOWN")
        self.assertEqual(uncertain_replay["result"]["physical_dispatch_count"], 1)
        self.assertEqual(errored["result"]["status"], "FAILED")
        self.assertEqual(errored["result"]["checks"]["connection"], "PASSED")
        self.assertEqual(errored["result"]["checks"]["streaming"], "FAILED")
        self.assertEqual(errored["result"]["physical_dispatch_count"], 1)
        self.assertNotIn("DUMMY-ONLY-KEY", json.dumps([first, replay, failed, uncertain_replay, errored]))

    def test_mode_switch_busy_and_frozen_job_target_survives_activation(self):
        first = self.create_interface("Fake A", "https://provider-a.invalid/v1", "fake-model-a")
        first_id = first["active_id"]
        second = self.create_interface("Fake B", "https://provider-b.invalid/v1", "fake-model-b")
        second_id = second["active_id"]
        mode = self.post("/api/workbench/text-interfaces/execution", {"expected_revision": second["revision"], "mode": "real"})
        project = self.post("/api/flow/projects", {"name": "FAKE_ONLY manager freeze", "dialogue_language": "en", "source_text": "第1集\n1-1 客厅 日 内\n▲人物入场。\n安娜：我来了。\n安娜：I am here.\n"})
        queued = self.post(f"/api/flow/projects/{project['id']}/jobs", {
            "expected_version": project["version"], "kind": "arrange", "request_id": "freeze-target-once",
        })
        frozen = queued["job"]["provider_identity"]
        self.assertEqual(frozen["profile_id"], first_id, "first complete profile stays selected until explicitly changed")

        busy = self.client.post("/api/workbench/text-interfaces/execution", json={"expected_revision": mode["revision"], "mode": "real"})
        self.assertEqual(busy.status_code, 409, busy.text)
        self.assertEqual(busy.json()["error"]["code"], "TEXT_QUEUE_BUSY")
        activated = self.post(f"/api/workbench/text-interfaces/{second_id}/activate", {"expected_revision": mode["revision"]})
        self.assertEqual(activated["active_id"], second_id)
        self.assertEqual(queued["job"]["provider_identity"]["profile_id"], first_id)

        seen = []

        def handler(request, _timeout):
            seen.append(request.full_url)
            payload = {"choices": [{"message": {"content": json.dumps({"production_text": "FAKE_ONLY\n原文", "analysis_materials": "", "non_story_only": False}, ensure_ascii=False)}, "finish_reason": "stop"}], "usage": {"total_tokens": 5}}
            return FakeResponse(json.dumps(payload).encode(), "application/json")

        patches = self.install_opener(handler)
        with patches[0], patches[1], Worker(self.engine) as worker:
            self.assertTrue(worker.run_once())

        self.assertEqual(seen, ["https://provider-a.invalid/v1/chat/completions"], "queued job must use its frozen profile even after activation changes")
        job = self.get(f"/api/workbench/jobs/{queued['job']['id']}")["job"]
        self.assertEqual(job["provider_identity"]["profile_id"], first_id)
        self.assertEqual(job["physical_dispatch_count"], 1)

    def test_effective_mode_requires_live_worker_with_matching_runtime_policy(self):
        saved = self.create_interface()
        mode = self.post("/api/workbench/text-interfaces/execution", {"expected_revision": saved["revision"], "mode": "real"})
        self.assertEqual(mode["execution"]["effective_mode"], "unknown")

        # A separately constructed fixture worker shares only this temporary R52
        # data directory. Its policy must not make the managed web appear real.
        fixture_engine, _fixture_domains = build_engine(Path(self.tmp.name), "fixture")
        with Worker(fixture_engine):
            mismatched = self.get("/api/workbench/text-interfaces")["execution"]
            self.assertEqual(mismatched["runtime_policy"], "managed")
            self.assertEqual(mismatched["worker_runtime_policy"], "fixture")
            self.assertFalse(mismatched["mode_confirmed"])
            self.assertEqual(mismatched["effective_mode"], "unknown")

        with Worker(self.engine):
            matched = self.get("/api/workbench/text-interfaces")["execution"]
            self.assertEqual(matched["worker_runtime_policy"], "managed")
            self.assertTrue(matched["mode_confirmed"])
            self.assertEqual(matched["effective_mode"], "real")

    def test_configuration_edit_does_not_redirect_a_frozen_job(self):
        saved = self.create_interface("Frozen profile", "https://provider-before.invalid/v1", "model-before")
        profile_id = saved["active_id"]
        mode = self.post("/api/workbench/text-interfaces/execution", {"expected_revision": saved["revision"], "mode": "real"})
        project = self.post("/api/flow/projects", {"name": "FAKE_ONLY frozen config", "dialogue_language": "en", "source_text": "第1集\n1-1 室内 日 内\n▲人物出现。\n安娜：到家了。\n安娜：I am home.\n"})
        queued = self.post(f"/api/flow/projects/{project['id']}/jobs", {
            "expected_version": project["version"], "kind": "arrange", "request_id": "freeze-config-once",
        })
        frozen = queued["job"]["provider_identity"]
        self.assertEqual(frozen["profile_id"], profile_id)

        revised = self.client.patch(f"/api/workbench/text-interfaces/{profile_id}", json={
            "expected_revision": mode["revision"],
            "profile": {"name": "Frozen profile edited", "base_url": "https://provider-after.invalid/v1", "model": "model-after", "api_key": "DUMMY-ONLY-ROTATED-KEY"},
        })
        self.assertEqual(revised.status_code, 200, revised.text)
        self.assertNotIn("DUMMY-ONLY-ROTATED-KEY", revised.text)

        seen = []

        def handler(request, _timeout):
            seen.append(request.full_url)
            raise AssertionError("A changed profile must be rejected before transport opens")

        patches = self.install_opener(handler)
        with patches[0], patches[1], Worker(self.engine) as worker:
            self.assertTrue(worker.run_once())

        self.assertEqual(seen, [], "configuration mismatch must not send to either the old or new URL")
        job = self.get(f"/api/workbench/jobs/{queued['job']['id']}")["job"]
        self.assertEqual(job["provider_identity"]["profile_id"], profile_id)
        self.assertEqual(job["status"], "NEEDS_USER_ACTION")
        self.assertEqual(job["physical_dispatch_count"], 0)

    def test_models_preview_reads_unsaved_draft_without_model_or_persisting_it(self):
        before_revision = self.engine.store.state["workbench"]["revision"]
        before_registry = copy.deepcopy(self.engine.store.state["workbench"]["text_interfaces"])
        credential_files_before = list(self.service.credentials_dir.glob("*.dpapi"))
        seen = []

        def handler(request, _timeout):
            seen.append((request.get_method(), request.full_url, request.headers.get("Authorization")))
            return FakeResponse(json.dumps({"data": [{"id": "draft-discovered-model", "context_length": 32000}]}).encode())

        patches = self.install_opener(handler)
        with patches[0], patches[1]:
            response = self.post("/api/workbench/text-interfaces/models-preview", {
                "base_url": "https://draft-provider.invalid/v1", "api_key": "DUMMY-ONLY-DRAFT-KEY",
            })

        self.assertEqual(seen, [(
            "GET", "https://draft-provider.invalid/v1/models", "Bearer DUMMY-ONLY-DRAFT-KEY",
        )])
        self.assertEqual(response["items"], [{"id": "draft-discovered-model", "capacity": {"context_tokens": 32000}}])
        self.assertNotIn("DUMMY-ONLY-DRAFT-KEY", json.dumps(response))
        self.assertEqual(self.engine.store.state["workbench"]["revision"], before_revision)
        self.assertEqual(self.engine.store.state["workbench"]["text_interfaces"], before_registry)
        self.assertEqual(list(self.service.credentials_dir.glob("*.dpapi")), credential_files_before)

    def test_models_preview_uses_saved_key_with_blank_model_but_real_mode_still_requires_model(self):
        listing = self.get("/api/workbench/text-interfaces")
        saved = self.post("/api/workbench/text-interfaces", {
            "expected_revision": listing["revision"],
            "profile": {
                "name": "Saved draft without model", "base_url": "https://saved-draft.invalid/v1",
                "model": "", "api_key": "DUMMY-ONLY-SAVED-KEY",
            },
        })
        profile_id = saved["active_id"]
        revision_before_preview = saved["revision"]
        seen = []

        def handler(request, _timeout):
            seen.append((request.get_method(), request.full_url, request.headers.get("Authorization")))
            return FakeResponse(json.dumps({"data": [{"id": "available-model"}]}).encode())

        patches = self.install_opener(handler)
        with patches[0], patches[1]:
            discovered = self.post("/api/workbench/text-interfaces/models-preview", {
                "profile_id": profile_id, "base_url": "https://saved-draft.invalid/v1",
            })

        self.assertEqual(seen, [(
            "GET", "https://saved-draft.invalid/v1/models", "Bearer DUMMY-ONLY-SAVED-KEY",
        )])
        self.assertEqual(discovered["items"], [{"id": "available-model"}])
        self.assertNotIn("DUMMY-ONLY-SAVED-KEY", json.dumps(discovered))
        self.assertEqual(self.engine.store.state["workbench"]["revision"], revision_before_preview)
        self.assertEqual(self.engine.store.state["workbench"]["text_interfaces"]["items"][profile_id]["model"], "")

        refused = self.client.post("/api/workbench/text-interfaces/execution", json={
            "expected_revision": revision_before_preview, "mode": "real",
        })
        self.assertEqual(refused.status_code, 422, refused.text)
        self.assertEqual(refused.json()["error"]["code"], "TEXT_INTERFACE_UNCONFIGURED")
        current = self.get("/api/workbench/text-interfaces")
        self.assertEqual(current["execution"]["mode"], "real")
        self.assertEqual(current["revision"], revision_before_preview)

    def test_models_preview_requires_https_and_rejects_redirect_without_following(self):
        invalid = self.client.post("/api/workbench/text-interfaces/models-preview", json={
            "base_url": "http://remote-provider.invalid/v1", "api_key": "DUMMY-ONLY-KEY",
        })
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["error"]["code"], "INVALID_TEXT_INTERFACE")
        self.assertEqual(self.transport_calls, [])

        seen = []

        def redirect(request, _timeout):
            seen.append((request.get_method(), request.full_url))
            raise urllib.error.HTTPError(request.full_url, 302, "fake redirect", {}, io.BytesIO(b"DUMMY-ONLY-KEY"))

        fake = FakeOpener(redirect)
        with patch.object(text_interfaces.urllib.request, "build_opener", return_value=fake) as builder:
            response = self.client.post("/api/workbench/text-interfaces/models-preview", json={
                "base_url": "https://redirect.invalid/v1", "api_key": "DUMMY-ONLY-KEY",
            })

        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(response.json()["error"]["code"], "TEXT_MODELS_REDIRECT_REJECTED")
        self.assertNotIn("DUMMY-ONLY-KEY", response.text)
        self.assertEqual(seen, [("GET", "https://redirect.invalid/v1/models")])
        self.assertTrue(any(isinstance(arg, NoRedirect) for arg in builder.call_args.args))

    def test_models_preview_http_auth_not_found_and_rate_limit_errors_are_clear_and_single_attempt(self):
        expected = {
            401: (401, "TEXT_MODELS_UNAUTHORIZED"),
            404: (404, "TEXT_MODELS_NOT_FOUND"),
            429: (429, "TEXT_MODELS_RATE_LIMITED"),
        }
        for code, (status, error_code) in expected.items():
            with self.subTest(status=code):
                seen = []

                def handler(request, _timeout):
                    seen.append((request.get_method(), request.full_url))
                    raise urllib.error.HTTPError(request.full_url, code, "fake upstream", {}, io.BytesIO(b"DUMMY-ONLY-HTTP-ERROR"))

                fake = FakeOpener(handler)
                with patch.object(text_interfaces.urllib.request, "build_opener", return_value=fake):
                    response = self.client.post("/api/workbench/text-interfaces/models-preview", json={
                        "base_url": "https://errors.invalid/v1", "api_key": "DUMMY-ONLY-ERROR-KEY",
                    })
                self.assertEqual(response.status_code, status, response.text)
                self.assertEqual(response.json()["error"]["code"], error_code)
                self.assertNotIn("DUMMY-ONLY-ERROR-KEY", response.text)
                self.assertEqual(seen, [("GET", "https://errors.invalid/v1/models")], "preview failures must not retry or call chat")

    def test_models_cloudflare_403_is_distinguished_without_leaking_secrets(self):
        body=json.dumps({'cloudflare_error':True,'error_code':1010,'ray_id':'a55ab09f3b71128f','detail':'DUMMY-SECRET'}).encode()
        def handler(request,_timeout):
            self.assertEqual(request.full_url,'https://example.invalid/v1/models')
            raise urllib.error.HTTPError(request.full_url,403,'blocked',{},io.BytesIO(body))
        with patch.object(text_interfaces.urllib.request,'build_opener',return_value=FakeOpener(handler)):
            response=self.client.post('/api/workbench/text-interfaces/models-preview',json={'base_url':'https://example.invalid/v1','api_key':'DUMMY-SECRET'})
        self.assertEqual(response.status_code,403)
        self.assertEqual(response.json()['error']['code'],'TEXT_MODELS_SECURITY_BLOCKED')
        self.assertIn('a55ab09f3b71128f',response.text)
        self.assertNotIn('DUMMY-SECRET',response.text)

    def test_saved_key_is_not_decrypted_or_forwarded_when_preview_address_changes(self):
        saved = self.create_interface("Address-bound", "https://address-bound.invalid/v1/", "")
        profile_id = saved["active_id"]
        before_revision = saved["revision"]

        with patch.object(domains, "_windows_unprotect", side_effect=AssertionError("old key must not be decrypted for a different address")):
            mismatch = self.client.post("/api/workbench/text-interfaces/models-preview", json={
                "profile_id": profile_id,
                "base_url": "https://attacker-controlled.invalid/v1",
            })
        self.assertEqual(mismatch.status_code, 422, mismatch.text)
        self.assertEqual(mismatch.json()["error"]["code"], "TEXT_MODELS_KEY_ADDRESS_MISMATCH")
        self.assertIn("不会转发", mismatch.json()["error"]["message"])
        self.assertNotIn("DUMMY-ONLY-KEY", mismatch.text)
        self.assertEqual(self.transport_calls, [], "reject before even constructing an upstream request")
        self.assertEqual(self.engine.store.state["workbench"]["revision"], before_revision)

        unprotected = []
        def counted_unprotect(value):
            unprotected.append(True)
            return value.removeprefix(b"FAKE_PROTECTED:")

        seen = []

        def handler(request, _timeout):
            seen.append((request.get_method(), request.full_url, request.headers.get("Authorization")))
            return FakeResponse(json.dumps({"data": [{"id": "same-origin-model"}]}).encode())

        patches = self.install_opener(handler)
        with patch.object(domains, "_windows_unprotect", side_effect=counted_unprotect), patches[0], patches[1]:
            equivalent = self.post("/api/workbench/text-interfaces/models-preview", {
                "profile_id": profile_id,
                "base_url": "https://address-bound.invalid/v1/chat/completions/",
            })

        self.assertEqual(len(unprotected), 1, "same normalized address may use its saved credential")
        self.assertEqual(seen, [(
            "GET", "https://address-bound.invalid/v1/models", "Bearer DUMMY-ONLY-KEY-Address-bound",
        )])
        self.assertEqual(equivalent["items"], [{"id": "same-origin-model"}])
        self.assertNotIn("DUMMY-ONLY-KEY", json.dumps(equivalent))
        self.assertEqual(self.engine.store.state["workbench"]["revision"], before_revision)


if __name__ == "__main__":
    unittest.main(verbosity=2)
