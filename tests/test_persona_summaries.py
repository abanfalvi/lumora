"""Each persona file is summarized with its own schema, and summaries made with the wrong one are ignored."""

from types import SimpleNamespace

import pytest

from src.agents import persona_summaries
from src.agents.persona_summaries import SCHEMAS, read_persona, stored_summary


class Store:
    def __init__(self):
        self.data = {}

    def get(self, namespace, key):
        return (
            SimpleNamespace(value=self.data[namespace, key])
            if (namespace, key) in self.data
            else None
        )

    def put(self, namespace, key, value):
        self.data[namespace, key] = value


class Extractor:
    """Stands in for the chat model and returns an empty instance of whatever schema it is asked for."""

    asked_for = []

    def with_structured_output(self, schema, method):
        self.schema = schema
        return self

    def with_fallbacks(self, fallbacks):
        return self

    def invoke(self, prompt):
        self.asked_for.append(self.schema)
        empty = {name: [] for name in self.schema.model_fields}
        return self.schema(**empty)


@pytest.mark.parametrize("identity", ["CHARACTER", "PERSONALITY", "BACKSTORY"])
def test_each_file_gets_its_own_schema_in_place_of_a_wrong_summary(
    identity, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        persona_summaries, "chat_model", lambda group, **settings: Extractor()
    )
    monkeypatch.setattr(
        persona_summaries, "fallback_models", lambda group, **settings: []
    )
    Extractor.asked_for = []
    folder = tmp_path / "src" / "influencers" / "ada"
    folder.mkdir(parents=True)
    (folder / f"{identity}.md").write_text("the file", encoding="utf-8")
    store = Store()
    if identity != "CHARACTER":  # what the appearance schema left behind
        store.put(
            ("content_production", "ada"),
            identity.lower(),
            {"face_features": [], "hair": []},
        )
        assert stored_summary(store, "ada", identity) is None

    assert read_persona(store, "ada", identity) == "the file"

    assert Extractor.asked_for == [SCHEMAS[identity]]
    assert set(stored_summary(store, "ada", identity)) == set(
        SCHEMAS[identity].model_fields
    )
