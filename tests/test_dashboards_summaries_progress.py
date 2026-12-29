"""Les trois dashboards affichent la réponse de `summaries_progress` (#148).

Chaque dashboard reçoit sa session de l'appelant, comme FastAPI le fait : le
test lui passe une base en mémoire et lit la page rendue, sans rien remplacer.
"""

import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, SQLModel, create_engine

from oceens.models import Program, Role, Submission, Summary, Survey, User
from oceens.routers import pages

EMAIL = "camille.martin@example.org"
SURVEY = 1
OTHER_SURVEY = 2
GENERATING = 2

DASHBOARDS = [
    pytest.param(pages.admin_dashboard, "admin", id="admin"),
    pytest.param(
        pages.program_manager_dashboard, "program_manager:INFO", id="program-manager"
    ),
    pytest.param(pages.facilitator_dashboard, "facilitator:INFO", id="facilitator"),
]


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(User(user_id=1, mail=EMAIL))
        session.add(Program(code="INFO", name="Informatique", campus="Montpellier"))
        for survey_id in (SURVEY, OTHER_SURVEY):
            session.add(
                Survey(
                    survey_id=survey_id,
                    program="INFO",
                    semester="S1",
                    school_year="2026-2027",
                    status=GENERATING,
                )
            )
            session.add(Submission(survey_id=survey_id))
        session.commit()
        yield session


def add_summaries(session, survey_id, http_status, count):
    # Comme le daemon : seule une synthèse réussie a un texte.
    text = "<p>Synthèse</p>" if http_status == 200 else None
    for _ in range(count):
        session.add(
            Summary(survey_id=survey_id, http_status=http_status, summary_text=text)
        )
    session.commit()


def page(dashboard, role, session):
    session.add(Role(user_id=1, role=role))
    session.commit()
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=".", check_dir=False), name="static")
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"",
            "headers": [(b"host", b"testserver")],
            "app": app,
            "router": app.router,
            "session": {"user": {"email": EMAIL, "name": "Camille Martin"}},
        }
    )
    response = asyncio.run(dashboard(request, session))
    assert response.status_code == 200
    return response.body.decode()


@pytest.mark.parametrize(("dashboard", "role"), DASHBOARDS)
def test_a_survey_in_progress_shows_the_time_left_of_the_whole_queue(
    session, dashboard, role
):
    add_summaries(session, SURVEY, http_status=200, count=12)
    add_summaries(session, SURVEY, http_status=0, count=33)
    add_summaries(session, OTHER_SURVEY, http_status=0, count=45)

    html = page(dashboard, role, session)

    # (33 + 45) × 20 s = 26 min
    assert (
        "Génération des résumés en cours : 12/45 (0 erreur(s)), encore environ 26 min"
        in html
    )


@pytest.mark.parametrize(("dashboard", "role"), DASHBOARDS)
def test_a_finished_survey_shows_its_counts_and_no_time_left(session, dashboard, role):
    add_summaries(session, SURVEY, http_status=200, count=2)
    add_summaries(session, SURVEY, http_status=504, count=1)

    html = page(dashboard, role, session)

    assert 'Génération des résumés terminée : 2/3 (1 erreur(s))"' in html
    assert "encore environ" not in html
