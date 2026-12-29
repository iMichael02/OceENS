"""Progression des sondages dans la file des synthèses.

Une seule question, « où en est ce sondage ? » : `progress(session, survey_id)`
y répond pour un sondage, `progress_by_survey(session)` pour tous ceux qui ont
des synthèses. La réponse, `Progress`, dit combien de synthèses sont faites,
combien il y en a, combien ont échoué, si c'est terminé et combien de temps il
reste. La file est la table `summaries` ; le sens de `http_status` reste dans ce
paquet.
"""

from oceens.summaries_progress._queue import Progress, progress, progress_by_survey

__all__ = ["Progress", "progress", "progress_by_survey"]
