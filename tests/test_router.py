import pytest

from router import route


@pytest.mark.parametrize("prompt, label", [
    ("rename the variable", "local"),
    ("format this file", "local"),
    ("כתוב פונקציה שממיינת רשימה", "local"),
    ("why is there a race condition here", "cloud"),
    ("explain the architecture", "cloud"),
    ("הסבר את הארכיטקטורה", "cloud"),
])
def test_clear_prompts(prompt, label):
    assert route(prompt, 0.6).label == label


def test_signals_match_whole_words_only():
    # "תעד" (document) must not match inside "תעדכן" (update).
    assert route("תעדכן את הקובץ").matched == []
    assert route("two race conditions").matched == ["race condition"]


@pytest.mark.parametrize("threshold, label", [(0.25, "cloud"), (0.45, "cloud"), (0.6, "local")])
def test_unknown_prompt_follows_the_threshold(threshold, label):
    decision = route("hello there", threshold)
    assert (decision.score, decision.label) == (0.5, label)
