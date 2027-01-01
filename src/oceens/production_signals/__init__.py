"""Signaux de production : erreurs et logs envoyés à PostHog.

Chaque processus appelle `start(service_name)` à son démarrage et `stop()` à son
arrêt. Entre les deux :

- `context(identity, **tags)` entoure un travail : une exception qui en sort est
  signalée avec cette identité et ces étiquettes, puis continue sa route ;
- `report_caught_exception(exception)` signale une exception que le code attrape
  et à laquelle il répond lui-même, sans quoi personne ne la verrait ;
- les logs partent seuls.

Réglages : `POSTHOG_PROJECT_TOKEN`, `POSTHOG_HOST`, `POSTHOG_ENVIRONMENT`. Sans
aucun, tout ceci ne fait rien. Avec une partie seulement, `start` lève
`ValueError` en nommant le premier qui manque.
"""

from oceens.production_signals._posthog import (
    context,
    report_caught_exception,
    start,
    stop,
)

__all__ = ["context", "report_caught_exception", "start", "stop"]
