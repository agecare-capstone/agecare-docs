"""El asistente responde en texto simple: la app muestra el texto tal cual, sin Markdown."""

from app.services.ai import ASSISTANT_SYSTEM, plain_text


def test_headings_and_bold_are_removed_but_lists_and_sources_stay():
    raw = (
        "# Resumen de hoy (20-11)\n\n"
        "- **Alimentación:** Almorzó casi todo [Bitácora: 20-11 17:06].\n"
        "## Puntos a revisar\n"
        "- __Adherencia:__ 0 de 43 [Adherencia últimos 7 días]"
    )
    assert plain_text(raw) == (
        "Resumen de hoy (20-11)\n\n"
        "- Alimentación: Almorzó casi todo [Bitácora: 20-11 17:06].\n"
        "Puntos a revisar\n"
        "- Adherencia: 0 de 43 [Adherencia últimos 7 días]"
    )


def test_plain_answers_are_unchanged():
    text = "Elena durmió bien.\n- Tomó el Losartán a las 08:00 [Dosis: Losartán 08:00]."
    assert plain_text(text) == text


def test_the_prompt_asks_for_plain_text():
    assert "no uses Markdown" in ASSISTANT_SYSTEM
