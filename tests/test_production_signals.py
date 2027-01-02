"""Les signaux de production arrivent chez PostHog, et se taisent sans réglages.

Un faux PostHog local reçoit ce que l'application envoie vraiment : les
événements de `/batch/` et les logs OTLP de `/i/v1/logs`.
"""

import asyncio
import gzip
import json
import logging
import logging.config
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
import uvicorn
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from uvicorn.config import LOGGING_CONFIG

from oceens import production_signals, summaries_generator_daemon as daemon
from oceens.main import create_app
from oceens.models import Summary

EMAIL = "camille.martin@epf.fr"
SETTINGS = ("POSTHOG_PROJECT_TOKEN", "POSTHOG_HOST", "POSTHOG_ENVIRONMENT")


class FakePostHog:
    def __init__(self):
        fake = self
        self.events, self.logs, self.authorizations = [], [], []
        self.bodies = []  # tout ce qui est arrivé, décompressé mais non décodé

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                fake.bodies.append(body)
                if self.path == "/i/v1/logs":
                    fake.authorizations.append(self.headers["Authorization"])
                    fake._read_logs(body)
                else:
                    fake.events.extend(json.loads(body).get("batch", []))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _read_logs(self, body):
        for resource_logs in ExportLogsServiceRequest.FromString(body).resource_logs:
            resource = {
                a.key: a.value.string_value for a in resource_logs.resource.attributes
            }
            for scope in resource_logs.scope_logs:
                for record in scope.log_records:
                    self.logs.append((record.body.string_value, resource))

    @property
    def exceptions(self):
        return [e for e in self.events if e["event"] == "$exception"]

    def settings(self):
        return dict(zip(SETTINGS, ("phc_test", self.host, "staging")))


@pytest.fixture
def posthog():
    fake = FakePostHog()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def switched_on(posthog, monkeypatch):
    for name, value in posthog.settings().items():
        monkeypatch.setenv(name, value)
    return posthog


@pytest.fixture(autouse=True)
def restore_logging():
    """Éteint les signaux et rend aux loggers leur état d'avant le test."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    before = {
        n: (lg.level, lg.propagate, lg.handlers[:])
        for n in names
        for lg in [logging.getLogger(n)]
    }
    yield
    production_signals.stop()
    for name, (level, propagate, handlers) in before.items():
        log = logging.getLogger(name)
        log.level, log.propagate, log.handlers[:] = level, propagate, handlers


def call_failing_route(email=None):
    """Sert l'application, connecte `email`, appelle une route qui lève."""
    app = create_app()

    @app.get("/boom")
    def boom():
        raise RuntimeError("panne de test")

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        while not server.started:
            assert thread.is_alive(), "l'application n'a pas démarré"
            time.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]
        browser = requests.Session()
        url = f"http://127.0.0.1:{port}"
        if email:
            login = browser.post(
                f"{url}/dev/login", data={"email": email}, allow_redirects=False
            )
            assert login.status_code == 303
        response = browser.get(f"{url}/boom")
    finally:
        server.should_exit = True
        thread.join()
    return response.status_code, response.text


def test_an_uncaught_exception_arrives_with_the_users_email(switched_on):
    call_failing_route(EMAIL)

    [event] = switched_on.exceptions
    assert event["distinct_id"] == EMAIL
    assert event["properties"]["environment"] == "staging"
    assert event["properties"]["$exception_list"][0]["type"] == "RuntimeError"


def test_no_identity_is_invented_for_a_signed_out_request(switched_on):
    call_failing_route()

    [event] = switched_on.exceptions
    assert "@" not in event["distinct_id"]
    assert event["properties"]["$process_person_profile"] is False


def test_the_answer_is_the_same_with_signals_on_or_off(posthog, monkeypatch):
    off = call_failing_route(EMAIL)
    assert posthog.events == [] and posthog.logs == []

    for name, value in posthog.settings().items():
        monkeypatch.setenv(name, value)
    assert call_failing_route(EMAIL) == off == (500, "Internal Server Error")


@pytest.mark.parametrize("missing", SETTINGS)
def test_partial_settings_refuse_to_start(switched_on, monkeypatch, missing):
    monkeypatch.setenv(missing, " ")

    app = create_app()

    async def start():
        async with app.router.lifespan_context(app):
            pass

    with pytest.raises(ValueError, match=f"{missing} missing"):
        asyncio.run(start())


def test_a_caught_exception_is_reported_in_its_context(switched_on):
    production_signals.start("oceens")
    with production_signals.context(EMAIL):
        production_signals.report_caught_exception(ValueError("attrapée"))
    production_signals.stop()

    [event] = switched_on.exceptions
    assert event["distinct_id"] == EMAIL


