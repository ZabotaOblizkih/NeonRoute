"""Regression tests for visual-intent routing of gallery/cinematic skills."""

import pytest

from services.skill_router import SkillRouter


def _router(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "services.skill_router.CUSTOM_ASSISTANT_SKILLS_FILE",
        tmp_path / "custom_assistant_skills.json",
    )
    return SkillRouter(embedder=None)


def test_factual_anime_voice_actor_question_is_not_cinematic(tmp_path, monkeypatch):
    router = _router(tmp_path, monkeypatch)

    skill, score, reason = router.route(
        'НАпиши мне кто озвучивал аниме "призрак в доспехах"'
    )

    assert skill != "cinematic"
    assert skill is None
    assert score == 0.0
    assert "без визуального интента" in reason


@pytest.mark.parametrize(
    "query",
    [
        'А в фильме "зеленая миля" какие были персонажи?',
        'А какие персонажи были в фильме "якут истребитель"?',
    ],
)
def test_factual_film_character_questions_are_not_cinematic(
    tmp_path, monkeypatch, query
):
    router = _router(tmp_path, monkeypatch)

    skill, _score, _reason = router.route(query)

    assert skill is None


def test_explicit_cinematic_art_request_still_routes(tmp_path, monkeypatch):
    router = _router(tmp_path, monkeypatch)

    skill, score, _reason = router.route(
        "Нарисуй кинокадр с детективом под дождём"
    )

    assert skill == "cinematic"
    assert score == 1.0


def test_explicit_gallery_art_request_still_routes(tmp_path, monkeypatch):
    router = _router(tmp_path, monkeypatch)

    skill, score, _reason = router.route("Нарисуй портрет девушки")

    assert skill == "gallery"
    assert score == 1.0
