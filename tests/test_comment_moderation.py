"""Comments are moderated in batches, and anything without a clear verdict is dropped."""

from types import SimpleNamespace

from src.agents.engagement_community.comments_management import guardrails


def test_comments_share_a_request_and_unclear_verdicts_fail_closed(monkeypatch):
    requests = []
    scores = {"nice": 0.01, "nasty": 0.99, "refused": None}

    def decide(state, questions):
        requests.append(len(state))
        assert state.keys() == questions.keys()
        return {
            key: SimpleNamespace(noul=scores[text])
            for key, text in state.items()
            if text != "unanswered"
        }

    monkeypatch.setattr(guardrails, "_decide", decide)
    monkeypatch.setattr(guardrails, "_COMMENTS_PER_REQUEST", 3)

    verdicts = guardrails._moderate_comments(
        ["nice", "nasty", "refused", "unanswered", "nice"]
    )

    assert verdicts == [True, False, False, False, True]
    assert requests == [3, 2]


def test_no_comments_means_no_request(monkeypatch):
    monkeypatch.setattr(guardrails, "_decide", None)

    assert guardrails._moderate_comments([]) == []
