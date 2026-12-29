"""Progression d'un sondage dans la file des synthèses (#148).

La file est la table `summaries` : `http_status` 0 = en attente, 200 = fait,
autre = échec. Le module répond seul à « où en est ce sondage ? ».
"""

import pytest
from sqlmodel import Session, SQLModel, create_engine

from oceens.models import Summary
from oceens.summaries_progress import Progress, progress, progress_by_survey

# Hypothèses A et B, et exigence D, du Design Document (EPF-MDE/OceENS#110).
# Écrites ici, et non importées du module : le test doit échouer si le module
# change de chiffre.
JOBS_PER_SURVEY = 45
TYPICAL_JOB_SECONDS = 20
REQUIREMENT_SECONDS = 90 * 60


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def add_summaries(session, survey_id, http_status, count):
    for _ in range(count):
        session.add(Summary(survey_id=survey_id, http_status=http_status))
    session.commit()


def test_estimate_counts_every_pending_job_of_every_survey(session):
    add_summaries(session, survey_id=1, http_status=200, count=1)
    add_summaries(session, survey_id=1, http_status=0, count=2)
    add_summaries(session, survey_id=2, http_status=0, count=3)

    result = progress(session, survey_id=1)

    assert (result.done, result.total, result.errors) == (1, 3, 0)
    # 5 jobs en attente dans toute la file (2 + 3), à 20 s chacun.
    assert result.estimated_seconds_left == 100


def test_a_survey_alone_in_the_queue_is_announced_within_the_requirement(session):
    add_summaries(session, survey_id=1, http_status=0, count=JOBS_PER_SURVEY)

    result = progress(session, survey_id=1)

    assert result.estimated_seconds_left == JOBS_PER_SURVEY * TYPICAL_JOB_SECONDS
    assert result.estimated_seconds_left <= REQUIREMENT_SECONDS
    assert result.time_left_text == "environ 15 min"


def test_a_campaign_evening_is_announced_beyond_the_requirement(session):
    # Hypothèse C : 10 programmes cliquent le même soir. L'exigence D n'est plus
    # tenue ; la promesse est alors d'annoncer l'attente.
    for survey_id in range(1, 11):
        add_summaries(session, survey_id, http_status=0, count=JOBS_PER_SURVEY)

    result = progress(session, survey_id=10)

    assert result.estimated_seconds_left > REQUIREMENT_SECONDS
    assert result.time_left_text == "environ 2 h 30"


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0, ""),
        (20, "environ 1 min"),
        (61, "environ 2 min"),
        (3600, "environ 1 h"),
        (3900, "environ 1 h 05"),
    ],
)
def test_time_left_is_written_in_french_rounded_up_to_the_minute(seconds, text):
    assert Progress(0, 1, 0, seconds).time_left_text == text


def test_a_survey_with_a_pending_job_is_not_finished(session):
    add_summaries(session, survey_id=1, http_status=200, count=1)
    add_summaries(session, survey_id=1, http_status=0, count=1)

    assert not progress(session, survey_id=1).finished


def test_a_survey_with_nothing_pending_is_finished_whatever_the_others_wait(session):
    add_summaries(session, survey_id=1, http_status=200, count=2)
    add_summaries(session, survey_id=1, http_status=504, count=1)
    add_summaries(session, survey_id=2, http_status=0, count=3)

    result = progress(session, survey_id=1)

    assert (result.done, result.total, result.errors) == (2, 3, 1)
    assert result.finished
    assert result.estimated_seconds_left == 0


def test_a_survey_without_summaries_is_not_finished(session):
    result = progress(session, survey_id=1)

    assert result == Progress(0, 0, 0, 0)
    assert not result.finished


def test_every_survey_of_the_queue_is_answered_at_once(session):
    add_summaries(session, survey_id=1, http_status=0, count=2)
    add_summaries(session, survey_id=2, http_status=200, count=1)

    assert progress_by_survey(session) == {
        1: progress(session, survey_id=1),
        2: progress(session, survey_id=2),
    }
