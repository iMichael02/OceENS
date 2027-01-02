"""Client PostHog et export des logs, un de chaque par processus."""

import logging
import os
import re
from contextlib import contextmanager

import posthog
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from posthog import Posthog

_SETTINGS = ("POSTHOG_PROJECT_TOKEN", "POSTHOG_HOST", "POSTHOG_ENVIRONMENT")

# Les loggers du code, hors racine. uvicorn coupe la propagation du sien : sans
# handler à lui, ses lignes n'atteindraient jamais la racine. `uvicorn.error` lui
# propage les siennes, et `uvicorn.access` n'est pas un logger du code.
_CODE_LOGGERS = ("uvicorn",)

# L'URL du LLM de production porte un jeton, `…/oceens/<jeton>/v1`, et les erreurs
# de `requests` citent ce chemin.
_LLM_URL_TOKEN = re.compile(r"(/oceens/)[^/\s]+(?=/v1)")

_client = None
_log_provider = None
_log_handler = None


def _without_token(value):
    """La même valeur, jeton de l'URL du LLM masqué, à toute profondeur."""
    if isinstance(value, str):
        return _LLM_URL_TOKEN.sub(r"\1***", value)
    if isinstance(value, dict):
        return {key: _without_token(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_token(item) for item in value]
    return value


class _HideToken(LogRecordProcessor):
    """Masque le jeton dans chaque log, avant le processeur qui l'envoie."""

    def on_emit(self, log_record):
        record = log_record.log_record
        record.body = _without_token(record.body)
        record.attributes = _without_token(dict(record.attributes or {}))

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=30000):
        return True


def start(service_name):
    """Allume les signaux de ce processus, si les trois réglages sont là."""
    global _client, _log_provider, _log_handler

    values = {name: (os.environ.get(name) or "").strip() for name in _SETTINGS}
    if not any(values.values()):
        return
    for name, value in values.items():
        if not value:
            raise ValueError(f"{name} missing")

    token, host, environment = values.values()
    host = host.rstrip("/")

    _client = Posthog(
        token,
        host=host,
        enable_exception_autocapture=True,
        super_properties={"environment": environment},
        before_send=_without_token,
    )

    _log_provider = LoggerProvider(
        resource=Resource.create(
            {"service.name": service_name, "deployment.environment": environment}
        )
    )
    _log_provider.add_log_record_processor(_HideToken())
    _log_provider.add_log_record_processor(
        BatchLogRecordProcessor(
            OTLPLogExporter(
                endpoint=f"{host}/i/v1/logs",
                # Une connexion par envoi. Gardée ouverte, elle peut être oubliée par le
                # réseau après quelques minutes sans trafic : sur le staging, l'envoi
                # suivant attendait 10 s une réponse, puis ses logs étaient perdus.
                headers={"Authorization": f"Bearer {token}", "Connection": "close"},
            )
        )
    )
    _log_handler = LoggingHandler(logger_provider=_log_provider)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(_log_handler)
    for name in _CODE_LOGGERS:
        logger = logging.getLogger(name)
        # Un logger qui propage passe déjà par la racine : sa ligne partirait
        # deux fois.
        if not logger.propagate:
            logger.addHandler(_log_handler)


def stop():
    """Envoie ce qui attend encore, puis éteint. Sans effet si rien n'est allumé."""
    global _client, _log_provider, _log_handler

    if _client:
        _client.shutdown()
    if _log_handler:
        for name in (None, *_CODE_LOGGERS):
            logging.getLogger(name).removeHandler(_log_handler)
    if _log_provider:
        _log_provider.shutdown()
    _client = _log_provider = _log_handler = None


@contextmanager
def context(identity=None, **tags):
    """Entoure un travail de son identité et de ses étiquettes.

    Un contexte ouvert dans un autre garde l'identité et les étiquettes de
    celui-ci. Sans identité connue, n'en donner aucune : PostHog range alors
    l'erreur sans personne.
    """
    if not _client:
        yield
        return

    with posthog.new_context(client=_client):
        if identity:
            posthog.identify_context(identity)
        for name, value in tags.items():
            posthog.tag(name, value)
        yield


def report_caught_exception(exception):
    """Signale une exception attrapée, avec le contexte en cours. Ne lève jamais."""
    if _client:
        _client.capture_exception(exception)
