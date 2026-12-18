"""Lineage events carry a run's parameters, the model card and the downloader's code commit."""

from app.lineage import event_for


def _facet(fdo: dict) -> dict:
    event, _ = event_for("Q1797589297481", fdo)
    return event["run"]["facets"]["episerve"]


def test_run_event_carries_parameters_and_card():
    facet = _facet({"profile": {"name": "m"}, "provenance": {
        "@type": "prov:Activity",
        "episerve:parameters": [
            {"schema:name": "days", "schema:value": 150, "schema:unitText": "days", "episerve:valueSource": "set"},
            {"schema:name": "seed", "schema:value": 42, "episerve:valueSource": "default"},
        ],
        "episerve:defaultsRecorded": True,
        "episerve:modelCard": {"@id": "https://card"},
    }})
    assert facet["parameters"] == [
        {"name": "days", "value": 150, "source": "set", "unit": "days"},
        {"name": "seed", "value": 42, "source": "default"},
    ]
    assert facet["defaults_recorded"] is True and facet["model_card"] == "https://card"


def test_older_run_event_has_no_parameters():
    facet = _facet({"profile": {"name": "m"}, "provenance": {"@type": "prov:Activity"}})
    assert not {"parameters", "model_card"} & set(facet)


def test_dataset_event_names_the_code_commit():
    facet = _facet({"profile": {"name": "flu", "url": "https://example.org/a.tsv"}, "provenance": {
        "prov:wasAssociatedWith": {"schema:softwareVersion": "c" * 40}}})
    assert facet["code_revision"] == "c" * 40
