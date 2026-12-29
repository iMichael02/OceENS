import math
from collections import defaultdict
from dataclasses import dataclass

from sqlmodel import Session, func, select

from oceens.models import Summary

# `http_status` porte l'état de file et le résultat : 0 attend, 200 est fait,
# toute autre valeur est un échec (voir `oceens.models.Summary`).
_PENDING = 0
_DONE = 200

# Durée typique d'une synthèse : 20 s, mesurée sur `metadata_text` le
# 25 septembre 2026 (hypothèse B du Design Document, EPF-MDE/OceENS#110).
TYPICAL_JOB_SECONDS = 20


@dataclass(frozen=True)
class Progress:
    done: int
    total: int
    errors: int
    estimated_seconds_left: int

    @property
    def finished(self) -> bool:
        """Vrai si des synthèses ont été demandées et qu'aucune n'attend."""
        return self.total > 0 and self.done + self.errors == self.total

    @property
    def time_left_text(self) -> str:
        """Le temps restant tel qu'on l'affiche, vide s'il n'en reste pas.

        Arrondi à la minute supérieure : mieux vaut annoncer un peu trop.
        """
        if self.estimated_seconds_left == 0:
            return ""
        hours, minutes = divmod(math.ceil(self.estimated_seconds_left / 60), 60)
        if hours == 0:
            return f"environ {minutes} min"
        if minutes == 0:
            return f"environ {hours} h"
        return f"environ {hours} h {minutes:02d}"


def progress_by_survey(session: Session) -> dict[int, Progress]:
    """Où en est chaque sondage qui a des synthèses, en une seule requête.

    L'estimation compte toutes les synthèses en attente de la file, de tous les
    sondages : un seul daemon les traite l'une après l'autre. Elle vaut 0 quand
    le sondage n'a plus rien en attente.
    """
    rows = session.exec(
        select(Summary.survey_id, Summary.http_status, func.count()).group_by(
            Summary.survey_id, Summary.http_status
        )
    ).all()

    counts_by_survey = defaultdict(dict)
    for survey_id, http_status, count in rows:
        counts_by_survey[survey_id][http_status] = count

    queue_length = sum(
        counts.get(_PENDING, 0) for counts in counts_by_survey.values()
    )

    result = {}
    for survey_id, counts in counts_by_survey.items():
        pending = counts.get(_PENDING, 0)
        done = counts.get(_DONE, 0)
        total = sum(counts.values())
        result[survey_id] = Progress(
            done=done,
            total=total,
            errors=total - pending - done,
            estimated_seconds_left=queue_length * TYPICAL_JOB_SECONDS if pending else 0,
        )
    return result


def progress(session: Session, survey_id: int) -> Progress:
    """Où en est ce sondage dans la file ; que des zéros s'il n'a rien demandé."""
    return progress_by_survey(session).get(survey_id, Progress(0, 0, 0, 0))
