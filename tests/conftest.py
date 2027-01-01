"""Configuration commune des tests, appliquée avant tout import du code.

`oceens.core.database` crée son moteur SQLite à l'import, dans
`LOCAL_DATABASE_DIR` : on le pointe vers un dossier temporaire, pour qu'un test
ne touche jamais la base de développement.

Importer un module de `oceens.core` importe `oceens.core.auth`, qui arrête le
processus sans credentials Entra : les tests tournent en `AUTH_MODE=dev`.
"""

import os
import tempfile

import dotenv

# CI n'a pas de .env : `load_dotenv()` est appelé à l'import de plusieurs
# modules, et ne doit rien lire sur la machine de celui qui lance les tests.
dotenv.load_dotenv = lambda *args, **kwargs: False

os.environ["LOCAL_DATABASE_DIR"] = tempfile.mkdtemp(prefix="oceens-tests-")
os.environ["AUTH_MODE"] = "dev"

# Les tests démarrent éteints : aucun signal ne part vers un vrai projet PostHog.
for name in ("POSTHOG_PROJECT_TOKEN", "POSTHOG_HOST", "POSTHOG_ENVIRONMENT"):
    os.environ.pop(name, None)