def test_without_settings_a_caught_exception_reports_nothing(posthog):
    production_signals.start("oceens")
    with production_signals.context(EMAIL, survey_id=1):
        production_signals.report_caught_exception(ValueError("attrapée"))
    production_signals.stop()

    assert posthog.events == []


def test_each_log_line_arrives_once_under_uvicorns_own_configuration(switched_on):
    logging.config.dictConfig(LOGGING_CONFIG)
    production_signals.start("oceens")
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "a.library"):
        logging.getLogger(name).info("line from %s", name)
    production_signals.stop()

    lines = [line for line, _ in switched_on.logs if line.startswith("line from")]
    assert sorted(lines) == [
        "line from a.library",
        "line from uvicorn",
        "line from uvicorn.error",
    ]
    _, resource = switched_on.logs[0]
    assert resource["service.name"] == "oceens"
    assert resource["deployment.environment"] == "staging"
    assert set(switched_on.authorizations) == {"Bearer phc_test"}


def test_the_token_of_the_llm_url_never_reaches_posthog(switched_on):
    """L'URL du LLM de production porte un jeton, et `requests` la cite.

    Une vraie erreur de connexion : son message contient le chemin de l'URL.
    """
    # Tiré au hasard : PostHog reçoit aussi les lignes de code autour de l'erreur.
    token = uuid.uuid4().hex
    base_url = f"http://127.0.0.1:1/oceens/{token}/v1"
    production_signals.start("oceens")
    try:
        requests.get(f"{base_url}/models", timeout=2)
    except requests.ConnectionError as error:
        assert token in str(error)
        production_signals.report_caught_exception(error)
        logging.getLogger("a.library").exception("LLM injoignable : %s", error)
    logging.getLogger("a.library").info("URL : %s", base_url)
    production_signals.stop()

    assert switched_on.exceptions
    assert any("/oceens/***/v1/models" in line for line, _ in switched_on.logs)
    assert "URL : http://127.0.0.1:1/oceens/***/v1" in [
        line for line, _ in switched_on.logs
    ]
    assert not any(token.encode() in body for body in switched_on.bodies)


def test_logs_still_arrive_after_the_network_drops_an_idle_connection(
    switched_on, monkeypatch
):
    """Un réseau peut oublier une connexion inactive sans prévenir personne.

    Le faux serveur fait de même : il répond une fois, puis se tait sur toute
    connexion gardée ouverte. La ligne suivante y serait perdue.
    """
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_LOGS_TIMEOUT", "2")
    handler = switched_on.server.RequestHandlerClass
    answer = handler.do_POST
    test_over = threading.Event()

    def answer_once_per_connection(self):
        answer(self)
        if not self.close_connection:
            test_over.wait(20)
            self.close_connection = True

    monkeypatch.setattr(handler, "protocol_version", "HTTP/1.1")
    monkeypatch.setattr(handler, "do_POST", answer_once_per_connection)

    def lines():
        return [line for line, _ in switched_on.logs]

    production_signals.start("oceens")
    try:
        for line in ("before the quiet period", "after the quiet period"):
            logging.getLogger("a.library").info(line)
            deadline = time.monotonic() + 5
            while line not in lines() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert line in lines()
    finally:
        test_over.set()


def test_the_daemon_reports_as_itself_with_the_survey(switched_on, monkeypatch):
    row = Summary(summary_id=1, survey_id=42, http_status=0)

    class OneRowSession:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def exec(self, query):
            return self

        def first(self):
            return row

    def report_then_stop(*args):
        production_signals.report_caught_exception(ValueError("attrapée"))
        raise SystemExit

    monkeypatch.setattr(daemon, "Session", OneRowSession)
    monkeypatch.setattr(daemon, "build_cache_session", lambda name: None)
    monkeypatch.setattr(daemon, "process_summary", report_then_stop)

    with pytest.raises(SystemExit):
        daemon.main()
    production_signals.stop()

    [event] = switched_on.exceptions
    assert event["distinct_id"] == "oceens-summaries"
    assert event["properties"]["survey_id"] == 42


def test_the_daemon_sends_its_last_logs_when_stopped_by_the_app(posthog, tmp_path):
    """SIGTERM est ce que l'application envoie au daemon pour l'arrêter."""
    script = (
        "import dotenv; dotenv.load_dotenv = lambda *a, **k: False\n"
        "from oceens.core.database import create_db_and_tables\n"
        "create_db_and_tables()\n"
        "from oceens.summaries_generator_daemon import main\n"
        "main()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            **posthog.settings(),
            "LOCAL_DATABASE_DIR": str(tmp_path),
        },
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for line in process.stderr:
            if "Daemon de synthèses démarré" in line:
                break
        time.sleep(0.3)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == 0
    finally:
        process.kill()
        process.stderr.close()

    lines = {line: resource for line, resource in posthog.logs}
    assert lines["Arrêt du daemon de synthèses."]["service.name"] == "oceens-summaries"
