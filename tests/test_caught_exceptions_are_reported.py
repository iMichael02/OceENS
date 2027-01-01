"""Une exception attrapée est signalée, et la réponse reste la même.

Un cas par forme de réponse : JSON, redirection, valeur de repli, ligne de
synthèse en échec. `reported` remplace l'envoi à PostHog, testé dans
`test_production_signals.py`.
"""

import pytest
from requests.exceptions import ConnectionError as ProviderUnreachable
from sqlmodel import Session, SQLModel, create_engine
from starlette.requests import Request

from oceens import production_signals, summaries_generator_daemon as daemon
from oceens.core import settings_store
from oceens.models import LLMProvider, Prompt, Role, Summary, Survey, User
from oceens.routers import prompts, summaries
from oceens.routers.llm import providers
from oceens.services import helpers

EMAIL = "camille.martin@example.org"


@pytest.fixture
def reported(monkeypatch):
    exceptions = []
    monkeypatch.setattr(
        production_signals, "report_caught_exception", exceptions.append
    )
    return exceptions


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(User(user_id=1, mail=EMAIL))
        session.add(Role(user_id=1, role="admin"))
        session.add(
            LLMProvider(
                provider_id=1,
                name="Ollama EPF",
                api_type="openai",
                base_url="http://provider.invalid/v1",
                api_key_env="TEST_API_KEY",
                default_model="m",
            )
        )
        session.add(Prompt(prompt_id=1, prompt_text="{ANSWERS}"))
        session.add(Survey(survey_id=1, program="INFO", status=2))
        session.add(Summary(summary_id=1, survey_id=1, prompt_id=1, http_status=0))
        session.commit()
        yield session


@pytest.fixture
def request_():
    user = {"name": "Camille", "email": EMAIL}
    return Request({"type": "http", "headers": [], "session": {"user": user}})


@pytest.fixture
def broken_commit(session, monkeypatch):
    failure = RuntimeError("base verrouillée")

    def commit():
        raise failure

    monkeypatch.setattr(session, "commit", commit)
    return failure


def test_a_json_error(session, request_, broken_commit, reported):
    response = summaries.destroy_summaries(request_, 1, session)

    assert response.status_code == 500
    assert reported == [broken_commit]


def test_a_redirect_with_an_error(session, request_, broken_commit, reported):
    response = prompts.create_prompt(
        request_, session, description="d", model=None, prompt_text="p", provider_id=""
    )

    assert response.status_code == 303 and "error=" in response.headers["location"]
    assert reported == [broken_commit]


def test_a_survey_deletion_that_fails(session, broken_commit, reported):
    helpers.delete_survey_with_relations(session, 1)

    assert reported == [broken_commit]


def test_a_fallback_value(session, reported):
    settings_store.set_setting(session, settings_store.USD_TO_EUR_KEY, "abc")

    assert (
        settings_store.get_usd_to_eur(session) == settings_store.DEFAULT_USD_TO_EUR
    )
    assert [type(e) for e in reported] == [ValueError]


def test_a_provider_that_does_not_answer(session, request_, reported, monkeypatch):
    failure = ProviderUnreachable("injoignable")

    def unreachable(*args, **kwargs):
        raise failure

    monkeypatch.setattr(providers, "list_models", unreachable)
    response = providers.test_provider(request_, 1, session)

    assert b'"ok":false' in response.body
    assert reported == [failure]


def test_a_summary_the_daemon_cannot_generate(session, reported, monkeypatch):
    failure = ProviderUnreachable("injoignable")

    def unreachable(*args, **kwargs):
        raise failure

    monkeypatch.setattr(daemon, "check_model", unreachable)
    row = session.get(Summary, 1)
    daemon.process_summary(session, row, None, None, {})

    assert row.http_status == daemon.STATUS_CONFIG_ERROR
    assert reported == [failure]
