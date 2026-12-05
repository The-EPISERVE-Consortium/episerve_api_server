"""Check a model-run config against the parameters the model declares in its model card.

The parameters are the card's ``episerve:parameters`` (a JSON Schema of ``config.json``), stored
by the sync flow in the catalog entry. The check is ``episerve_specs.check_model_config``, so it
gives the same result as anywhere else the card is used; checking here fails a bad run early
instead of after a Kubernetes job has been created.
"""

import logging

from episerve_specs import check_model_config

from app.clients import ckan as ckan_client
from app.model_snapshot import image_repository

logger = logging.getLogger(__name__)


def config_problems(config: dict, parameters: object) -> list[str]:
    """Return one message per violated rule (the parameter first, when there is one)."""
    return [f"{i.path}: {i.message}" if i.path else i.message for i in check_model_config(parameters, config)]


def config_defaults(parameters: object) -> dict:
    """The declared defaults, by parameter name (parameters without a default are left out).

    ``parameters`` is a whole model card or only its ``episerve:parameters``.
    """
    if isinstance(parameters, dict):
        parameters = parameters.get("episerve:parameters", parameters)
    props = parameters.get("properties") if isinstance(parameters, dict) else None
    if not isinstance(props, dict):
        return {}
    return {name: spec["default"] for name, spec in props.items() if isinstance(spec, dict) and "default" in spec}


def config_template(parameters: object) -> dict:
    """A config to start from: every declared parameter, with its default or null."""
    props = parameters.get("properties") if isinstance(parameters, dict) else None
    if not isinstance(props, dict):
        return {}
    defaults = config_defaults(parameters)
    return {name: defaults.get(name) for name in props}


def model_params(model_image: str) -> object:
    """The declared parameters of the catalog model with this image, or None if they cannot be determined.

    A catalog failure, an image the catalog does not know or a model without parameters in its card
    returns None: such a run is not blocked here and the model container does its own validation.
    Digest-pinned images also skip the current card because their historical
    configuration schema can differ.

    Args:
        model_image: Requested image reference.

    Returns:
        Current catalog parameters for an unpinned image, otherwise None.
    """
    # The current catalog card need not match a historical image's config schema.
    # The pinned container remains responsible for validating its own inputs.
    if "@" in model_image:
        return None
    try:
        models = ckan_client.list_models()
    except Exception:
        logger.warning("Model catalog unavailable; skipping config validation", exc_info=True)
        return None
    image = image_repository(model_image)
    for m in models:
        if m.get("docker_image") == image:
            return m.get("parameters")
    return None
