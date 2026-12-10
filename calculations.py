"""Pure berekenings- en opmaakfuncties voor de Discord Calorie Coach Bot."""

from __future__ import annotations

ACTIVITY_MULTIPLIERS: dict[str, tuple[float, str]] = {
    "zittend": (1.2, "Zittend (weinig tot geen beweging)"),
    "licht": (1.375, "Licht actief (1-3 dagen/week)"),
    "matig": (1.55, "Matig actief (3-5 dagen/week)"),
    "zeer": (1.725, "Zeer actief (6-7 dagen/week)"),
    "extreem": (1.9, "Extreem actief (zwaar werk / 2x per dag)"),
}

GOAL_ADJUSTMENTS: dict[str, tuple[int, str]] = {
    "afvallen": (-500, "Afvallen (-500 kcal)"),
    "behouden": (0, "Behouden (0 kcal)"),
    "aankomen": (300, "Aankomen (+300 kcal)"),
}

GENDER_LABELS: dict[str, str] = {
    "man": "Man",
    "vrouw": "Vrouw",
}

XP_PER_LEVEL = 500
DAILY_XP_REWARD = 100
CALORIE_MARGIN = 150
MIN_CALORIE_GOAL = 1200


def parse_positive_float(value: str) -> float:
    """Parseert een positief decimaal getal en ondersteunt zowel ',' als '.'."""
    cleaned = value.strip().replace(",", ".")
    if not cleaned:
        raise ValueError("Waarde mag niet leeg zijn.")
    try:
        parsed = float(cleaned)
    except ValueError as exc:
        raise ValueError(f"'{value}' is geen geldig getal.") from exc
    if parsed <= 0:
        raise ValueError("Waarde moet groter zijn dan 0.")
    return parsed


def calculate_mifflin_st_jeor(
    gender: str,
    age: int,
    height_cm: float,
    weight_kg: float,
    activity_level: str,
    goal: str,
) -> dict[str, int]:
    """Berekent BMR, TDEE en het dagelijkse caloriedoel met Mifflin-St Jeor."""
    normalized_gender = gender.strip().lower()
    if normalized_gender not in GENDER_LABELS:
        raise ValueError("Ongeldig geslacht. Kies 'man' of 'vrouw'.")

    if not 10 <= age <= 120:
        raise ValueError("Leeftijd moet tussen 10 en 120 jaar liggen.")
    if not 100.0 <= height_cm <= 250.0:
        raise ValueError("Lengte moet tussen 100 en 250 cm liggen.")
    if not 30.0 <= weight_kg <= 350.0:
        raise ValueError("Gewicht moet tussen 30 en 350 kg liggen.")

    normalized_activity = activity_level.strip().lower()
    if normalized_activity not in ACTIVITY_MULTIPLIERS:
        raise ValueError("Ongeldig activiteitsniveau gekozen.")

    normalized_goal = goal.strip().lower()
    if normalized_goal not in GOAL_ADJUSTMENTS:
        raise ValueError("Ongeldig doel gekozen.")

    gender_offset = 5 if normalized_gender == "man" else -161
    bmr = 10.0 * weight_kg + 6.25 * height_cm - 5.0 * age + gender_offset
    multiplier, _ = ACTIVITY_MULTIPLIERS[normalized_activity]
    tdee = bmr * multiplier
    adjustment, _ = GOAL_ADJUSTMENTS[normalized_goal]
    calorie_goal = max(MIN_CALORIE_GOAL, round(tdee + adjustment))

    return {
        "bmr": round(bmr),
        "tdee": round(tdee),
        "calorie_goal": calorie_goal,
    }


def calculate_level(xp: int) -> int:
    """Geeft het huidige level terug op basis van totale XP (start op level 1)."""
    return (max(0, xp) // XP_PER_LEVEL) + 1


def xp_progress_in_level(xp: int) -> tuple[int, int]:
    """Geeft (huidige_xp_in_level, benodigde_xp_per_level) terug."""
    return (max(0, xp) % XP_PER_LEVEL, XP_PER_LEVEL)


def render_progress_bar(current: int, goal: int, length: int = 12) -> str:
    """Bouwt een tekstuele voortgangsbalk, bv. [████████░░░░] 66% (1450 / 2200 kcal)."""
    safe_current = max(0, current)
    if goal <= 0:
        return f"[{'░' * length}] 0% ({safe_current} / 0 kcal)"

    percentage = round((safe_current / goal) * 100)
    filled = round((safe_current / goal) * length)
    filled = max(0, min(length, filled))
    bar = ("█" * filled) + ("░" * (length - filled))
    return f"[{bar}] {percentage}% ({safe_current} / {goal} kcal)"


def is_within_goal_margin(
    daily_total: int,
    calorie_goal: int,
    margin: int = CALORIE_MARGIN,
) -> bool:
    """Controleert of er gelogd is en het dagtotaal binnen de toegestane marge valt."""
    return daily_total > 0 and abs(daily_total - calorie_goal) <= margin
